# L3
# Input: Validated personal ranking request and the configured ranking repositories.
# Output: Board-independent player reports, records or dated histories for a single region.
# Pos: Query / 查榜线 查岗 and 查激奏榜线 查岗.
# Effects: Foreground ranking reads and the existing opt-in Arena history capture.
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
import json
import time

from ..domain.public_queries import ArenaRequest, PublicQueryError
from ..domain.query_cancellation import thread_cancel_event
from ..domain.ranking_history import personal_history
from ..domain.ranking_scores import DEFAULT_SONG_SCORE_LIMIT
from ..domain.player_watch import Frame
from ..domain.regions import REGIONS
from ..domain.watch_activity import MINUTE, Measurement, duel
from ..domain.watch_records import Board, Period, PlayerHistory, Standing, WatchAnswer, placement, summarize, with_arena_days
from .arena_metrics import bounds, reference_key, speed_report
from .entity_lexicon import BANDS
from .event_cutoff_query import SourceError, event_ranking_format, with_current_event
from .public_queries import _arena_season
from .ranking_periods import enrich_event, period_matches
from .ranking_reports import historical_report, trend_report
from .watch_arena import arena_frames, arena_latest, arena_pages, arena_race_frames
from .watch_request import parse_watch


def _period(data, arena):
    if arena:
        return Period(data['seasonId'], '激奏舞台', data['startAt'], data['endAt'])
    return Period(int(data.event_id), data.title, data.start_ms, data.end_ms, data.banner,
                  data.server, data.source, data.metadata_version, data.asset_version)


def _boards(data, request):
    if request.arena:
        available = {league['bandId'] for league in data['leagues']}
        return [(Board(BANDS[band], band=band), band) for band in request.bands or BANDS if band in available]
    result = []
    if request.scope != 'song' and event_ranking_format(data).total_enabled is not False:
        if data.songs or data.total_ranking_enabled:
            result.append((Board('总榜'), None))
    if request.scope != 'total':
        for song in data.songs:
            if not song.enabled:
                continue
            result.append((Board(song.title, song.music_id, song.jacket), song))
    return result


def _disputed(saved, latest, profile):
    """Exact-ID responses may omit a position. Compare only independently verified fields."""
    if saved.unreliable:
        return True
    a, b = saved.rows.get(profile), latest.rows.get(profile)
    if not a or not b:
        # A complete first page only rules out positions on that page.
        def on_first_page(entry):
            return entry is not None and (entry.position if entry.position is not None else entry.rank or 101) <= 100
        return saved.complete and on_first_page(b) or latest.complete and on_first_page(a)
    return (a.score != b.score or a.source_zero != b.source_zero
            or None not in (a.position, b.position) and a.position != b.position
            or None not in (a.rank, b.rank) and a.rank != b.rank)


def _identity(frame, request):
    if request.profile:
        return request.profile
    if frame is not None:
        return next((k for k, v in frame.rows.items() if v.position == request.position), None)
    return None


def _board_key(period, target, *, arena=False, profile=None, position=None):
    board = target if arena else (target.challenge_id, target.music_id) if target else None
    return period.identity, period.start, period.end, board, profile if arena else None, position if arena else None


def _matches(period, ranges, dates, region):
    if not period_matches(ranges, period.identity):
        return False
    if not dates:
        return True
    return bool(period.start and dates.contains(datetime.fromtimestamp(period.start / 1000, REGIONS[region].tz).date()))


