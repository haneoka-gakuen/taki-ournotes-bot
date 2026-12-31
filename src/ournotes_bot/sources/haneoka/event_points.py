"""Public activity PT windows and timelines, separate from Arena and song storage."""
from dataclasses import dataclass, field
from functools import partial
import re

from ...domain.player_watch import player_detail
from .arena_profiles import profile_pages
from ...domain.public_queries import PublicQueryError
from ..json_validation import decode_json
from ..moenotes_events import player_identity
from .identity import GAME_REGIONS
from .public_queries import observed_snapshot


@dataclass(frozen=True)
class PointEntry:
    position: int | None
    rank: int | None
    value: int | None
    name: str | None
    profile: str | None
    observed_ms: int
    server_ms: int
    maximum: int | None = None
    detail: dict | None = field(default=None, repr=False, compare=False)


def _detail(region, row):
    detail = player_detail(row)
    pages = profile_pages(region, row.get('profileCard'))
    if pages:
        detail['profileCard'] = {'thumbnailUrls': list(pages)}
    return detail


def _require(ok):
    if not ok:
        raise PublicQueryError("invalid_source", "活动 PT 榜资料不一致。")


def _path(event, version):
    _require(event.source == "haneoka" and event.server in GAME_REGIONS
             and re.fullmatch(r"[1-9][0-9]{0,18}", event.event_id)
             and event.point_ranking_enabled is True and event.start_ms and event.end_ms
             and event.start_ms < event.end_ms)
    return f"/api/{version}/game/records/{event.server}/events/{event.event_id}/points"


def _number(value):
    # A reported zero and an unreported score must remain different.
    if isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]{0,18}", value):
        value = int(value)
    _require(value is None or type(value) is int and 0 <= value < 10**19)
    return value


def exact_point_value(value):
    """Decode the additive exact field, never falling back when it is null."""
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"0|[1-9][0-9]{0,18}", value):
        raise ValueError("invalid exact PT")
    return int(value)


def _row_value(row):
    if "pointExact" in row:
        try:
            return exact_point_value(row["pointExact"])
        except ValueError:
            _require(False)
    return _number(row.get("point"))


class _CachedWindowExpired(PublicQueryError):
    pass


class _HistoricalWindow(PublicQueryError):
    """Only anonymous measured points may leave a stale window."""

    def __init__(self, rows):
        super().__init__('data_unavailable', '活动 PT 榜暂无近期观测。')
        self.observations = {r.position: (r.observed_ms, r.value) for r in rows if r.value is not None}


def _window(event, first, clock, started, snapshot, data):
    _require(data.get("region") == event.server and data.get("eventId") == event.event_id
             and data.get("provider") == "official" and "challengeId" not in data
             and type(data.get("start")) is int and data["start"] == first
             and type(data.get("end")) is int and data["end"] == first + 99 and type(data.get("stale")) is bool)
    rows = data.get("rows")
    _require(isinstance(rows, list) and len(rows) <= 100)
    if not rows and data.get("observedAtMs") is None:
        if data["stale"] and event.point_ranking_status != "archived":
            raise PublicQueryError("data_unavailable", "活动 PT 榜暂无近期观测。")
        return ()
    observation = observed_snapshot(snapshot, data, event.server, clock(), 600)
    at = observation.observed_ms
    _require(observation.time_kind == "source_observed" and at and event.start_ms <= at
             and observation.server_ms and at <= observation.server_ms)
    fetched = data.get('fetchedAtMs')
    _require(type(fetched) is int and at <= fetched <= observation.server_ms + 1000)
    if event.point_ranking_status == 'collecting':
        _require(at <= event.end_ms and observation.server_ms < event.end_ms)
    else:
        _require(observation.server_ms >= event.end_ms)
    historical = observation.freshness != "fresh" and event.point_ranking_status != "archived"
    maximum = data.get('maxRank')
    _require(maximum is None or type(maximum) is int and 0 < maximum <= 999_999_999)
    result, previous = [], 0
    for position, row in enumerate(rows, first):
        _require(isinstance(row, dict))
        _require("position" not in row or type(row["position"]) is int and row["position"] == position)
        rank = row.get("rank")
        if rank is not None:
            _require(type(rank) is int and max(1, previous) <= rank <= position)
            previous = rank
        profile, name = player_identity(row.get("profileId"), row.get("name"))
        _require(rank is not None)
        value = _row_value(row)
        result.append(PointEntry(position, rank, value, name, profile, at, observation.server_ms, maximum,
                                 _detail(event.server, row) if profile and not historical else None))
    if historical:
        # Refresh once when a previously current cache entry crosses the boundary.
        # A page already old on arrival keeps its normal cache lifetime.
        if (snapshot.fetched_at < started and not data["stale"]
                and observation.server_ms - at <= 600_000):
            raise _CachedWindowExpired("data_unavailable", "活动 PT 榜暂无近期观测。")
        return _HistoricalWindow(result)
    return tuple(result)


