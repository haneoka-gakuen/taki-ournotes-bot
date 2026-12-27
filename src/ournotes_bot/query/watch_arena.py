# L3
# Input: One validated Arena season and league, optional player ID or response position.
# Output: Public same-row player standings and retained scoped observations.
# Pos: Query / Arena personal standings.
# Effects: Foreground reads, optional capture through the existing Arena history store.
from __future__ import annotations

import json
import logging
import time

from ..domain.player_watch import Entry, Frame
from ..domain.query_cancellation import thread_cancel_event
from ..domain.public_queries import ArenaRequest, PublicQueryError
from .arena_history import _capture, _collect, _page, _players

_LOG = logging.getLogger(__name__)


def arena_pages(repository, region, season, bands, position, deadline):
    """Preload a five-league window when the public client supports grouped reads."""
    batch = getattr(repository.public_queries, 'board_pages', None)
    if batch is None or len(bands) < 2:
        return {}
    first = _page(position or 1)
    requests = tuple(ArenaRequest(region=region, band=band, mode='榜单', first=first, last=first+99)
                     for band in bands)
    return batch(requests, season['seasonId'], deadline=deadline)


def _current(repository, region, season, band, first, pages, deadline):
    source = repository.public_queries
    sid = season['seasonId']
    snapshot = (pages or {}).get((band, first))
    if isinstance(snapshot, PublicQueryError):
        raise snapshot
    if snapshot is None:
        snapshot = source.board(ArenaRequest(region=region, band=band, mode='榜单',
                                             first=first, last=first + 99), sid, deadline=deadline)
    observation = _capture(snapshot, region, band, {str(sid): season}, (first, sid))
    stamp, issue, slots = observation.observed_ms, observation.issue, observation.slots
    if (stamp is None or issue not in {None, 'stale'} or snapshot.provider != 'official'
            or snapshot.source != 'haneoka' or snapshot.normalization_version != 'public/2'):
        return None
    data = json.loads(snapshot.body)
    if data.get('provider') != 'official':
        return None
    rows = {}
    for raw in data['rows']:
        slot = slots[raw['position']]
        if not slot.profile:
            continue
        if slot.profile in rows:
            raise PublicQueryError('invalid_source', '激奏榜玩家身份重复。')
        entry = source.arena_entry(region, raw, slot.row.position)
        if entry:
            rows[slot.profile] = entry
    store = getattr(repository, 'arena_history', None)
    if store and store.enabled and observation.page is not None:
        try:
            store.exchange(region, band, [season], (), [observation.page], race=False, start_ms=None, end_ms=None)
        except PublicQueryError as exc:
            _LOG.info('Arena profile capture unavailable: %s', exc.status)
    return Frame(stamp, rows, first == 1 and len(rows) == 100, unreliable=issue == 'stale')


def arena_latest(repository, region, season, band, *, deadline, position=None, profile=None, pages=None):
    """Never infer a player's identity from a name or a tied display rank."""
    source = repository.public_queries
    current = None
    try:
        current = _current(repository, region, season, band, _page(position or 1), pages, deadline)
    except PublicQueryError as exc:
        _LOG.info('Arena player standings unavailable: %s', exc.status)
    if not profile or current and profile in current.rows:
        return current
    cancel = thread_cancel_event.get()
    search = getattr(source, 'arena_player', None)
    if search and time.monotonic() < deadline and not (cancel and cancel.is_set()):
        try:
            found = search(region, band, season['seasonId'], profile, deadline=deadline)
            if found:
                stamp, row = found
                if (season['startAt'] <= stamp <= season['endAt']
                        and (not current or stamp >= current.stamp)):
                    # The exact-ID response supplies a display rank, not a response position.
                    entry = source.arena_entry(region, row, None)
                    if entry:
                        return Frame(stamp, {profile: entry}, False)
        except PublicQueryError as exc:
            _LOG.info('Arena profile lookup unavailable: %s', exc.status)
    return current


def arena_race_frames(repository, region, season, band, duration, deadline):
    """Use the existing race's limited token bridge, never expose its aliases or mix scopes."""
    store = getattr(repository, 'arena_history', None)
    if not store or not store.enabled:
        return (), {}
    source = repository.public_queries
    sid = season['seasonId']
    request = ArenaRequest(region=region, band=band, mode='榜单', first=1, last=100)
    page = source.board(request, sid, deadline=deadline)
    live, series, errors = _collect(source, region, band, [season], range(1, 11), (), 'race',
                                    None, None, duration, store, None, None, {(band, 1): page})
    finish = next((slot.row.observed_ms for slot in live.values()
                   if slot.row.state in ('value', 'source_zero', 'null', 'missing')), None)
    timeline = series[sid]
    if errors or not timeline or next(reversed(timeline)) != finish:
        return (), {}
    # End positions require an unambiguous identity, independently of AP availability.
    selected = {slot.row.position: key for key, slot in _players(timeline[finish]).items()
                if slot and 1 <= slot.row.position <= 10}
    frames = []
    for stamp, slots in timeline.items():
        rows = {key: Entry(slot.row.position, slot.row.rank, slot.score, None)
                for key, slot in _players(slots).items() if slot and slot.score is not None}
        frames.append(Frame(stamp, rows, False))
    return tuple(frames), selected


def arena_frames(repository, region, season, band, players):
    store = getattr(repository, 'arena_history', None)
    if not players or not store or not store.enabled:
        return ()
    try:
        return store.player_frames(region, band, season, players)
    except PublicQueryError as exc:
        _LOG.info('Arena player history unavailable: %s', exc.status)
        return ()
