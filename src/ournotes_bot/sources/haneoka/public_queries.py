# L3
# Input: Explicit regions, immutable public requests and injected bounded HTTP.
# Output: Identity-checked immutable Arena snapshots and typed failures.
# Pos: Sources / Haneoka public query reads, independent of catalog publication.
# Effects: Anonymous HTTPS reads; bounded memory cache, no collection or credentials.
from collections import OrderedDict, deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass, replace
from functools import partial
import json
import re
from threading import BoundedSemaphore, Condition, Event, RLock
import time
from urllib.parse import urlencode, urlsplit

from ...domain.arena_history import ARENA_HISTORY_RANKS, observation_age_seconds
from ...domain.public_queries import PublicQueryError, PublicSnapshot
from ...domain.query_cancellation import thread_cancel_event
from ...domain.query_policy import CURRENT_CONTENT_DEADLINE
from ..errors import ChartDataError
from ..json_validation import decode_json
from .identity import release_identity, GAME_REGIONS
from .transport import ORIGIN, RELEASE_PATHS, public_http_scope, public_response, release_retry_after, response_failure
from .catalog_assets import asset_url
from .arena_profiles import arena_entry, arena_players
from .ranking_art import cards_for


def integer(value, *, minimum=0):
    if type(value) is not int or not minimum <= value <= 2**53 - 1:
        raise PublicQueryError('invalid_source', '来源整数格式异常。')
    return value


def objects(value):
    if not isinstance(value, list) or len(value) > 20000 or any(not isinstance(row, dict) for row in value):
        raise PublicQueryError('invalid_source', '来源列表格式异常。')
    return value


def localized_value(value):
    if not isinstance(value, (str, list)) or (isinstance(value, list) and
            (len(value) > 10 or any(not isinstance(part, str) for part in value))):
        raise PublicQueryError('invalid_source', '来源名称格式异常。')


def timestamp(value):
    if value is not None and (type(value) not in (int, float) or not 0 <= value <= 253402300799999):
        raise PublicQueryError('invalid_source', '来源时间格式异常。')


def region_value(region):
    region = 'tw' if region == 'hk' else region
    if not isinstance(region, str) or region not in GAME_REGIONS:
        raise PublicQueryError('invalid_arguments', '不支持的游戏区。')
    return region


def observed_snapshot(snapshot, value, region, now, ttl):
    provider = value.get('provider')
    if provider is not None and (not isinstance(provider, str) or not provider or len(provider) > 64):
        raise PublicQueryError('invalid_source', '来源身份格式异常。')
    observed = value.get('observedAtMs', value.get('fetchedAtMs'))
    server = value.get('serverTimeMs')
    timestamp(observed)
    timestamp(server)
    if any(v is not None and type(v) is not int for v in (observed, server)):
        raise PublicQueryError('invalid_source', '来源观测时间必须是毫秒整数。')
    stale = value.get('stale')
    if stale is not None and type(stale) is not bool:
        raise PublicQueryError('invalid_source', '来源新鲜度格式异常。')
    sid = value.get('snapshotId')
    if sid is not None and (not isinstance(sid, str) or len(sid) > 1024):
        raise PublicQueryError('invalid_source', '快照身份格式异常。')
    age = (observation_age_seconds(server, observed, snapshot.fetched_at, now)
           if observed is not None and server is not None and server >= observed else None)
    freshness = 'stale' if stale is True or age is not None and age > ttl else 'fresh' if age is not None else 'unknown'
    time_kind = 'source_observed' if value.get('observedAtMs') is not None else 'source_fetched'
    if provider == 'moenotes' and value.get('observedAtMs') is None:
        time_kind = 'bridge_fetched'
        if freshness == 'fresh':
            freshness = 'unknown'
    return replace(snapshot, provider=provider, game_region=region, observed_ms=observed,
                   server_ms=server, snapshot_id=sid, freshness=freshness, age_seconds=age, time_kind=time_kind)


def rewards(value):
    for reward in objects(value):
        localized_value(reward.get('name'))
        for key in ('count', 'leagueId', 'rankId', 'from', 'to'):
            integer(reward.get(key))


def _season_rewards(season, server):
    # The arena endpoint already selects its master reward groups. Older
    # projections can also contain other seasons' stickers at the same LP.
    seen = set()
    for row in season['seasonRewards']:
        if row.get('resourceType') == 17:
            path = urlsplit(row['image']).path
            match = re.fullmatch(
                rf'/assets/{server}/Assets/AddressableResources/Image/Degree/Arena/Season/'
                r'([0-9]{1,9})/degree_arena_([0-9]{1,9})_[0-9]+\.(?:png|webp)', path)
            if not match or int(match[1]) != season['seasonId'] or int(match[2]) != season['seasonId']:
                continue
            key = (row['from'], row['to'], row['leagueId'], row['rankId'], path)
            if key in seen:
                continue
            seen.add(key)
        yield row