def page(client, event, first, deadline, *, background=False, limited=None):
    _require(type(first) is int and 1 <= first <= 999_999_999 and first % 100 == 1)
    path = _path(event, "v1") + f"/ranking?start={first}"
    read = partial(client.read, path, deadline=deadline, background=background, limited=limited,
                   cache_key=snapshot_key(event, path),
                   project=partial(_window, event, first, client.clock, client.clock()))
    try:
        rows = read()
    except _CachedWindowExpired:
        rows = read(ttl=0)
    if isinstance(rows, _HistoricalWindow):
        raise rows
    return rows


def player(client, event, profile, deadline):
    """Search by public ID. Ties do not establish the position in a ranking page."""
    _require(isinstance(profile, str) and re.fullmatch(r'[1-9][0-9]{0,18}', profile))
    path = _path(event, 'v1') + '/search?profileId=' + profile

    def project(snapshot, data):
        _require(data.get('region') == event.server and data.get('eventId') == event.event_id
                 and data.get('profileId') == profile and 'row' in data
                 and not data.get('stale') and data.get('provider', 'official') == 'official')
        row = data['row']
        if row is None:
            return None
        stamp, limit = data.get('observedAtMs'), data.get('searchedTo')
        now = int(client.clock()*1000)
        _require(type(stamp) is int and event.start_ms <= stamp <= now+1000
                 and type(limit) is int and isinstance(row, dict) and row.get('profileId') == profile
                 and type(row.get('rank')) is int and 1 <= row['rank'] <= limit)
        if event.point_ranking_status == 'collecting':
            _require(now < event.end_ms and now-stamp <= 600000)
        pid, name = player_identity(profile, row.get('name'))
        _require(pid == profile)
        return PointEntry(None, row['rank'], _row_value(row), name, pid, stamp, now, detail=_detail(event.server, row))

    return client.read(path, project=project, deadline=deadline)


def _timeline(event, position, before, snapshot, data):
    # Haneoka binds some timeline responses only through the requested path.
    _require(data.get("region", event.server) == event.server and data.get("provider", "official") == "official"
             and data.get("eventId", event.event_id) == event.event_id
             and type(data.get("rank", position)) is int and data.get("rank", position) == position
             and "challengeId" not in data)
    rows = data.get("samples")
    _require(isinstance(rows, list) and len(rows) <= 256 and "nextBefore" in data)
    result = []
    previous = before
    through = min(event.end_ms, int(snapshot.fetched_at * 1000) + 1000)
    for row in rows:
        _require(isinstance(row, dict) and "score" in row)
        at = row.get("atMs")
        _require(type(at) is int and at > 0 and (previous is None or at < previous))
        previous = at
        if event.start_ms <= at <= through:
            result.append((at, _number(row["score"])))
    cursor = data["nextBefore"]
    _require(cursor is None or rows and type(cursor) is int and cursor == previous)
    return result, cursor


def timeline_snapshot(event, position, snapshot):
    return _timeline(event, position, None, snapshot, decode_json(snapshot.body))


def timeline_path(event, position):
    _require(type(position) is int and 1 <= position <= 999_999_999)
    return _path(event, "v2") + f"/timeline?rank={position}"


def snapshot_key(event, path):
    # Region and event ID are in the path. A corrected period or phase must
    # not inherit a previous observation, even when the URL stays the same.
    return path, event.start_ms, event.end_ms, event.point_ranking_status


def timeline_page(client, event, position, deadline, *, before=None, limited=None, turn=None):
    path = timeline_path(event, position)
    url = path + (f"&before={before}" if before else "")
    return client.read(url, deadline=deadline, background=True, limited=limited,
                       turn=turn, cache_key=snapshot_key(event, url), project=partial(_timeline, event, position, before))


def timeline(client, event, position, deadline, *, pages=4, limited=None, before=None):
    cursor = before
    # Keep the newest measured points even when an older page isn't available.
    for _ in range(min(pages, 4)):
        rows, cursor = timeline_page(client, event, position, deadline, before=cursor, limited=limited)
        yield from rows
        if not cursor or cursor <= event.start_ms:
            break
