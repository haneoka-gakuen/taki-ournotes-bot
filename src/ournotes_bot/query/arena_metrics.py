# L3
# Input: Selected league(s), bounded ranking history and optional grouped page results.
# Output: Fixed-position and player-following reports for the same requested time span.
# Pos: Query / Arena ranking tables.
# Effects: Foreground reads only, through the existing ranking and history clients.
from __future__ import annotations

from dataclasses import replace
import time

from ..domain.arena_history import ARENA_CUTOFF_RANKS
from ..domain.player_watch import public_profile_id
from ..domain.public_queries import ArenaRequest, PublicQueryError
from ..domain.ranking_insights import Block, clock, occupants_at
from ..domain.ranking_tables import cutoff_changes, cutoff_rates, player_keys, player_tables
from ..domain.watch_activity import MINUTE, Measurement, speed_table
from ..domain.watch_records import Board, Standing
from .arena_history import _collect, _rank_scores
from .ranking_positions import KEY_POSITIONS
from .watch_arena import arena_pages, arena_race_frames, public_occupants


def report_row(board, at, blocks):
    return Standing(board, None, at, None, measurement=Measurement(blocks=tuple(blocks)))


def bounds(request, period, last, default=60):
    try:
        return request.window.bounds(period.start, period.end, last, request.region, default=default)
    except ValueError as exc:
        raise PublicQueryError('invalid_arguments', str(exc)) from exc