def arena_document(value):
    for season in value['entries'].values():
        if not isinstance(season, dict):
            raise PublicQueryError('invalid_source', '赛季格式异常。')
        integer(season.get('seasonId'), minimum=1)
        localized_value(season.get('title'))
        start, end = integer(season.get('startAt')), integer(season.get('endAt'))
        if start >= end:
            raise PublicQueryError('invalid_source', '赛季时间异常。')
        timestamp(start)
        timestamp(end)
        for key in ('dailyRewards', 'seasonRewards', 'rankingRewards'):
            rewards(season.get(key, []))
        for league in objects(season.get('leagues')):
            integer(league.get('bandId'), minimum=1)
            integer(league.get('id'), minimum=1)
            localized_value(league.get('name'))
            rewards(league.get('promotionRewards', []))
            for rule in objects(league.get('rules')):
                if integer(rule.get('startAt')) >= integer(rule.get('endAt')):
                    raise PublicQueryError('invalid_source', '轮换时间异常。')
                if not isinstance(rule.get('missions'), list) or len(rule['missions']) != 3:
                    raise PublicQueryError('invalid_source', '轮换任务格式异常。')
                for mission in rule['missions']:
                    integer(mission)
                integer(rule.get('musicType'))
                timestamp(rule['startAt'])
                timestamp(rule['endAt'])
            for song in objects(league.get('songs')):
                integer(song.get('musicId'), minimum=1)
                localized_value(song.get('musicTitle'))
                integer(song.get('musicType'))
                # Unassigned song missions must not invalidate unrelated seasons.
                missions = song.get('arenaMissions')
                if missions is None and song.get('arenaPublishedAt') is None:
                    continue
                if missions is not None:
                    if not isinstance(missions, list) or len(missions) != 3:
                        raise PublicQueryError('invalid_source', '歌曲激奏任务格式异常。')
                    for mission in missions:
                        integer(mission)
                integer(song.get('arenaPublishedAt'))
                timestamp(song['arenaPublishedAt'])
            for rank in objects(league.get('ranks')):
                localized_value(rank.get('name'))
                for key in ('id', 'points', 'resetPoints', 'startAt'):
                    integer(rank.get(key))


_CONCURRENCY = 3
_PT_HISTORY_CONCURRENCY = _CONCURRENCY - 1
_PT_HISTORY_BUDGET = 8
_PT_HISTORY_RESERVE = 2
_CACHE_TTL = 60
_TIMEOUT = 25
_OVERVIEW_TIMELINE_TIMEOUT = 6
_OVERVIEW_HISTORY_BUDGET = 12
_SINGLE_HISTORY_TIMEOUT = 5
_RENDER_RESERVE = 2
_CLOSE_RESERVE = .05
_MIN_HISTORY_TRANSFER = .02


def _reply_limit(deadline, *, required=False):
    content = CURRENT_CONTENT_DEADLINE.get()
    if content is None:
        return deadline
    # Current standings still have value when there is no time for optional history.
    reserve = min(_RENDER_RESERVE, max(0, content - time.monotonic()) / 2) if required else _RENDER_RESERVE
    return min(deadline, content - reserve)


@dataclass(frozen=True)
class _TimelineTurn:
    admitted: Event
    timeout: float | None


class _Transfer(Future):
    """One pending read. Reservation and network admission are distinct."""

    def __init__(self, background):
        super().__init__()
        self.background = background
        self.started = False
        self.admissions = set()

    def admit(self):
        self.started = True
        for signal in self.admissions:
            signal.set()
        self.admissions.clear()


class _ReadStopped(PublicQueryError):
    """This caller lost its turn. The source did not report a failure."""


def _remaining(deadline):
    stopped = thread_cancel_event.get()
    if stopped is not None and stopped.is_set():
        raise _ReadStopped('data_unavailable', '本次查询已取消。')
    return _time_left(deadline)