class _Reader:
    def __init__(self, repository, request):
        self.repository, self.request = repository, request
        self.source = getattr(repository, 'event_cutoffs', None) if request.arena else repository.event_cutoffs
        self.observations = getattr(self.source, 'player_observations', None)
        self.deadline = time.monotonic() + 12 if request.arena else self.source.deadline()
        self.catalog = None
        self.archive = None
        self.cache = {}
        self.failures = {}
        self.preloaded = (None, {})
        self.current = None

    def active(self):
        stop = thread_cancel_event.get()
        clock = time.monotonic if self.request.arena else self.source.monotonic
        return clock() < self.deadline and (stop is None or not stop.is_set())

    def available(self):
        r = self.request
        if self.archive is None:
            if r.arena:
                now = int(self.repository.public_queries.clock()*1000)
                self.archive = tuple(d for d in self.catalog['entries'].values() if d['startAt'] <= now)
            else:
                now = int(getattr(self.source, 'clock', time.time)()*1000)
                events = self.observations.events(r.region, self.deadline)
                if r.anchor_selection.offset or r.selection.offset:
                    events = with_current_event(events, self.source, r.region, self.deadline)
                self.archive = tuple(d for d in events if d.server == r.region and (not d.start_ms or d.start_ms <= now))
        return self.archive

    def anchor(self):
        r = self.request
        if r.anchor_selection.offset:
            items = sorted(self.available(), key=lambda d: _period(d, r.arena).start or 0, reverse=True)
            return next(iter(r.anchor_selection.select(items)), None)
        if r.anchor is None and r.filters.dates:
            def local(value):
                return datetime.fromtimestamp(value / 1000, REGIONS[r.region].tz).date()
            candidates = [d for d in self.available() if (p := _period(d, r.arena)).start and p.end
                          and r.filters.dates.overlaps(local(p.start), local(p.end))]
            if len(candidates) > 1:
                raise PublicQueryError('ambiguous', '日期涉及多期，请加赛季或活动 ID。')
            return next(iter(candidates), None)
        if r.anchor is not None or r.anchor_dates:
            ids = ((r.anchor, r.anchor),) if r.anchor else ()
            matches = [d for d in self.available() if _matches(_period(d, r.arena), ids, r.anchor_dates, r.region)]
            if len(matches) > 1:
                choices = '、'.join(f'id{_period(d, r.arena).identity}' for d in matches[:12])
                raise PublicQueryError('ambiguous', f'找到多期，请指定其中一期。{choices}')
            return next(iter(matches), None)
        if r.arena:
            return _arena_season(self.catalog, None, self.repository.public_queries.clock() * 1000)
        self.current = self.source.event(r.region, self.deadline)
        return self.current

    def decorated(self, data):
        if self.request.arena:
            return data
        if data.server != self.request.region:
            raise PublicQueryError('invalid_source', '榜单区服不一致。')
        return enrich_event(self.repository, data, self.deadline)

    def preload(self, data, boards, *, anchor=False):
        r = self.request
        if not r.arena and anchor and r.mode == 'history':
            self.load_standings([(_period(data, False), data, boards)], None)
        if r.arena and self.active():
            sid = data['seasonId']
            position = r.position if anchor else None
            bands = tuple(target for _, target in boards)
            self.preloaded = (sid, arena_pages(self.repository, r.region, data, bands, position, self.deadline))

    def load_standings(self, periods, profiles):
        pending = {}
        for period, data, boards in periods:
            for _, target in boards:
                key = _board_key(period, target)
                if key not in self.cache:
                    pending[key] = data, target
        if not pending:
            return
        results = self.observations.latest_many(pending, profiles, deadline=self.deadline)
        for key in pending:
            frame, error = results.get(key, (None, 'total_history_interrupted'))
            self.cache[key] = frame
            if error:
                timed_out = error in ('total_history_interrupted', 'player_history_incomplete',
                                      'player_board_timeout')
                self.failures[key] = '查询超时' if timed_out else '读取失败'

    def check_history_failure(self):
        if '查询超时' in self.failures.values() or not self.active():
            raise PublicQueryError('data_unavailable', '战绩查询超时，请缩小期数范围后重试。')
        if self.failures:
            raise PublicQueryError('data_unavailable', '战绩读取失败，请稍后重试。')

    def latest(self, data, target, *, anchor=False, profile=None):
        r = self.request
        period = _period(data, r.arena)
        position = r.position if anchor else None
        key = _board_key(period, target, arena=r.arena, profile=profile, position=position)
        if key not in self.cache:
            if not self.active():
                return None
            if r.arena:
                sid, pages = self.preloaded
                frame = arena_latest(self.repository, r.region, data, target, position=position, profile=profile,
                                     pages=pages if sid == period.identity else None, deadline=self.deadline)
                if r.mode == 'history' and profile:
                    old = arena_frames(self.repository, r.region, data, target, {profile})
                    saved = next((f for f in reversed(old) if profile in f.rows or f.complete), None)
                    if saved and (frame is None or saved.stamp > frame.stamp):
                        frame = saved
                if anchor and r.mode == 'history' and (owner := _identity(frame, r)):
                    # Keep the selected position on this season and league, even beyond page one.
                    self.cache[_board_key(period, target, arena=True, profile=owner)] = frame
            else:
                frame = self.observations.latest(data, target, deadline=self.deadline)
            self.cache[key] = frame
        frame = self.cache[key]
        if anchor and self.current is not None and (frame is None or data.source != 'haneoka') and self.active():
            song = next((s for s in self.current.songs if s.challenge_id == target.challenge_id), None) if target else None
            fresh = self.observations.current(self.current, song, deadline=self.deadline)
            if fresh and (not frame or fresh.stamp >= frame.stamp):
                self.cache[key] = frame = fresh
                self.failures.pop(key, None)
        return frame

    def series(self, data, target, profile, latest):
        if latest and latest.legacy_archive:
            return (latest,)  # An old observation is not part of the official change series.
        r = self.request
        players = {profile} if profile else None
        if r.arena:
            frames = arena_frames(self.repository, r.region, data, target, players)
        elif self.active() and (profile or not latest):
            frames = self.observations.read(data, target, players=players, deadline=self.deadline, details=True)
        else:
            frames = ()
        if latest is None:
            return frames
        if any(f.stamp == latest.stamp and f.truncated for f in frames):
            latest = replace(latest, truncated=True)
        if r.arena and profile and any(_disputed(f, latest, profile) for f in frames if f.stamp == latest.stamp):
            latest = replace(latest, unreliable=True)
        # A position locks the foreground observation. A profile lookup can lag local history.
        newer = tuple(f for f in frames if f.stamp > latest.stamp) if r.arena and r.profile else ()
        return tuple(f for f in frames if f.stamp < latest.stamp) + (latest,) + newer

    def history(self, answer, subjects, origins=None):
        r = self.request
        periods = []
        for data in self.available():
            period = _period(data, r.arena)
            if _matches(period, r.ranges, r.dates, r.region) and _boards(data, r):
                periods.append((period, data))
        if not periods:
            if not r.arena:
                self.check_history_failure()
            raise PublicQueryError('not_found', '筛选范围内没有可查的榜单。')
        periods.sort(key=lambda p: (p[0].start or 0, p[0].identity), reverse=True)
        periods = r.selection.select(periods)
        rows = {key: [] for key in subjects}
        profiles = dict(subjects)
        prepared = []
        for _, data in periods:
            data = self.decorated(data)
            period = _period(data, r.arena)
            boards = _boards(data, r)
            prepared.append((period, data, boards))
        if not r.arena:
            self.load_standings(prepared, subjects)
        for period, data, boards in prepared:
            self.preload(data, boards)
            for key in subjects:
                current = []
                for board, target in boards:
                    frame = self.latest(data, target, profile=key)
                    row = placement(board, frame, key)
                    if self.failures and (state := self.failures.get(_board_key(period, target))):
                        row = replace(row, state=state)
                    current.append(row)
                    if row.entry and profiles[key] is None:
                        profiles[key] = row.entry
                if current:
                    rows[key].append((period, tuple(current)))
        score_limit = getattr(self.source, 'score_display_limit', DEFAULT_SONG_SCORE_LIMIT)
        histories = tuple(PlayerHistory(key, profiles[key], tuple(rows[key]),
                                        tuple((origins or {}).get(key, ())),
                                        personal_history(rows[key], r.arena, score_limit=score_limit)) for key in subjects)
        if not any(row.observed for player in histories for _, items in player.periods for row in items):
            if not r.arena:
                self.check_history_failure()
            raise PublicQueryError('data_unavailable', '暂无可核对的历届战绩。')
        return replace(answer, histories=histories)

    def compare(self, answer):
        r = self.request
        items = []
        for data in self.available():
            period = _period(data, r.arena)
            if not period.start or not period.end or not _matches(period, (), r.anchor_dates, r.region):
                continue
            boards = _boards(data, r)
            if boards:
                items.append((period, data, boards))
        return historical_report(self, answer, items)

    def contest(self, answer, data, period, board, band):
        r = self.request
        requests = (r, replace(r, position=r.opponent[0], profile=r.opponent[1]))
        if r.window.dated:
            window = bounds(r, period, int(self.repository.public_queries.clock()*1000))
            series, selected = arena_race_frames(self.repository, r.region, data, band, period.end-period.start,
                                                 self.deadline, positions=range(1, 101), bounds=window)
            if not series:
                raise PublicQueryError('no_history', '该时段暂无可对比的观测。')
            players = tuple(reference_key(self, req, data, band, series, selected) for req in requests)
            if players[0] and players[0] == players[1]:
                raise PublicQueryError('invalid_arguments', '请指定两位不同的玩家。')
            identities = tuple(req.profile or '—' for req in requests)
            return self.duel_answer(answer, period, board, series, players, identities)
        duration = period.end-period.start if r.window.whole else r.duration*MINUTE
        frames = []
        cached = {}
        if all((req.position or 1) <= 100 for req in requests):
            request = ArenaRequest(region=r.region, band=band, mode='榜单', first=1, last=100)
            try:
                cached[band, 1] = self.repository.public_queries.board(request, period.identity, deadline=self.deadline)
            except PublicQueryError as exc:
                cached[band, 1] = exc
        for req in requests:
            if frames and frames[0] and ((req.profile and req.profile in frames[0].rows) or
                                        (req.position and _identity(frames[0], req))):
                frames.append(frames[0])
            else:
                frames.append(arena_latest(self.repository, r.region, data, band, deadline=self.deadline,
                                           position=req.position, profile=req.profile, pages=cached))
        players = tuple(_identity(f, req) for f, req in zip(frames, requests))
        if players[0] and players[0] == players[1]:
            raise PublicQueryError('invalid_arguments', '请指定两位不同的玩家。')
        identities = players
        latest = None
        if all(players):
            series = arena_frames(self.repository, r.region, data, band, set(players))
            if all(f and not f.unreliable for f in frames) and frames[0].stamp == frames[1].stamp:
                at = frames[0].stamp
                latest = Frame(at, {k: f.rows[k] for k, f in zip(players, frames) if k in f.rows}, False)
                if not any(_disputed(f, latest, k) for f in series if f.stamp == at for k in players):
                    series = tuple(f for f in series if f.stamp < at) + (latest,)
                else:
                    series = ()
            elif any(req.position for req in requests):
                series = ()
        else:
            series = ()
        if latest and len(latest.rows) == 2 and cached and series and all(
                latest.rows[k].position for k in players):
            # The private player timeline may only have the foreground page.
            # Reuse the trusted end response to include the existing public race samples.
            positions = tuple(latest.rows[k].position for k in players)
            public, selected = arena_race_frames(self.repository, r.region, data, band, duration,
                                                 self.deadline, positions=positions, snapshot=cached[band, 1],
                                                 confirmed=latest)
            if len(public) >= 2 and all(p in selected for p in positions):
                series = tuple(replace(frame, rows={k: frame.rows[selected[p]] for k, p in zip(players, positions)
                                                    if selected[p] in frame.rows}) for frame in public[:-1]) + (latest,)
        elif not series and not any(frames) and all(req.position for req in requests) and (
                self.repository.public_queries.clock()*1000 > period.end):
            positions = tuple(req.position for req in requests)
            series, selected = arena_race_frames(self.repository, r.region, data, band, duration,
                                                  self.deadline, positions=positions, snapshot=cached.get((band, 1)))
            players = tuple(selected.get(p) for p in positions)
            identities = ('—', '—')
        return self.duel_answer(answer, period, board, series, players, identities)

    def duel_answer(self, answer, period, board, series, players, identities):
        r = self.request
        minutes = None if r.window.whole or r.window.dated else r.duration
        blocks = duel(series, players, minutes, r.region) if all(players) else ()
        if not blocks:
            raise PublicQueryError('no_history', '没有找到两位玩家在该时段的共同观测。')
        sections = []
        for i, key in enumerate(players):
            row = placement(replace(board, title=board.title + '  ' + 'AB'[i]), series[-1], key)
            sections.append(replace(row, profile=identities[i], measurement=Measurement(blocks=blocks if i else ())))
        return replace(answer, period=period, sections=tuple(sections), filter_label=r.window.label(60))

    def execute(self):
        r = self.request
        dates = r.dates if r.mode == 'history' else r.anchor_dates
        answer = WatchAnswer(r.region, r.arena, r.mode, filter_label=dates.label if dates else '')
        if r.arena:
            snapshot = self.repository.public_queries.arena(r.region, deadline=self.deadline)
            if snapshot.game_region != r.region:
                raise PublicQueryError('invalid_source', '赛季区服不一致。')
            self.catalog = json.loads(snapshot.body)
            answer = replace(answer, arena_release=snapshot.release, arena_source_id=snapshot.source_id)
        elif self.observations is None:
            raise PublicQueryError('data_unavailable', '玩家历史暂不可用。')
        if r.mode in ('speed', 'hourly', 'population', 'race', 'periods') and not self.active():
            raise PublicQueryError('data_unavailable', '本次查询已取消。')
        if r.mode == 'history' and r.profile:
            return self.history(answer, {r.profile: None})
        if r.mode in ('periods', 'population'):
            return self.compare(answer)
        if r.mode == 'records' and r.filters.label:
            answer = replace(answer, filter_label=r.filters.label)
        data = self.anchor()
        if data is None:
            raise PublicQueryError('not_found', '没有找到指定赛季。' if r.arena else '没有找到指定活动。')
        data = self.decorated(data)
        period = _period(data, r.arena)
        boards = _boards(data, r)
        if not boards:
            if r.arena:
                raise PublicQueryError('empty', '该赛季没有对应的乐队联赛。')
            raise PublicQueryError('empty', '本期没有开放所选榜单。' if data.songs else '本期没有歌榜。')
        if r.mode == 'trend':
            return trend_report(self, answer, data, period, boards)
        if r.mode == 'duel':
            sections = []
            for board, band in boards:
                if not self.active():
                    break
                try:
                    part = self.contest(answer, data, period, board, band)
                except PublicQueryError as exc:
                    if len(boards) == 1 or exc.status != 'no_history':
                        raise
                    continue
                sections.extend(part.sections)
            if not sections:
                raise PublicQueryError('no_history', '没有找到两位玩家在该时段的共同观测。')
            return replace(answer, period=period, sections=tuple(sections), filter_label=r.window.label(60))
        if r.mode in ('speed', 'hourly', 'race'):
            return speed_report(self, answer, data, period, boards)
        if r.mode in ('activity', 'rest'):
            label = r.window.label(1440 if r.mode == 'activity' else None)
            # The last rest label is the threshold heading shared by both renderers.
            filters = (answer.filter_label, '' if r.mode == 'rest' and label == '整季' else label,
                       f'最近 {r.recent} 次' if r.recent else '',
                       f'AP 持平超过 {r.rest_minutes} 分钟' if r.mode == 'rest' else '')
            answer = replace(answer, filter_label='　'.join(filter(None, filters)))
        self.preload(data, boards, anchor=True)
        latest = [(board, target, self.latest(data, target, anchor=True, profile=r.profile))
                  for board, target in boards]
        if r.mode == 'history':
            players, origins = {}, {}
            for board, _, frame in latest:
                key = _identity(frame, r)
                if key:
                    players.setdefault(key, frame.rows[key])
                    origins.setdefault(key, []).append(f'#{period.identity}  {board.title}  T{r.position}')
            if not players:
                if not r.arena:
                    self.check_history_failure()
                raise PublicQueryError('not_found', '未能在指定名次确认玩家 ID。')
            return self.history(answer, players, origins)
        sections = []
        daily_deadline = min(self.deadline, time.monotonic() + 3) if r.arena and r.mode == 'main' else None
        for board, target, frame in latest:
            key = _identity(frame, r)
            series = self.series(data, target, key, frame)
            anonymous = False
            if (r.arena and not key and r.position and r.position <= 100 and frame is None
                    and self.repository.public_queries.clock()*1000 > period.end):
                series, selected = arena_race_frames(self.repository, r.region, data, target,
                                                      period.end-period.start, self.deadline, positions=(r.position,))
                key = selected.get(r.position)
                anonymous = True
            if not key and series:
                key = _identity(series[-1], r)
            window = period
            if target and not r.arena:
                window = replace(period, start=target.effective_start_ms or period.start,
                                 end=target.effective_end_ms or period.end)
            if r.mode in ('activity', 'rest') and (r.window.dated or r.mode == 'rest' and r.window.minutes):
                at = series[-1].stamp if series else int(self.repository.public_queries.clock()*1000)
                start, end = bounds(r, period, at, default=None if r.mode == 'rest' else 1440)
                series = tuple(f for f in series if start <= f.stamp <= end)
                # A time filter narrows observations of the chosen player. It must
                # not switch to the person occupying that rank on another day.
                if not key and r.position and r.position <= 100:
                    public, selected = arena_race_frames(self.repository, r.region, data, target,
                                                          period.end-period.start, self.deadline,
                                                          positions=(r.position,), bounds=(start, end))
                    if public and r.position in selected:
                        series, key, anonymous = public, selected[r.position], True
            sections.append(summarize(board, series, key, window, mode=r.mode, region=r.region, arena=r.arena,
                                      hours=None if r.window.dated else r.hours, rest_minutes=r.rest_minutes,
                                      score_limit=getattr(self.source, 'score_display_limit', DEFAULT_SONG_SCORE_LIMIT)))
            if r.recent and r.mode in ('activity', 'rest'):
                measured = sections[-1].measurement
                sections[-1] = replace(sections[-1], measurement=replace(measured, rows=measured.rows[:r.recent]))
            if daily_deadline and key and not anonymous and self.active() and time.monotonic() < daily_deadline:
                archive = getattr(self.repository.public_queries, 'arena_player_timeline', None)
                if archive:
                    try:
                        days = archive(r.region, period.identity, target, key, deadline=daily_deadline)
                    except PublicQueryError as exc:
                        if exc.status == 'rate_limited':
                            daily_deadline = None
                        days = ()
                    sections[-1] = with_arena_days(sections[-1], series, period, r.region, days,
                                                   stale_page=frame if frame and frame.unreliable else None)
            if anonymous:
                sections[-1] = replace(sections[-1], profile='—')
            if r.mode == 'records' and r.filters.label:
                records = r.filters.apply(sections[-1].records, window.start, r.region)
                sections[-1] = replace(sections[-1], records=records, deck_changed=any(c.changes for c in records))
        if r.mode == 'records' and r.filters.label and any(s.entry for s in sections):
            sections = [s for s in sections if s.records]
            if not sections:
                raise PublicQueryError('not_found', '指定条件下没有变更记录。')
        if not any(s.entry for s in sections):
            if r.profile:
                raise PublicQueryError('not_found', f'本期没有查到该玩家的上榜记录，可用 {r.command} {r.region} {r.profile} 历史。')
            raise PublicQueryError('data_unavailable', '暂无该名次可核对的玩家记录。')
        return replace(answer, period=period, sections=tuple(sections))


def execute_watch(arguments, repository, *, arena=False, default='jp', action='查岗'):
    try:
        request = parse_watch(arguments, arena=arena, default=default, action=action)
    except ValueError as exc:
        return WatchAnswer(default, arena, 'main', status='invalid_arguments', message=str(exc))
    try:
        reader = _Reader(repository, request)
        archive = getattr(reader.observations, 'archive', None)
        with (reader.source.foreground() if not arena else nullcontext()), (
                archive.query_scope() if not arena and archive else nullcontext()):
            return reader.execute()
    except PublicQueryError as exc:
        return WatchAnswer(request.region, arena, request.mode, status=exc.status, message=str(exc))
    except SourceError as exc:
        message = '该服当前没有可查的活动。' if exc.code == 'not_found' else '榜单暂不可用，请稍后重试。'
        return WatchAnswer(request.region, arena, request.mode, status='data_unavailable', message=message)