def cutoff_series(repository, region, season, band, positions, deadline, *, pages=None, archives=None, archived=False, owners=None):
    """Never merge a displayed tie with a different rank in the public time series."""
    source = repository.public_queries
    now = int(source.clock()*1000)
    sid = season['seasonId']
    through = min(now, season['endAt'])
    if through < season['startAt'] or time.monotonic() >= deadline:
        return {}
    archive = {}
    extended = getattr(source, 'arena_cutoffs', None)
    reader = extended or getattr(source, 'arena_timeline', None)
    if archives is not None:
        supplied = archives.get((sid, band))
        if isinstance(supplied, PublicQueryError) and supplied.status == 'rate_limited' and pages is None:
            raise supplied
        if isinstance(supplied, dict):
            archive = supplied
    elif reader and set(positions).intersection(ARENA_CUTOFF_RANKS):
        try:
            archive = reader(region, sid, band, deadline=deadline) if extended else reader(region, sid, band)
        except PublicQueryError as exc:
            if exc.status == 'rate_limited':
                raise
    # A single league timeline already contains all the historical cutoffs.
    # Do not request a page per past season if it adds no missing positions.
    local_only = archived and all(
        any(v is not None and season['startAt'] <= t <= through for t, v in archive.get(p, {}).items())
        for p in positions
    )
    if pages is None and archives and any(isinstance(v, PublicQueryError) and v.status == 'rate_limited'
                                         for v in archives.values()):
        pages = {}
    if pages is None and not local_only:
        pages = {}
        for first in sorted({(p-1)//100*100+1 for p in positions}):
            req = ArenaRequest(region=region, band=band, mode='榜单', first=first, last=first+99)
            try:
                pages[band, first] = source.board(req, sid, deadline=deadline)
            except PublicQueryError as exc:
                pages[band, first] = exc
    live, series, errors = _collect(source, region, band, [season], positions, (), 'lines',
                                    season['startAt'] if local_only else None, through if local_only else None,
                                    0, getattr(repository, 'arena_history', None),
                                    public_occupants(source, region, season, owners), now, pages)
    if not archive and any(code == 'rate_limited' for _, code in errors):
        raise PublicQueryError('rate_limited', '激奏榜线来源限流，请稍后重试。')
    timeline = series[sid]
    scores = {}
    for p in positions:
        slot = live.get(p)
        stop = min(through, slot.row.observed_ms) if slot and slot.score is not None else through
        saved = {t: v for t, v in archive.get(p, {}).items() if season['startAt'] <= t <= stop}
        # Every locally observed minute is useful for speed; preserve conflicts at equal timestamps.
        local = {t: row for t, row in timeline.items() if season['startAt'] <= t <= stop}
        merged, _, _ = _rank_scores(p, local, saved, now, local.keys(), any(v is not None for v in saved.values()))
        scores[p] = merged
        if owners is not None and slot:
            key = (p, slot.row.observed_ms)
            if slot.score is None or merged.get(key[1]) != slot.score:
                owners.pop(key, None)
    return scores


def last_stamp(scores):
    return max((t for series in scores.values() for t, value in series.items() if value is not None), default=None)


def _fixed(reader, answer, data, period, boards, pages, explicit):
    r = reader.request
    rows, stamps, sections, players = [], [], [], []
    archives = None
    fetch = getattr(reader.repository.public_queries, 'arena_timelines', None)
    limited = any(isinstance(p, PublicQueryError) and p.status == 'rate_limited' for p in pages.values())
    if fetch and len(boards) > 1:
        archives = fetch(r.region, period.identity, [b for _, b in boards],
                         deadline=reader.deadline, rate_limited=limited)
    elif limited:
        archives = {}
    for board, band in boards:
        if not reader.active():
            break
        try:
            owners = {}
            scores = cutoff_series(reader.repository, r.region, data, band, KEY_POSITIONS, reader.deadline,
                                   pages=pages or None, archives=archives, owners=owners,
                                   archived=period.end <= reader.repository.public_queries.clock()*1000)
        except PublicQueryError as exc:
            if exc.status == 'rate_limited':
                break
            continue
        latest = last_stamp(scores)
        if latest is None:
            continue
        # A dated window belongs to the season. An older league cannot move it or invalidate it.
        start, stop = explicit or bounds(r, period, latest)
        end = max((t for seq in scores.values() for t, score in seq.items()
                   if start <= t <= stop and score is not None), default=None)
        if end is None or end <= start:
            continue
        stamps.append(end)
        group = occupants_at(owners, scores, start, end)
        if r.mode == 'hourly':
            players.append(group)
            rows.append((board.title, *cutoff_rates(scores, start, stop)))
        else:
            blocks = cutoff_changes(scores, start, end, r.region)
            if blocks:
                sections.append(report_row(board, end, [replace(b, leaders=group) for b in blocks]))
    if rows and any(v != '—' for row in rows for v in row[1:]):
        cols = ('乐队', *(f'T{p}' for p in KEY_POSITIONS))
        blocks = [Block('档线时速　AP/h', cols, tuple(rows), players=tuple(players))]
        if len(set(stamps)) > 1:
            blocks.append(Block('各团观测', ('乐队', '末次观测'), tuple(
                (row[0], clock(stamp, r.region, '%m/%d %H:%M:%S')) for row, stamp in zip(rows, stamps))))
        sections.append(report_row(Board('五团六档'), max(stamps), blocks))
    if not sections:
        raise PublicQueryError('no_history', '所选时段暂无可比较的档线观测。')
    title = '时速表' if r.mode == 'hourly' else '分速表'
    return replace(answer, mode='periods', title=title, period=period, sections=tuple(sections),
                   filter_label=r.window.label(60) + '　固定档位')


def reference_key(reader, r, data, band, frames, selected):
    """Only follow profiles with a confirmed identity at the selected end observation."""
    if not r.profile:
        return selected.get(r.position)
    if r.profile in frames[-1].rows:
        return r.profile
    lookup = getattr(reader.repository.arena_history, 'race_reference', None)
    if lookup:
        return lookup(r.region, band, data, r.profile, frames[-1], selected)
    return None


def with_players(blocks, frames, selected, owners, *, include_all=False):
    # Match the exact order in player_tables, including any previously
    # observed participant still present at a different current position.
    if not blocks:
        return ()
    end = frames[-1]
    players = []
    for key in player_keys(frames, selected, include_all):
        entry = end.rows.get(key)
        person = owners.get((entry.position, end.stamp)) if entry else None
        # Raw public IDs must bind exactly. Arena history otherwise supplies
        # scoped token keys whose end-page identity has been validated by
        # the store bridge; do not parse or expose those internal tokens.
        public = public_profile_id(key)
        if (person and (not public or public == person.profile)
                and person.stamp == end.stamp and person.entry.position == entry.position
                and person.entry.rank == entry.rank and person.entry.score == entry.score):
            players.append((person,))
        else:
            players.append(())
    return (replace(blocks[0], players=tuple(players)), *blocks[1:])


def speed_report(reader, answer, data, period, boards):
    r = reader.request
    fixed = r.mode != 'race' and not r.bands and not r.include_all
    explicit = None
    if r.window.dated:
        explicit = bounds(r, period, int(reader.repository.public_queries.clock()*1000))
    archived = fixed and period.end <= reader.repository.public_queries.clock()*1000
    pages = {} if archived or explicit and not fixed else arena_pages(
        reader.repository, r.region, data, tuple(b for _, b in boards), 1, reader.deadline)
    if fixed:
        return _fixed(reader, answer, data, period, boards, pages, explicit)
    duration = period.end-period.start if r.window.whole else r.duration*MINUTE
    rows = []
    for board, band in boards:
        if not reader.active():
            break
        owners = {}
        frames, positions = arena_race_frames(reader.repository, r.region, data, band, duration, reader.deadline,
                                              positions=range(1, 101), snapshot=pages.get((band, 1)), bounds=explicit,
                                              owners=owners)
        if len(frames) < 2:
            continue
        selected = {p: k for p, k in positions.items() if p <= 10}
        if not selected:
            continue
        if r.mode == 'speed' and len(boards) == 1 and not r.include_all:
            hours = r.hours if not explicit and not r.window.whole else None
            table = speed_table(frames, period, hours, r.region, selected=selected)
            if not table or not table.rows:
                continue
            label = '　'.join(filter(None, (answer.filter_label, r.window.label(60), '末次前十　区间 AP 变化')))
            if table.limited:
                label += f'　最近 {len(table.rows)} 段'
            table = replace(table, blocks=with_players(table.blocks, frames, selected, owners))
            row = Standing(board, None, frames[-1].stamp, None, measurement=table)
            return replace(answer, filter_label=label, period=period, sections=(row,))
        reference = reference_key(reader, r, data, band, frames, positions)
        if (r.position or r.profile) and reference is None:
            continue
        blocks = player_tables(frames, selected, r.region, include_all=r.include_all, intervals=r.mode == 'speed',
                               race=r.mode == 'race', reference=reference, detail=bool(r.bands))
        if blocks:
            blocks = with_players(blocks, frames, selected, owners, include_all=r.include_all)
            rows.append(report_row(board, frames[-1].stamp, blocks))
    if not rows:
        raise PublicQueryError('no_history', '暂无可比较的前十观测。')
    title = {'hourly': '时速表', 'speed': '分速表', 'race': '前十竞速' if r.bands else '五团竞速概览'}[r.mode]
    label = r.window.label(60) + ('　期间上榜者' if r.include_all else '　末次前十')
    return replace(answer, mode='periods', title=title, period=period, sections=tuple(rows), filter_label=label)