def _time_left(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _ReadStopped('data_unavailable', '读取榜单超时，请稍后重试。')
    return remaining


class PublicQueries:
    query_scope = staticmethod(public_http_scope)

    def __init__(self, *, fetch=None, clock=time.time):
        self.fetch, self.clock = fetch if fetch is not None else partial(public_response, header_retry=False, error_body=True), clock
        self.cache, self.lock = OrderedDict(), RLock()
        self.cooldowns = OrderedDict()
        self.pending = {}
        self.network = BoundedSemaphore(_CONCURRENCY)
        self._capacity = Condition(self.lock)
        self._foreground_waiters = 0
        self._active_pt_histories = 0
        self._history_turn = Condition()
        self._history_reads = {}
        self.on_arena_release = None

    def event_point_page(self, event, first, deadline, *, background=False):
        from .event_points import page
        limit = deadline if background else _reply_limit(deadline, required=True)
        return page(self, event, first, limit, background=background)

    def event_point_pages(self, event, starts, deadline):
        from .event_points import page

        def read_page(first, limited, end):
            return page(self, event, first, end, limited=limited)

        return self._ranking_batch(((first, first) for first in starts), read_page,
                                   'pt-page', _reply_limit(deadline, required=True))

    def event_point_overview(self, event, starts, positions, deadline, *, single):
        """Prioritize current windows and let free workers fetch their timelines."""
        from .event_points import page, snapshot_key, timeline_page, timeline_path, timeline_snapshot

        limit = _reply_limit(deadline, required=True)
        remaining = max(0, limit - time.monotonic())
        # A short query can still fit a fast queued page. Give it up to 300 ms
        # without spending more than a quarter of the remaining window.
        fast_page = min(.3, remaining / 4)
        reserve = min(_PT_HISTORY_RESERVE, max(fast_page, remaining - _PT_HISTORY_BUDGET))

        paths = {p: snapshot_key(event, timeline_path(event, p)) for p in positions}
        order, cached, previous = (), {}, {}
        admitted = {p: Event() for p in positions}
        pages_done = Event()
        pending = set(starts)
        if not pending:
            pages_done.set()
        grace = time.monotonic() + min(_CLOSE_RESERVE, remaining / 8)
        history_end = _reply_limit(deadline)
        history_timeout = None

        def plan_history():
            nonlocal order, history_end, history_timeout
            # Capture hits only when the first timeline worker is ready. An entry
            # that expired during page reads must keep its original network order.
            for p, path in paths.items():
                snapshot = self._cached(path)
                if snapshot is not None:
                    cached[p] = snapshot
                    self.cache.move_to_end(path)
            queued = [p for p in positions if p not in cached]
            # The caller can time out while this worker still holds the lock.
            # Publish a complete mapping in one step.
            order = (*cached, *queued)
            # Only the start is ordered. Once admitted, transfers run concurrently.
            previous.update({p: admitted[prior] for prior, p in zip(queued, queued[1:])})
            if not single:
                now = time.monotonic()
                history_end = min(history_end, now + _PT_HISTORY_BUDGET)
                history_timeout = max(0, history_end - now)
                if len(queued) > _PT_HISTORY_CONCURRENCY:
                    history_timeout -= min(_PT_HISTORY_RESERVE, history_timeout / 4)

        def read(job, limited, end):
            first, slot = job
            if slot is None:
                with self.lock:
                    crowded = len(starts) >= _CONCURRENCY and first != starts[0] and len(pending) > 1
                if crowded:
                    # A page leaving the queue late still gets half of the remaining window.
                    end -= min(reserve, max(0, end - time.monotonic()) / 2)
                try:
                    return page(self, event, first, end, limited=limited)
                except PublicQueryError as exc:
                    if exc.status == 'rate_limited':
                        limited.set()
                    raise
                finally:
                    with self.lock:
                        pending.remove(first)
                        if not pending:
                            pages_done.set()
            pages_done.wait(max(0, grace - time.monotonic()))
            with self.lock:
                if not order:
                    plan_history()
                position = order[slot]
            stop = min(history_end, end)
            if position in cached:
                _remaining(stop)
                return timeline_snapshot(event, position, cached[position])
            turn = _TimelineTurn(admitted[position], history_timeout)
            try:
                if position in previous:
                    previous[position].wait(_remaining(stop))
                return timeline_page(self, event, position, stop, limited=limited, turn=turn)
            except PublicQueryError as exc:
                if exc.status == 'rate_limited':
                    limited.set()
                raise
            finally:
                # Cache hits, cooldowns and aborted reads do not reach the downloader.
                turn.admitted.set()

        jobs = [(first, None) for first in starts] + [(None, i) for i in range(len(positions))]
        results = self._ranking_batch(((job, job) for job in jobs), read, 'pt-overview', limit)
        return ({first: results[first, None] for first in starts},
                {p: results[None, i] for i, p in enumerate(order or positions)})

    def prior_point_samples(self, event, positions):
        """Read only the first validated timeline page. Never refresh its TTL."""
        from .event_points import snapshot_key, timeline_path, timeline_snapshot

        result = {}
        for p in positions:
            key = snapshot_key(event, timeline_path(event, p))
            with self.lock:
                snapshot = self._cached(key, ttl=600)
            if snapshot is not None:
                samples, _ = timeline_snapshot(event, p, snapshot)
                result[p] = samples
        return result

    def event_point_timelines(self, event, positions, deadline, *, rate_limited=False):
        from .event_points import timeline

        def read_history(position, limited, end):
            return tuple(timeline(self, event, position, end, pages=1, limited=limited))

        return self._ranking_batch(((p, p) for p in positions), read_history, 'pt-history', _reply_limit(deadline),
                                   workers=_PT_HISTORY_CONCURRENCY, rate_limited=rate_limited)

    def event_point_player(self, event, profile, deadline):
        from .event_points import player
        return player(self, event, profile, _reply_limit(deadline, required=True))

    def event_point_timeline(self, event, position, deadline, *, pages=4, before=None):
        from .event_points import timeline
        return timeline(self, event, position, _reply_limit(deadline), pages=pages, before=before)

    def _acquire(self, deadline, limited, background, pt_history, transfer=None):
        with self._capacity:
            if not background:
                self._foreground_waiters += 1
            try:
                while True:
                    remaining = _remaining(deadline)
                    if limited is not None and limited.is_set():
                        raise _ReadStopped('rate_limited', '来源限流，请稍后重新查询。')
                    # A timer can wake up a fraction of a clock tick early. Keep
                    # cache hits, but don't dispatch another HTTP request on that tail.
                    if background and remaining < _MIN_HISTORY_TRANSFER:
                        raise _ReadStopped('data_unavailable', '读取榜单超时，请稍后重试。')
                    defer = background and (transfer is None or transfer.background) and self._foreground_waiters
                    full = pt_history and self._active_pt_histories >= _PT_HISTORY_CONCURRENCY
                    if not (defer or full) and self.network.acquire(False):
                        if pt_history:
                            self._active_pt_histories += 1
                        return
                    self._capacity.wait(min(.1, remaining))
            finally:
                if not background:
                    self._foreground_waiters -= 1

    def _check_cooldown(self, path):
        failure = self.cooldowns.get(path)
        if failure:
            remaining = failure[0] - self.clock()
            if remaining > 0:
                raise PublicQueryError(failure[1], failure[2], max(1, int(remaining)))
            del self.cooldowns[path]

    def _cached(self, key, ttl=_CACHE_TTL):
        cached = self.cache.get(key)
        if cached is not None and 0 <= self.clock() - cached.fetched_at < ttl:
            return cached
        return None

    def read(self, path, *, ttl=_CACHE_TTL, project=None, deadline=None, limited=None, background=False,
             cache_key=None, turn=None):
        deadline = time.monotonic()+_TIMEOUT if deadline is None else deadline
        key = path if cache_key is None else cache_key
        while True:
            _remaining(deadline)
            with self.lock:
                cached = self._cached(key, ttl)
                if cached is not None:
                    self.cache.move_to_end(key)
                    break
                self._check_cooldown(path)
                future = self.pending.get(key)
                if future is None:
                    future = self.pending[key] = _Transfer(background)
                    owner = True
                else:
                    owner = False
                    if not background and future.background:
                        future.background = False
                        self._capacity.notify_all()
                    if turn is not None:
                        if future.started:
                            turn.admitted.set()
                        else:
                            future.admissions.add(turn.admitted)
            if owner:
                return self._transfer(path, project, deadline, limited, background, key, future, turn)
            try:
                while not future.done():
                    wait((future,), timeout=min(.1, _remaining(deadline)))
            finally:
                if turn is not None:
                    with self.lock:
                        future.admissions.discard(turn.admitted)
            _remaining(deadline)
            cached = future.result()
            if cached is not None:
                break
            # An abandoned reservation has no response. Compete again under our own limits.
        _remaining(deadline)
        result = project(cached, decode_json(cached.body)) if project is not None else cached
        _remaining(deadline)
        return result

    def _download(self, path, project, deadline, limited, background, turn=None, future=None):
        pt_history = '/points/timeline?' in path
        self._acquire(deadline, limited, background, pt_history, future)
        try:
            if limited is not None and limited.is_set():
                raise _ReadStopped('rate_limited', '来源限流，请稍后重新查询。')
            with self.lock:
                self._check_cooldown(path)
                if future is not None:
                    future.admit()
            if turn is not None:
                turn.admitted.set()
                if turn.timeout is not None:
                    deadline = min(deadline, time.monotonic() + turn.timeout)
            return self._fetch_checked(path, project, deadline)
        except PublicQueryError as exc:
            if limited is not None and exc.status == 'rate_limited':
                limited.set()
            raise
        finally:
            with self._capacity:
                if pt_history:
                    self._active_pt_histories -= 1
                self.network.release()
                self._capacity.notify_all()

    def _transfer(self, path, project, deadline, limited, background, key, future, turn):
        try:
            cached, result = self._download(path, project, deadline, limited, background, turn, future)
            with self.lock:
                if self.pending.get(key) is future:
                    self.cache[key] = cached
                    self.cache.move_to_end(key)
                    while len(self.cache) > 128 or sum(len(s.body) for s in self.cache.values()) > 16_000_000:
                        self.cache.popitem(last=False)
        except _ReadStopped:
            future.set_result(None)
            raise
        except BaseException as exc:
            future.set_exception(exc)
            raise
        else:
            future.set_result(cached)
        finally:
            with self.lock:
                if self.pending.get(key) is future:
                    del self.pending[key]
        _remaining(deadline)
        return result

    def _fetch_checked(self, path, project, deadline):
        try:
            budget = _remaining(deadline)
            status, body, headers = self.fetch(ORIGIN + path, 4_000_000, budget)
        except (ChartDataError, OSError) as exc:
            _remaining(deadline)
            # The HTTP adapter wraps asyncio timeouts in TemporaryFetchError.
            timed_out = isinstance(exc, TimeoutError) or isinstance(exc.__cause__, TimeoutError)
            if timed_out and '/points/' in path and budget < _TIMEOUT:
                raise _ReadStopped('data_unavailable', '读取榜单超时，请稍后重试。') from exc
            raise PublicQueryError('data_unavailable', '公开资料读取失败，请稍后重试。') from exc
        if status != 200:
            code, retry = response_failure(status, body, headers)
            if code == 'rate_limited' and retry is None and path in RELEASE_PATHS.values():
                retry = 60
            message = {'pending': '统计尚未就绪，请稍后重新查询。',
                       'not_found': '该服没有找到对应的公开资料。',
                       'rate_limited': '来源限流，请稍后重新查询。'}.get(code, '来源暂不可用，请稍后重试。')
            if retry is not None and code in ('pending', 'rate_limited'):
                with self.lock:
                    until = self.clock() + retry
                    if path not in self.cooldowns or until >= self.cooldowns[path][0]:
                        self.cooldowns[path] = (until, code, message)
                    self.cooldowns.move_to_end(path)
                    while len(self.cooldowns) > 128:
                        self.cooldowns.popitem(last=False)
            raise PublicQueryError(code, message, retry)
        # An already received response belongs to all callers. Finish validation
        # within the original budget, then check each caller's cancellation separately.
        _time_left(deadline)
        try:
            value = decode_json(body)
            if not isinstance(value, dict):
                raise ValueError('Expected object')
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise PublicQueryError('invalid_source', '来源资料格式异常。') from exc
        _time_left(deadline)
        snapshot = PublicSnapshot(body, self.clock(), path)
        # Validate the resource before replacing the last successful snapshot.
        result = project(snapshot, value) if project is not None else snapshot
        return snapshot, result

    def release_delay(self):
        with self.lock:
            now = self.clock()
            delay = release_retry_after()
            for path in RELEASE_PATHS.values():
                if path in self.cooldowns:
                    delay = max(delay, self.cooldowns[path][0] - now)
            return delay

    def catalog_published(self, before, after):
        with self.lock:
            for server, path in RELEASE_PATHS.items():
                if before.get(server) != after.get(server):
                    self.cache.pop(path, None)
                    self.pending.pop(path, None)

    def _release(self, server, deadline, *, background=False):
        path = RELEASE_PATHS[server]

        def project(snapshot, value):
            return release_identity(value, server)

        if background:
            result = self._download(path, project, deadline, None, True)[1]
            _time_left(deadline)
            return result
        return self.read(path, project=project, deadline=deadline)

    def catalog_releases(self):
        """Anonymous change hints only. The catalog owner verifies and publishes both releases."""
        deadline = time.monotonic() + 12
        with public_http_scope():
            return {server: self._release(server, deadline, background=True)
                    for server in ('jp', 'intl')}

    def arena(self, region, *, deadline=None):
        region = region_value(region)
        server = 'jp' if region == 'jp' else 'intl'

        def read_limit():
            return _reply_limit(deadline if deadline is not None else time.monotonic() + _TIMEOUT, required=True)

        try:
            identity = self._release(server, read_limit())
        except ChartDataError as exc:
            raise PublicQueryError('invalid_source', '竞技场资料版本身份异常。') from exc
        notify = self.on_arena_release
        if notify is not None:
            notify(identity)
        path = f'/api/v1/servers/{server}/arena?' + urlencode({'release': identity['releaseId'], 'projection': 3})
        return self.read(path, ttl=1800, deadline=read_limit(), cache_key=(path, identity['sourceId']),
                         project=partial(self._arena_view, identity=identity, server=server, region=region))

    @staticmethod
    def _arena_view(snapshot, value, *, identity, server, region):
        if value.get('schema') != 'haneoka-arena-v1' or value.get('identity') != {
                key: identity[key] for key in ('server', 'releaseId', 'sourceId')}:
            raise PublicQueryError('invalid_source', '竞技场资料版本不一致。')
        if not isinstance(value.get('entries'), dict):
            raise PublicQueryError('invalid_source', '竞技场目录不完整。')
        arena_document(value)
        def artwork(path):
            try:
                return asset_url(urlsplit(path).path, identity['releaseId']) if isinstance(path,str) else ''
            except ValueError:
                return ''
        images=value.get('images',{})
        value['images']={group:{key:artwork(path) for key,path in rows.items()}
                         for group,rows in images.items() if group in {'ranks','missions'} and isinstance(rows,dict)} if isinstance(images,dict) else {}
        for season in value['entries'].values():
            for key in ('dailyRewards','seasonRewards','rankingRewards'):
                for reward in season.get(key,[]):reward['image']=artwork(reward.get('image'))
            if 'seasonRewards' in season:
                season['seasonRewards'] = list(_season_rewards(season, server))
            for league in season['leagues']:
                for reward in league.get('promotionRewards',[]):reward['image']=artwork(reward.get('image'))
                for row, field in [(league, 'image'), *((s, 'jacketThumbUrl') for s in league['songs'])]:
                    path = row.get(field, '')
                    try:
                        row[field] = asset_url(urlsplit(path).path, identity['releaseId']) if isinstance(path, str) else ''
                    except ValueError:
                        row[field] = ''
        return PublicSnapshot(json.dumps(value, ensure_ascii=False).encode(), snapshot.fetched_at, server, identity['releaseId'],
                              provider='haneoka', game_region=region, resource_server=server,
                              source_id=identity['sourceId'], freshness='fresh')

    ranking_cards = staticmethod(cards_for)
    arena_players = staticmethod(arena_players)
    arena_entry = staticmethod(arena_entry)

    def arena_player(self, region, band, season, profile, *, deadline=None):
        """Public exact-ID endpoint only. A miss is not proof for any earlier snapshot."""
        region = region_value(region)
        band, season = integer(band, minimum=1), integer(season, minimum=1)
        if not isinstance(profile, str) or not re.fullmatch(r'[1-9][0-9]{0,18}', profile):
            raise PublicQueryError('invalid_arguments', '玩家 ID 格式无效。')
        path = (f'/api/v1/game/records/{region}/arena/seasons/{season}/leagues/{band}/search?'
                + urlencode({'profileId': profile}))

        def project(snapshot, value):
            if (value.get('region') != region or str(value.get('seasonId')) != str(season)
                    or str(value.get('bandId')) != str(band) or value.get('profileId') != profile
                    or 'row' not in value):
                raise PublicQueryError('invalid_source', '激奏榜玩家身份不一致。')
            stamp = integer(value.get('observedAtMs'), minimum=1)
            timestamp(stamp)
            limit = integer(value.get('searchedTo'))
            row = value['row']
            if row is None:
                return None
            if (not isinstance(row, dict) or row.get('profileId') != profile
                    or integer(row.get('rank'), minimum=1) > limit or not isinstance(row.get('name'), str)):
                raise PublicQueryError('invalid_source', '激奏榜玩家记录无效。')
            integer(row.get('point'))
            return stamp, row

        return self.read(path, project=project, deadline=deadline)

    def arena_player_timeline(self, region, season, band, profile, *, deadline):
        region = region_value(region)
        band, season = integer(band, minimum=1), integer(season, minimum=1)
        if not isinstance(profile, str) or not re.fullmatch(r'[1-9][0-9]{0,18}', profile):
            raise PublicQueryError('invalid_arguments', '玩家 ID 格式无效。')
        path = (f'/api/v1/game/records/{region}/arena/seasons/{season}/leagues/{band}/timeline?'
                + urlencode({'profileId': profile}))

        def project(snapshot, value):
            for key, expected in (('region', region), ('seasonId', season), ('bandId', band), ('profileId', profile)):
                if key in value and str(value[key]) != str(expected):
                    raise PublicQueryError('invalid_source', '激奏玩家历史身份不一致。')
            points = value.get('player')
            if not isinstance(points, list) or len(points) > 20000:
                raise PublicQueryError('invalid_source', '激奏玩家历史格式异常。')
            result = []
            for point in points:
                if not isinstance(point, list) or len(point) != 3:
                    raise PublicQueryError('invalid_source', '激奏玩家历史记录异常。')
                at, rank, ap = point
                timestamp(integer(at, minimum=1))
                if result and at <= result[-1][0]:
                    raise PublicQueryError('invalid_source', '激奏玩家历史时间异常。')
                result.append((at, integer(rank, minimum=1), integer(ap)))
            return tuple(result)

        return self.read(path, ttl=120, project=project, deadline=_reply_limit(deadline))

    def arena_populations(self, region, season, bands, *, deadline):
        def read_band(band, limited, end):
            return self.arena_population(region, season, band, deadline=end, limited=limited)

        items = (((season, band), band) for band in bands)
        return self._ranking_batch(items, read_band, 'arena-population', deadline, history_region=region)

    def arena_population(self, region, season, band, *, deadline, limited=None):
        """Convert Haneoka's cumulative threshold counts into disjoint bins for this league."""
        region = region_value(region)
        if any(type(v) is not int or v < 1 for v in (season, band)):
            raise PublicQueryError('invalid_arguments', '激奏赛季或乐队无效。')
        path = f'/api/v1/game/records/{region}/arena/seasons/{season}/leagues/{band}/timeline?detail=tiers'

        def project(snapshot, value):
            for key, expected in (('region', region), ('seasonId', season), ('bandId', band)):
                if key in value and str(value[key]) != str(expected):
                    raise PublicQueryError('invalid_source', '激奏人数身份不一致。')
            data = value.get('population')
            if data is None:
                return None
            if not isinstance(data, dict):
                raise PublicQueryError('invalid_source', '激奏人数格式异常。')
            at = integer(data.get('observedAtMs'), minimum=1)
            timestamp(at)
            total = integer(data.get('total'))
            thresholds = {0: total}
            seen = set()
            for row in objects(data.get('atLeast')):
                minimum = integer(row.get('threshold'))
                count = integer(row.get('count'))
                if minimum in seen or count > total or minimum == 0 and count != total:
                    raise PublicQueryError('invalid_source', '段位人数与总人数不一致。')
                thresholds[minimum] = count
                seen.add(minimum)
            bins = []
            higher = 0
            for minimum, count in sorted(thresholds.items(), reverse=True):
                if count < higher:
                    raise PublicQueryError('invalid_source', '段位累计人数异常。')
                bins.append((minimum, count - higher))
                higher = count
            return at, total, tuple(bins) if seen else ()

        return self.read(path, ttl=1800, project=project, deadline=deadline, limited=limited)

    def arena_cutoffs(self, region, season, band, *, deadline=None):
        """Project all declared milestones from the same cached response as the legacy four."""
        return self.arena_timeline(region, season, band, deadline=deadline, extended=True)

    def arena_timeline(self, region, season, band, *, deadline=None, limited=None, extended=False):
        """Decode declared AP cutoffs. A standings snapshot is never historical series data."""
        region = region_value(region)
        if any(type(v) is not int or v < 1 for v in (season, band)):
            raise PublicQueryError('invalid_arguments', '激奏赛季或乐队无效。')
        path = f'/api/v1/game/records/{region}/arena/seasons/{season}/leagues/{band}/timeline'

        def project(snapshot, value):
            for key, expected in (('region', region), ('seasonId', season), ('bandId', band)):
                if key in value and str(value[key]) != str(expected):
                    raise PublicQueryError('invalid_source', '激奏历史榜线身份不一致。')
            series = {rank: {} for rank in ARENA_HISTORY_RANKS}
            ranks = ARENA_HISTORY_RANKS
            if 'cutoffRanks' in value:
                declared = value['cutoffRanks']
                if (not isinstance(declared, list)
                        or any(type(rank) is not int or rank < 1 for rank in declared)
                        or len(set(declared)) != len(declared)
                        or not series.keys() <= set(declared)):
                    raise PublicQueryError('invalid_source', '激奏历史榜线档位声明无效。')
                ranks = tuple(declared)
                if extended:
                    series.update((rank, {}) for rank in ranks if rank <= 100)
            previous = 0
            for i, item in enumerate(objects(value.get('cutoffs'))):
                if i % 128 == 0:
                    _time_left(deadline)
                at = integer(item.get('atMs'), minimum=1)
                timestamp(at)
                scores = item.get('scores')
                if at <= previous or not isinstance(scores, list) or len(scores) not in (len(ARENA_HISTORY_RANKS), len(ranks)):
                    raise PublicQueryError('invalid_source', '激奏历史榜线顺序或档位异常。')
                previous = at
                # Older compact rows keep their fixed four-column order even in a mixed response.
                row_ranks = ranks if len(scores) == len(ranks) else ARENA_HISTORY_RANKS
                for rank, score in zip(row_ranks, scores):
                    if score is not None:
                        if not isinstance(score, str) or not re.fullmatch(r'0|[1-9][0-9]{0,15}', score):
                            raise PublicQueryError('invalid_source', '激奏历史 AP 格式异常。')
                        score = integer(int(score)) or None
                    if rank in series:
                        series[rank][at] = score
            return series

        # Optional history must not consume a full board timeout for every season.
        if deadline is None:
            deadline = _reply_limit(time.monotonic() + _SINGLE_HISTORY_TIMEOUT)
        return self.read(path, ttl=180, project=project, deadline=deadline, limited=limited,
                         background=limited is not None)

    def arena_timelines(self, region, season, bands, *, rate_limited=False, deadline=None):
        """One timeline per league, sharing the foreground deadline and rate limit."""
        limit = _reply_limit(time.monotonic() + _OVERVIEW_HISTORY_BUDGET)
        deadline = min(limit, deadline) if deadline is not None else limit

        def read_band(band, limited, end):
            return self.arena_timeline(region, season, band, deadline=end, limited=limited, extended=True)

        items = (((season, band), band) for band in bands)
        return self._ranking_batch(items, read_band, 'arena-history', deadline,
                                 history_region=region, rate_limited=rate_limited)

    def board(self, request, season, thresholds=(), *, deadline=None, limited=None):
        request = replace(request, region=region_value(request.region))
        if (type(request.first) is not int or type(request.last) is not int or request.first < 1
                or not request.first <= request.last < request.first + 100):
            raise PublicQueryError('invalid_arguments', '排名位置窗口必须为连续最多100行。')
        population = request.mode == '人数'
        if population and not thresholds:
            raise PublicQueryError('data_unavailable', '该联赛暂无段位门槛资料，无法查询段位人数。')
        operation = 'population' if population else 'ranking'
        # The upstream fills a 100-row window starting at the requested position.
        # Align a request contained in one page so it doesn't need the following page.
        page_first = (request.first - 1) // 100 * 100 + 1
        source_first = page_first if request.last < page_first + 100 else request.first
        query = {'thresholds': ','.join(map(str, thresholds))} if population else {'start': source_first}
        path = (f'/api/v1/game/records/{request.region}/arena/seasons/{season}/leagues/{request.band}/'
                + operation + '?' + urlencode(query))
        project = partial(self._board_view, request=request, season=season, thresholds=thresholds, source_first=source_first)
        return self.read(path, ttl=1800 if population else 60, project=project, deadline=deadline, limited=limited)

    def board_pages(self, requests, season, *, deadline=None):
        """Read all selected Arena pages within one HTTP budget. Keep partial results."""
        limit = _reply_limit(time.monotonic() + _TIMEOUT, required=True)
        deadline = min(deadline, limit) if deadline is not None else limit

        def read_page(request, limited, end):
            return self.board(request, season, deadline=end, limited=limited)

        items = (((r.band, r.first), r) for r in requests)
        return self._ranking_batch(items, read_page, 'arena-page', deadline)

    def _history_delay(self, resource):
        # Stagger the last lane across batches. Aim to leave a standalone read
        # half a second to receive its reply even if the first two take six seconds.
        active = {key for key, _ in self._history_reads.values()}
        if resource in active or len(active) < _CONCURRENCY - 1:
            return 0
        earliest = min(end for _, end in self._history_reads.values())
        return earliest - time.monotonic() - (_SINGLE_HISTORY_TIMEOUT - .5)

    def _ranking_batch(self, items, read_item, thread_name, deadline, *, history_region=None, rate_limited=False,
                       workers=_CONCURRENCY):
        limited = Event()
        if rate_limited:
            limited.set()
        items = dict(items)
        queue = deque(items.items())
        results = {}
        last_end = 0
        changed = self._history_turn if history_region else Condition()
        stopped = thread_cancel_event.get()
        available = deadline - time.monotonic()
        if available <= 0 or stopped and stopped.is_set():
            return {key: PublicQueryError('data_unavailable', '读取榜单超时或查询已取消。') for key in items}
        # Leave time inside the shared deadline to release reservations and close HTTP scopes.
        read_until = deadline - min(_CLOSE_RESERVE, available / 10)

        def worker():
            nonlocal last_end
            reader = object()
            with public_http_scope():
                while True:
                    with changed:
                        if (history_region and queue and not limited.is_set()
                                and read_until - time.monotonic() > _SINGLE_HISTORY_TIMEOUT - .5):
                            delay = min(self._history_delay((history_region, queue[0][0])),
                                        read_until - time.monotonic())
                            if delay > 0 and changed.wait(delay):
                                continue
                        if not queue or time.monotonic() >= read_until or stopped and stopped.is_set():
                            return
                        key, item = queue.popleft()
                        last_end = deadline
                        if history_region:
                            last_end = min(deadline, time.monotonic() + _OVERVIEW_TIMELINE_TIMEOUT)
                            self._history_reads[reader] = ((history_region, key), last_end)
                        end = min(last_end, read_until)
                    try:
                        value = read_item(item, limited, end)
                        _remaining(end)
                    except PublicQueryError as exc:
                        if exc.status == 'rate_limited':
                            limited.set()
                        value = exc
                    finally:
                        if history_region:
                            with changed:
                                del self._history_reads[reader]
                                changed.notify_all()
                    with changed:
                        results[key] = value

        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix=thread_name)
        pending = set()
        try:
            pending = {pool.submit(copy_context().run, worker) for _ in range(min(len(items), workers))}
            while pending:
                with changed:
                    limit = deadline if queue else last_end
                remaining = limit - time.monotonic()
                if remaining <= 0:
                    break
                if stopped and stopped.is_set():
                    _, pending = wait(pending, timeout=min(.12, remaining))
                    break
                done, pending = wait(pending, timeout=min(.05, remaining), return_when=FIRST_COMPLETED)
                for job in done:
                    job.result()
        finally:
            with changed:
                queue.clear()
                changed.notify_all()
                finished = results.copy()
            # A non-interruptible decode or connection close still owns its slot
            # and scope until it unwinds. Never wait past the caller's budget.
            pool.shutdown(wait=not pending, cancel_futures=True)
        for key in items:
            if key not in finished:
                finished[key] = PublicQueryError('data_unavailable', '读取榜单超时或查询已取消。')
        return finished

    def _board_view(self, snapshot, value, *, request, season, thresholds, source_first):
        population = request.mode == '人数'
        if (value.get('region') != request.region or str(value.get('seasonId')) != str(season)
                or str(value.get('bandId')) != str(request.band)):
            raise PublicQueryError('invalid_source', '竞技场榜单身份不一致。')
        timestamp(value.get('observedAtMs'))
        if value.get('provider') is not None and not isinstance(value['provider'], str):
            raise PublicQueryError('invalid_source', '榜单来源格式异常。')
        if population:
            if value.get('maxRank') is not None:
                integer(value['maxRank'])
            tiers = objects(value.get('tiers'))
            if tuple(integer(row.get('threshold')) for row in tiers) != thresholds:
                raise PublicQueryError('invalid_source', '段位门槛与请求不一致。')
            for row in tiers:
                integer(row.get('count'))
        else:
            rows = objects(value.get('rows'))
            source_last = source_first + 99
            if len(rows) > 100 or value.get('start', source_first) != source_first or value.get('end', source_last) != source_last:
                raise PublicQueryError('invalid_source', '排名位置窗口异常。')
            previous = 0
            for position, row in enumerate(rows, source_first):
                rank = row.get('rank')
                if rank is not None:
                    integer(rank, minimum=1)
                    if not previous <= rank <= position:
                        raise PublicQueryError('invalid_source', '显示名次顺序异常。')
                    previous = rank
                point = row.get('point')
                if point is not None:
                    integer(point)
                if not isinstance(row.get('name'), str):
                    raise PublicQueryError('invalid_source', '排名窗口异常。')
                if row.get('profileId') is not None and not isinstance(row['profileId'], str):
                    raise PublicQueryError('invalid_source', '公开玩家ID格式异常。')
                row.update(position=position, rawRank=None,
                           pointState='source_zero' if point == 0 else 'value' if point is not None else 'null' if 'point' in row else 'missing')
            snapshot = replace(snapshot, body=json.dumps(value, ensure_ascii=False).encode())
        return observed_snapshot(snapshot, value, request.region, self.clock(), 1800 if population else 1200)

    def arena_attribute(self, region, value, snapshot, release):
        server='jp' if region=='jp' else 'intl'
        if not snapshot or snapshot.get('identities',{}).get(server,{}).get('releaseId')!=release:
            return ''
        path=snapshot.get('documents',{}).get(server,{}).get('ui-marks',{}).get(f'sp_icon_live_music_type_{value}.png')
        if not isinstance(path,str) or not path.startswith('runtime/'):
            return ''
        try:
            return asset_url(f'/runtime/{server}/'+path.removeprefix('runtime/'),release)
        except ValueError:
            return ''
