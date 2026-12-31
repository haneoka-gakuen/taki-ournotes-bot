# L3
# Input: Synthetic challenge and Arena snapshots. No live network or player data.
# Output: Entry-point, measurement and rendering regressions for ranking subcommands.
# Pos: Tests / Personal standings and observed changes.
# Effects: In-memory fixtures only.
from contextlib import nullcontext
from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from ournotes_bot.application.replies import prepare_reply
from ournotes_bot.commands import command_help, resolve_command
from ournotes_bot.domain.arena_history import ArenaPage, ArenaRow, ArenaSlot
from ournotes_bot.domain.player_watch import Entry, Frame
from ournotes_bot.domain.public_queries import PublicSnapshot
from ournotes_bot.domain.regions import REGIONS
from ournotes_bot.domain.watch_activity import MINUTE, speed_table
from ournotes_bot.domain.watch_records import Board, Period, summarize
from ournotes_bot.query.watch_request import parse_watch
from ournotes_bot.rendering.player_watch import build_watch, paginate
from ournotes_bot.sources.arena_store import ArenaHistory, record_arena_sample
from ournotes_bot.sources.haneoka.arena_profiles import arena_entry
from ournotes_bot.sources.moenotes_events import EventSnapshot, EventSong

NOW = 1798081200000
PLAYER = '11000000010'
PERIOD = Period(7, '冬夜的回声', NOW - 2880 * MINUTE, NOW + 180 * MINUTE)


def frame(minute, score, position=10, *, profile=PLAYER, **options):
    rows = {} if score is None else {profile: Entry(position, position, score, '星灯')}
    return Frame(NOW + minute * MINUTE, rows, False, **options)


def report(frames, *, mode='activity', period=PERIOD, hours=24):
    return summarize(Board('MyGO!!!!!', band=1), frames, PLAYER, period, mode=mode, region='jp',
                     arena=True, hours=hours)


def repository(frames, region='jp', *, songs=None, total=True):
    """Serve one request-local catalog and an instrumented player history per board."""
    songs = songs if songs is not None else (EventSong('1', '101', '冬空列车'),)
    event = EventSnapshot(region, '7', PERIOD.title, 'nowOn', PERIOD.start, PERIOD.end, songs,
                          source='haneoka', total_ranking_enabled=total)
    observations = SimpleNamespace(events=lambda *a: (event,), latest=Mock(return_value=frames[-1]),
                                   read=Mock(return_value=frames))
    source = SimpleNamespace(foreground=nullcontext, deadline=lambda: 10, monotonic=lambda: 0,
                             event=lambda *a: event, player_observations=observations)
    return SimpleNamespace(event_cutoffs=source)


def arena_repository(frames, region='jp'):
    season = dict(seasonId=2, startAt=PERIOD.start, endAt=PERIOD.end, title='激奏舞台',
                  leagues=[dict(bandId=1, name='MyGO!!!!!')])
    catalog = PublicSnapshot(json.dumps({'entries': {'2': season}}).encode(), NOW/1000, 'jp', game_region=region)
    stamp = frames[-1].stamp
    rows = [dict(position=item.position, rank=item.rank, point=item.score, pointState='value',
                 profileId=key, name=item.name, totalPower=252100)
            for key, item in sorted(frames[-1].rows.items(), key=lambda pair: pair[1].position)]
    data = dict(region=region, seasonId='2', bandId='1', start=1, end=100, provider='official',
                rows=rows, observedAtMs=stamp)
    page = PublicSnapshot(json.dumps(data).encode(), stamp/1000, 'arena-board', provider='official',
                          observed_ms=stamp, server_ms=stamp, game_region=region, time_kind='source_observed',
                          freshness='fresh')
    public = SimpleNamespace(arena=lambda *a, **kw: catalog, clock=lambda: stamp/1000,
                             arena_entry=arena_entry, board=Mock(return_value=page))
    pages = [ArenaPage(2, 1, f.stamp, None, tuple(
        ArenaSlot(ArenaRow(e.position, e.rank, None, e.score, f.stamp, 'value'), uid)
        for uid, e in f.rows.items())) for f in frames]
    store = SimpleNamespace(enabled=True, exchange=Mock(return_value=pages), player_frames=Mock(return_value=frames))
    return SimpleNamespace(public_queries=public, arena_history=store)


class RankingInsightsTests(TestCase):
    def test_player_timeline_identity_cache_and_off_board_id(self):
        from ournotes_bot.sources.haneoka.public_queries import PublicQueries, PublicQueryError
        import time
        rows = [[PERIOD.start, 8000, 110], [NOW-1440*MINUTE, 7560, 200], [NOW, 4100, 0]]
        fetch = Mock(return_value=(200, json.dumps(dict(player=rows)).encode(), {}))
        source = PublicQueries(fetch=fetch)
        repo = arena_repository((frame(0, 100, 1, profile='11000000011'),))
        repo.public_queries.arena_player_timeline = source.arena_player_timeline
        for _ in range(2):
            row, = resolve_command('/查激奏榜线 查岗 MyGO '+PLAYER, repo).watch.sections
            self.assertEqual((row.visible, row.entry.rank, row.entry.position), (rows[1][0], 7560, None))
            self.assertEqual(row.gains[-1][1], 90)
        fetch.assert_called_once()
        self.assertTrue(fetch.call_args.args[0].endswith('/jp/arena/seasons/2/leagues/1/timeline?profileId='+PLAYER))
        for bad in (dict(profileId=PLAYER, player=rows), dict(player=rows[::-1]), dict(player=[[NOW, True, 42]])):
            fetch.return_value = 200, json.dumps(bad).encode(), {}
            with self.assertRaises(PublicQueryError):
                source.arena_player_timeline('jp', 2, 1, '11000000012', deadline=time.monotonic()+2)

    def test_daily_player_outside_first_thirty_pages(self):
        repo = arena_repository((frame(0, 150, 3001),))
        repo.arena_history.player_frames.return_value = (Frame(NOW, {}, True),)
        source = repo.public_queries
        page = source.board.return_value
        data = dict(json.loads(page.body), start=3001, end=3100)
        source.board.return_value = replace(page, body=json.dumps(data).encode())
        source.arena_player_timeline = Mock(return_value=(
            (PERIOD.start - 1, 1, 4), (PERIOD.start, 5688, 120),
            (NOW - 1440*MINUTE, 4100, 160), (NOW - MINUTE, 3002, 190),
            (NOW, 3001, 150), (NOW + MINUTE, 20, 500)))
        answer = resolve_command('/查激奏榜线 查岗 MyGO T3001 赛季=2', repo).watch
        row, = answer.sections
        self.assertEqual(source.arena_player_timeline.call_args.args, ('jp', 2, 1, PLAYER))
        self.assertEqual((row.best, row.prior), (3001, 4100))
        self.assertEqual([v for _, v in row.gains], [40, -10])
        self.assertIn('累计净增 +30 AP', answer.text)
        self.assertFalse(row.records or row.measurement.metrics)
        self.assertEqual(len(row.points), 3)
        source.board.return_value = replace(source.board.return_value, freshness='stale')
        stale, = resolve_command('/查激奏榜线 查岗 MyGO T3001', repo).watch.sections
        self.assertEqual(stale.gains, row.gains)
        self.assertFalse(stale.measurement.metrics or stale.records)
        source.arena_player_timeline.return_value = ((PERIOD.start, 5688, 120), (NOW, 3001, 151))
        mismatch, = resolve_command('/查激奏榜线 查岗 MyGO T3001', repo).watch.sections
        self.assertFalse(mismatch.daily_history)

    def test_archive_never_counts_as_fine_interval(self):
        repo = arena_repository((frame(-5, 191, 1), frame(0, 200, 1)))
        api = repo.public_queries
        api.arena_player_timeline = Mock(return_value=((PERIOD.start, 999, 99), (NOW-6*MINUTE, 9, 90)))
        command = '/查激奏榜线 查岗 MyGO T1'
        row, = resolve_command(command, repo).watch.sections
        self.assertEqual([c.delta for c in row.records], [9])
        self.assertIsNone(row.gains[-1][1])
        self.assertEqual(len(row.measurement.blocks), 2)
        resolve_command(command+' 记录', repo)
        api.arena_player_timeline.assert_called_once()
        api.arena_player_timeline.return_value = ((PERIOD.start, 999, 99), (NOW, 1, 222))
        fallback, = resolve_command(command, repo).watch.sections
        self.assertEqual(len(fallback.measurement.blocks), 1)
        self.assertEqual(row.records, fallback.records)

    def test_stale_first_page_does_not_hide_verified_daily_profile_outside_top_100(self):
        repo = arena_repository((frame(0, 150, 1, profile='11000000011'),))
        source = repo.public_queries
        source.board.return_value = replace(source.board.return_value, freshness='stale')
        source.arena_player_timeline = Mock(return_value=((PERIOD.start, 5600, 120), (NOW, 3500, 150)))
        row, = resolve_command('/查激奏榜线 查岗 MyGO '+PLAYER+' 赛季=2', repo).watch.sections
        self.assertEqual((row.entry.rank, row.entry.score, row.profile), (3500, 150, PLAYER))
        self.assertFalse(row.records or row.measurement.metrics)

    def test_filtered_records_count_after_condition_with_local_day(self):
        frames = tuple(frame(k, v, 1) for k, v in
                       ((-20, 300), (-15, 240), (-10, 260), (-5, 220), (0, 270)))
        repo = arena_repository(frames)
        prefix = '/查激奏榜线 查岗 MyGO T1 赛季=2 '
        for text in ('记录 第3天 最近1次 掉分', '<0 -c 1 -d 3', '2026年12月24日 掉分 最近1次'):
            answer = resolve_command(prefix+text, repo).watch
            self.assertEqual([c.delta for c in answer.sections[0].records], [-40])
        self.assertEqual(resolve_command(prefix+'<0 -d 2', repo).status, 'not_found')
        month = parse_watch('MyGO T10 2026-12', arena=True)
        self.assertEqual(month.mode, 'main')
        self.assertIsNotNone(month.anchor_dates)
        for text in ('涨幅>=30', '30-50', '>=30', '≥30'):
            row, = resolve_command(prefix+text, repo).watch.sections
            self.assertEqual([c.delta for c in row.records], [50])
        for text in ('-d 0', '-c 0', '20-10', '掉分 >0', '掉分 历史'):
            self.assertEqual(resolve_command(prefix+text, repo).status, 'invalid_arguments')
        repo = repository((frame(-10, 330), frame(-5, 351), frame(0, 405)))
        answer = resolve_command('/查榜线 查岗 总榜 id7 T10 记录 涨幅>=30', repo).watch
        self.assertEqual([c.delta for c in answer.sections[0].records], [54])

    def test_records_exclude_stale_and_disputed_changes_before_taking_latest(self):
        frames = (frame(-10, 300, 1), frame(-5, 340, 1), frame(0, 410, 1))
        for issue in ('stale', 'conflict'):
            repo = arena_repository(frames)
            if issue == 'stale':
                page = repo.public_queries.board.return_value
                repo.public_queries.board.return_value = replace(page, freshness='stale')
            else:
                repo.arena_history.player_frames.return_value = frames[:-1] + (frame(0, 411, 1),)
            result = resolve_command('/查激奏榜线 查岗 MyGO T1 涨幅>=30 最近1次', repo).watch
            self.assertEqual([r.delta for r in result.sections[0].records], [40])
            self.assertNotIn('+70', result.text)
        broken = (frames[0], replace(frames[1], unreliable=True), frames[2])
        self.assertFalse(any(c.delta for c in report(broken, mode='records').records))

    def test_main_and_whole_season_have_different_time_denominators(self):
        frames = tuple(frame(i, 2000 + i//5, 1) for i in range(-2880, 1, 5))
        repo = arena_repository(frames)
        whole = resolve_command('/查激奏榜线 稼动 MyGO T1 整季 赛季=2', repo).watch
        self.assertIn('48:00:00  1  24:00:00', whole.text)
        self.assertIn('涨分  576', whole.text)
        daily = resolve_command('/查激奏榜线 稼动 MyGO T1', repo).watch
        self.assertIn('24:00:00  0  —', daily.text)
        self.assertEqual(resolve_command('/查激奏榜线 稼动 MyGO T1 整季 1小时', repo).status,
                         'invalid_arguments')
        blocks = report((frame(-30, 300), frame(-25, 330), frame(-5, 310), frame(0, 300)),
                        mode='main').measurement.blocks
        self.assertEqual(blocks[0].rows[-1], ('本季', '1', '1', '—', '+10'))

    def test_duel_aliases_follow_people_across_a_swap_and_stop_at_a_break(self):
        one, two = '11000000001', '11000000002'

        def pair(k, first, second):
            a, b = (1, 2) if first >= second else (2, 1)
            return Frame(NOW+k*MINUTE, {one: Entry(a, a, first, '同名'), two: Entry(b, b, second, '同名')}, False)

        frames = (pair(-10, 80, 120), pair(-5, 110, 110), pair(0, 140, 100))
        for args in ('T1vsT2', 't1VSt2', '双人竞速 T1 T2', '对比 T1 T2 60分', f'对比 {one} {two}'):
            result = resolve_command('/查激奏榜线 MyGO 赛季=2 '+args, arena_repository(frames)).watch
            self.assertEqual(result.status, 'success')
            a, b = result.sections
            self.assertEqual((a.profile, b.profile), (one, two))
            self.assertIn('反超 1 次', result.text)
            self.assertEqual(b.measurement.blocks[0].rows[0][-2:], ('+60', '+360'))
        separate = (pair(-25, 80, 120), pair(0, 140, 100))
        result = resolve_command('/查激奏榜线 MyGO T1vsT2', arena_repository(separate)).watch
        self.assertIn('反超 0 次', result.text)
        self.assertTrue(result.sections[1].measurement.blocks[1].curves[0][-1][2])
        self.assertEqual(resolve_command('/查激奏榜线 MyGO T1vsT1', arena_repository(frames)).status,
                         'invalid_arguments')

    def test_speed_reports_verified_entries_and_exits_only(self):
        ids = [str(11000000000+i) for i in range(1, 12)]
        frames = tuple(Frame(NOW+k*MINUTE, {key: Entry(p, p, 1000-p+k, f'选手{key[-2:]}')
                       for p, key in enumerate(order, 1)}, False)
                       for k, order in ((-5, ids), (0, ids[:9]+[ids[10], ids[9]])))
        selected = {entry.position: key for key, entry in frames[-1].rows.items() if entry.position <= 10}
        table = speed_table(frames, PERIOD, 1, 'jp', selected=selected)
        self.assertEqual(table.blocks[0].rows[-1], ('T10', '选手11', '990', '+6'))
        self.assertEqual({r[1] for r in table.blocks[1].rows}, {'进入', '退出'})
        bad = (replace(frames[0], unreliable=True), frames[1])
        self.assertEqual(len(speed_table(bad, PERIOD, 1, 'jp', selected=selected).blocks), 1)

    def test_relative_race_at_fixed_positions_and_historical_fallback(self):
        from ournotes_bot.query.arena_history import read_arena
        from ournotes_bot.domain.public_queries import PublicQueryError

        def pair(k, a, b):
            return Frame(NOW+k*MINUTE, {'11000000001': Entry(1, 1, a, '甲'),
                                         '11000000002': Entry(2, 2, b, '乙')}, False)
        repo = arena_repository((pair(-60, 120, 80), pair(-5, 130, 90), pair(0, 132, 95)))
        src = repo.public_queries
        season = json.loads(src.arena('jp').body)['entries']['2']
        args = dict(region='jp', band=1, season=season, store=repo.arena_history, max_gap_ms=3600000)
        result = read_arena(src, view='race', **args)
        self.assertEqual(result.blocks[0].rows[1], ('T2', 'T1', '+3', '1', '0:00:00'))
        self.assertEqual(read_arena(src, view='race', target=2, **args).blocks[0].rows[0][2], '-3')
        src.board.side_effect = PublicQueryError('not_found', '无榜页')
        src.clock = lambda: (PERIOD.end + 1000)/1000
        old = read_arena(src, view='race', now_ms=PERIOD.end+1000, **args)
        self.assertEqual(old.end_ms, NOW)
        self.assertEqual(old.blocks[0].rows[1][2], '+3')
        by_id = resolve_command('/查激奏榜线 MyGO 对比 11000000001 11000000002 赛季=2', repo).watch
        self.assertEqual(by_id.status, 'success')
        for query in ('分速表 MyGO', '查岗 MyGO T1', 'MyGO T1vsT2'):
            answer = resolve_command('/查激奏榜线 '+query+' 赛季=2', repo).watch
            self.assertEqual(answer.status, 'success')
            self.assertNotIn('11000000001', answer.text)

    def test_relative_race_uses_the_same_observed_interval_as_the_group(self):
        from ournotes_bot.rendering.arena_rank_html import build_arena_rank

        first = replace(frame(-51, 169, 1), stamp=NOW-51*MINUTE+1576)
        players = {PLAYER: Entry(1, 1, 180, '甲'), '11000000011': Entry(2, 2, 170, '乙')}
        repo = arena_repository((frame(-65, 150, 1), first, Frame(NOW-8*MINUTE, players, False),
                                 Frame(NOW, players, False)))
        for action in ('竞速', 'MyGO 时速表'):
            block = resolve_command('/查激奏榜线 '+action, repo).watch.sections[0].measurement.blocks[0]
            self.assertEqual([r[3] for r in block.rows], ['+11', '—'])
        self.assertEqual(resolve_command('/查激奏榜线 时速表', repo).watch.status, 'no_history')
        detail = resolve_command('/查激奏榜线 MyGO 前十竞速', repo).info
        view, = detail.views
        race = view.arena.standings
        self.assertEqual((race.start_ms, race.end_ms), (first.stamp, NOW))
        self.assertEqual([(r.start_ap, r.net, r.net_rank) for r in race.rows],
                         [(169, 11, 1), (None, None, None)])
        self.assertEqual(build_arena_rank(view, None, None).model['times'][0],
                         ('竞速时段', '12/24 11:09:01–12:00:00'))
        self.assertIn('11:09:01 至 2026-12-24 12:00:00', detail.text)

    def test_relative_race_rejects_too_short_or_disputed_starts_and_respects_fixed_times(self):
        from ournotes_bot.query.arena_history import read_arena

        def race(*frames, **kwargs):
            repo = arena_repository((*frames, frame(0, 180, 1)))
            src = repo.public_queries
            season = json.loads(src.arena('jp').body)['entries']['2']
            return read_arena(src, view='race', region='jp', band=1, season=season,
                              store=repo.arena_history, **kwargs)

        short = race(frame(-1, 172, 1), duration_ms=360*MINUTE)
        self.assertEqual(short.rows[0].net, 8)
        self.assertEqual(short.status, 'partial')
        self.assertEqual(race(frame(-1, 172, 1)).rows[0].net, 8)
        late = replace(frame(-1, 172, 1), stamp=NOW-MINUTE+1)
        for result in (race(), race(late), race(frame(-51, 165, 1), frame(-51, 168, 1), frame(-4, 170, 1)),
                       race(frame(-51, 165, 1), start_ms=NOW-60*MINUTE, end_ms=NOW, minute_window=True)):
            self.assertIsNone(result.start_ms)
            self.assertIsNone(result.rows[0].net)

    def test_unrelated_first_score_does_not_hide_intermediate_race_scores(self):
        from ournotes_bot.rendering.arena_rank_html import build_arena_rank

        def first(score):
            return Frame(NOW-51*MINUTE, {PLAYER: Entry(1, 1, score, '甲'),
                                        '11000000011': Entry(11, 11, 100, '乙')}, False)

        repo = arena_repository((first(165), first(168), frame(-4, 170, 1), frame(0, 180, 1)))
        detail = resolve_command('/查激奏榜线 MyGO 前十竞速', repo).info
        view, = detail.views
        self.assertIsNone(view.arena.standings.start_ms)
        panel = build_arena_rank(view, None, None).model
        self.assertIn('170', [c['text'] for c in panel['rows'][0]['cells']])
        self.assertNotIn('净增排名', [c[0] for c in panel['columns']])

    def test_daily_net_and_elapsed_comparisons_do_not_extrapolate(self):
        from ournotes_bot.domain.ranking_insights import compare_periods, daily_scores
        from ournotes_bot.domain.ranking_changes import HOUR, DAY

        series = {NOW-DAY: 100, NOW-HOUR*12: 110, NOW: 125}
        today, daily = daily_scores(series, NOW-DAY, NOW, 'jp')
        self.assertEqual(today.rows[0][-1], '+15')
        self.assertEqual(today.rows[2][1], '+25')
        self.assertEqual(daily.rows[-1][-1], '+15')
        periods = [(2, NOW-DAY, NOW, series), (1, NOW-3*DAY, NOW-2*DAY-HOUR, {NOW-2*DAY-HOUR: 98})]
        self.assertEqual(compare_periods(periods, arena=True)[-1].rows[-1], ('第1天', '125', '—'))
        repo = repository((frame(-10, 300), frame(0, 330)))
        result = resolve_command('/查榜线 总榜 单档 T10 历史 id3-7', repo).watch
        self.assertEqual(result.status, 'success')
        self.assertIn('总榜  T10', result.text)
        self.assertEqual(repo.event_cutoffs.player_observations.read.call_args.args[1], None)


class RankingOptionsTests(TestCase):
    def test_no_target_is_a_short_text_example_without_a_source_read(self):
        for key in ('查岗', '稼动', '查睡眠', '查睡觉'):
            with self.subTest(key):
                reply = prepare_reply('/查激奏榜线 ' + key, object(), None, log_content=False)
                self.assertFalse(reply.image or reply.pages)
                for part in ('必填', '名次或玩家 ID', '可选', '赛季', '示例', '/查激奏榜线'):
                    self.assertIn(part, reply.text)

    def test_secondary_options_across_bands_and_region_aliases(self):
        from ournotes_bot.query.ranking_options import secondary
        for word, code in (('国际服', 'tw'), ('intl', 'tw'), ('en', 'en'), ('英服', 'en'), ('韩服', 'kr')):
            text = word + ' S2 鸡狗,鸡 查岗 T3501'
            action, args = secondary(text, True)
            r = parse_watch(args, action=action, arena=True)
            self.assertEqual((r.region, r.anchor, r.bands, r.position), (code, 2, (2, 1), 3501))
        self.assertEqual(parse_watch('狗,鸡,梦 第十名', arena=True).position, 10)
        for extra in ('狗 全团', '狗 未知团', '狗 赛季=2 上季'):
            with self.assertRaises(ValueError):
                parse_watch('T10 ' + extra, arena=True)
        self.assertIsNone(secondary('活动="查岗 竞速" 总榜', False))
        repo = repository((frame(-10, 55), frame(0, 155)))
        actual = resolve_command('/查榜线 日服 总榜 查岗 T10', repo).watch
        self.assertEqual(actual.status, 'success')
        self.assertEqual(actual.text, resolve_command('/查榜线 查岗 日服 总榜 T10', repo).watch.text)

    def test_race_aliases_use_the_same_single_band_panel_and_five_band_overview(self):
        from ournotes_bot.query.ranking_options import secondary
        from ournotes_bot.query.public_queries import parse_arena
        for key in ('前十竞速', '竞速', 'Top10竞速', '前10竞速', '前十競速'):
            self.assertEqual(secondary(key, True), ('前十竞速', ''))
            text = f'狗 {key} 60分 对比 T3'
            self.assertIsNone(secondary(text, True))
            r = parse_arena(text, command='查激奏榜线')
            self.assertEqual((r.view, r.band, r.target, r.duration_ms), ('race', 1, 3, 3600000))
            self.assertEqual(secondary(key+' 狗 -a', True), ('前十竞速', '狗 -a'))

    def test_calendar_filters_and_nearby_radius_do_not_become_extra_ranks(self):
        from ournotes_bot.query.ranking_options import secondary
        for arena, prefix in ((True, 'MyGO '), (False, '总榜 ')):
            for arg in ('2026-12 1-20', '2026-12 T10', '12.24 1-20', '12.24 T10', 'T10 附近 5', '附近 5 T10', 'T10 ± 5'):
                with self.subTest(arg=arg, arena=arena):
                    self.assertIsNone(secondary(prefix + arg, arena))

    def test_daily_record_aliases_and_month_anchor_have_distinct_meanings(self):
        for day in ('-d 12/24', '-d 12-24', '12月24日', '12.24', '2026-12-24', '今天', '昨天'):
            request = parse_watch('MyGO T10 ' + day, arena=True, now=NOW/1000)
            self.assertEqual(request.mode, 'records')
            self.assertIsNone(request.anchor_dates)
            self.assertEqual(request.filters.dates.ranges[0][0].day, 23 if day == '昨天' else 24)
        month = parse_watch('MyGO T10 11月 记录', arena=True, now=NOW/1000)
        self.assertTrue(month.anchor_dates)
        self.assertIsNone(month.filters.dates)
        change = parse_watch('MyGO T10 12-24', arena=True, now=NOW/1000)
        self.assertEqual((change.filters.low, change.filters.high), (12, 24))

    def test_activity_locks_the_chosen_player_before_filtering_by_time(self):
        repo = arena_repository((frame(-1445, 150, 12), frame(-1440, 180, 12), frame(0, 200, 1)))
        result = resolve_command('/查激奏榜线 稼动 MyGO T1 第2天', repo).watch
        row, = result.sections
        self.assertEqual((row.profile, row.entry.rank, row.entry.score), (PLAYER, 12, 180))
        repo = arena_repository(tuple(frame(i, 30, 1) for i in range(-60, 1, 5)))
        result = resolve_command('/查激奏榜线 查睡眠 MyGO T1 25分 -l 60 最近2次', repo).watch
        self.assertEqual(result.sections[0].profile, PLAYER)
        model = build_watch(result, catalogs=({}, {}), assets={}, load=None, thumbnails={}).model
        self.assertEqual(model['sections'][0]['metrics'][0], ('AP 持平超过 25 分钟', '1 段'))
        self.assertIn('最近 2 次', model['filter'])

    def test_last_change_does_not_cross_a_missing_frame_or_compare_with_self(self):
        from ournotes_bot.domain.ranking_tables import player_tables
        frames = (frame(-15, 12), frame(-10, 24), frame(-5, None), frame(0, 24))
        blocks = player_tables(frames, {10: PLAYER}, 'jp', include_all=False, intervals=False,
                               reference=PLAYER, race=True)
        self.assertEqual(blocks[1].rows[0][1:], ('—', '—', '1', '—'))

    def test_player_target_abbreviations_do_not_create_a_pair_from_two_cutoffs(self):
        from ournotes_bot.query.ranking_options import secondary
        for text in ('狗 T1vsT2', 'MyGO 对比 T1 T2', '双人竞速 MyGO T1 T2', 'MyGO t1 VS t2'):
            action, args = secondary(text, True)
            pair = parse_watch(args, arena=True, action=action)
            self.assertEqual((pair.mode, pair.position, pair.opponent, pair.duration), ('duel', 1, (2, None), 60))
        action, args = secondary('MyGO 对比 玩家ID=11000000001 T3 S2', True)
        pair = parse_watch(args, arena=True, action=action)
        self.assertEqual((pair.profile, pair.opponent, pair.anchor), ('11000000001', (3, None), 2))
        self.assertEqual(secondary('狗鸡 T1T2 3小时', True)[0], '档线走势')

    def test_position_ranges_and_near_limits_for_both_commands(self):
        from ournotes_bot.query.ranking_positions import select_positions
        for text in ('T50 附近5', 'T50 ±5', '附近5 第50名'):
            found, rest = select_positions(text, 100)
            self.assertEqual((found.target, found.positions, rest), (50, tuple(range(45, 56)), ''))
        self.assertEqual(select_positions('T2', 100)[0].positions, tuple(range(1, 13)))
        self.assertEqual(select_positions('T99 附近5', 100)[0].positions, tuple(range(94, 101)))
        self.assertEqual(select_positions('多档', 100)[0].positions, (1, 2, 3, 10, 50, 100))
        for text in ('单档100', 'T100走势', '档线走势 T100'):
            self.assertEqual(select_positions(text, 100)[0].positions, (100,))
        for text in ('T1T3T10', '1,3,10', '多档 T1 T3 T10'):
            self.assertEqual(select_positions(text, 100)[0].positions, (1, 3, 10))
        for text in ('榜单', 'Top20', 'T1-T20', '前20'):
            self.assertEqual(select_positions(text, 100)[0].positions, tuple(range(1, 21)))
        for bad in ('T2 附近51', '1-101', '10-1', '多档 1-2', '单档 T1 T2', '1 2 3 4 5 6 7'):
            with self.subTest(bad), self.assertRaises(ValueError):
                select_positions(bad, 99999)

    def test_local_window_dates_flags_cross_midnight_and_conflicts(self):
        from datetime import datetime
        from ournotes_bot.domain.ranking_window import extract_window
        zone = REGIONS['jp'].tz
        today = datetime.fromtimestamp(NOW/1000, zone).date()
        for text in ('12月24日', '12/24', '12.24', '2026-12-24', '2026/12/24', '-d 12/24', '今天', '第3天', '-d 3'):
            rest, window, _ = extract_window(text+' 10:00-11:00', today)
            self.assertEqual((rest, window.bounds(PERIOD.start, PERIOD.end, NOW, 'jp')),
                             ('', (NOW-120*MINUTE, NOW-60*MINUTE)), text)
        for text in ('昨天 22:00-02:00', '22:00~02:00'):
            _, window, _ = extract_window(text, today)
            self.assertEqual(window.bounds(PERIOD.start, PERIOD.end, NOW, 'jp'), (NOW-840*MINUTE, NOW-600*MINUTE))
        for text in ('30分钟 截至 11:00', '30m 11:00', '-l 30 -t 11:00'):
            _, window, _ = extract_window(text, today)
            self.assertEqual(window.bounds(PERIOD.start, PERIOD.end, NOW, 'jp'), (NOW-90*MINUTE, NOW-60*MINUTE))
        for text in ('2月31日', '24:10', '-d 0', '1h 2h', '第2天 昨天', '整季 -l 60', '30分 10:00-11:00'):
            with self.subTest(text), self.assertRaises(ValueError):
                extract_window(text, today)
        r = parse_watch('T10 25分钟 -l 60 最近2次', arena=True, action='查睡眠')
        self.assertEqual((r.window.minutes, r.rest_minutes, r.recent), (60, 25, 2))

    def test_fixed_cutoff_follows_the_position_and_named_league_follows_the_player(self):
        def at(minute, change):
            entries = {}
            for p in range(1, 12):
                number = 21-p if change and p >= 10 else p
                entries[str(11000000000+number)] = Entry(p, p, 2000-10*p+(60 if change else 0), f'人{number}')
            return Frame(NOW+minute*MINUTE, entries, True)
        repo = arena_repository((at(-60, False), at(-5, False), at(0, True)))
        fixed = resolve_command('/查激奏榜线 时速表 赛季=2', repo).watch
        self.assertEqual(fixed.status, 'success')
        table = fixed.sections[0].measurement.blocks[0]
        self.assertEqual(table.columns[1:], ('T1', 'T2', 'T3', 'T10', 'T50', 'T100'))
        self.assertEqual(table.rows[0][4:], ('+60', '—', '—'))
        players = resolve_command('/查激奏榜线 MyGO 时速表 60分', repo).watch
        data = players.sections[0].measurement.blocks[0]
        self.assertEqual(data.rows[-1][-3:], ('1,960', '+70', '+70'))
        detail = resolve_command('/查激奏榜线 MyGO 分速表 -l 60 -a', repo).watch
        self.assertIn('进入', detail.text)
        self.assertIn('退出', detail.text)
        self.assertNotIn('110000000', detail.text)
        fixed = resolve_command('/查激奏榜线 分速表', repo).watch
        self.assertEqual(fixed.sections[0].measurement.blocks[0].rows[0][4], '+60')
        self.assertNotIn('人11', fixed.text)

    def test_hourly_summary_attaches_only_exact_current_player_rows(self):
        ids = tuple(str(11000000000 + i) for i in range(1, 12))
        def at(minute, order):
            return Frame(NOW+minute*MINUTE, {
                uid: Entry(p, p, 2000-10*p+60*(minute == 0), '选手'+uid[-2:])
                for p, uid in enumerate(order, 1)}, True)
        # Previous T10 falls to T11. The include-all summary still has the
        # exact public identity and power for that row, after the top ten.
        frames = (at(-60, ids), at(-5, ids), at(0, (*ids[:9], ids[10], ids[9])))
        answer = resolve_command('/查激奏榜线 MyGO 时速表 60分 -a', arena_repository(frames)).watch
        block = answer.sections[0].measurement.blocks[0]
        self.assertEqual(len(block.players), len(block.rows))
        self.assertEqual([p[0].profile for p in block.players], [*ids[:9], ids[10], ids[9]])
        self.assertEqual(block.players[-1][0].entry.detail['totalPower'], 252100)
        self.assertEqual(block.rows[-1][0], 'T11')
        from ournotes_bot.query.arena_metrics import with_players
        actual = block.players[-1][0]
        selected = {i: k for i, k in enumerate((*ids[:9], ids[10]), 1)}
        mismatch = replace(actual, entry=replace(actual.entry, rank=10))
        rebuilt = with_players((block,), frames, selected, {(11, NOW): mismatch}, include_all=True)[0]
        self.assertEqual(rebuilt.players, ((),)*11)
        stale = replace(actual, stamp=NOW-1)
        rebuilt = with_players((block,), frames, selected, {(11, NOW): stale}, include_all=True)[0]
        self.assertEqual(rebuilt.players, ((),)*11)
        unrelated = replace(actual, profile='11000000999')
        rebuilt = with_players((block,), frames, selected, {(11, NOW): unrelated}, include_all=True)[0]
        self.assertEqual(rebuilt.players, ((),)*11)

    def test_nearby_players_have_a_separate_identity_and_adjacent_gap(self):
        from ournotes_bot.query.arena_history import read_arena
        ids = ('11000000001', '11000000002')
        before = Frame(NOW-60*MINUTE, {ids[0]: Entry(2, 2, 95, '同名'), ids[1]: Entry(1, 1, 120, '同名')}, True)
        after = Frame(NOW, {ids[0]: Entry(1, 1, 151, '同名'), ids[1]: Entry(2, 2, 126, '同名')}, True)
        repo = arena_repository((before, after))
        src = repo.public_queries
        season = json.loads(src.arena('jp').body)['entries']['2']

        def query():
            return read_arena(src, region='jp', band=1, season=season, view='near', positions=(1, 2),
                              target=2, store=repo.arena_history, now_ms=NOW)
        a, b = query().rows
        self.assertEqual((a.previous_rank, a.player_delta, a.gap, a.ahead), (2, 56, 25, None))
        self.assertEqual((b.previous_rank, b.player_delta, b.gap, b.ahead), (1, 6, None, 25))
        self.assertEqual(src.board.call_count, 1)
        self.assertEqual(repo.arena_history.player_frames.call_count, 1)
        from ournotes_bot.rendering.cutoff_html import build_arena_roster
        view = resolve_command('/查激奏榜线 MyGO T2 附近1', repo).info.views[0]
        rows = build_arena_roster(view, None, None).model['boards'][0]['rows']
        self.assertEqual((rows[0]['previous'], rows[0]['comparisons']), (2, ['近1小时 +56 AP']))
        self.assertEqual((rows[1]['previous'], rows[1]['comparisons']), (1, ['距前一位 25', '近1小时 +6 AP']))
        repo.arena_history.player_frames.return_value = (replace(before, unreliable=True), after)
        self.assertTrue(all(r.player_delta is None for r in query().rows))
        repo.arena_history.player_frames.return_value = (before, replace(after, rows={ids[0]: after.rows[ids[1]]}))
        self.assertTrue(all(r.previous_rank is None for r in query().rows))

    def test_dated_tables_keep_other_leagues_when_one_stops_before_the_requested_day(self):
        from ournotes_bot.query.entity_lexicon import BANDS
        repo = arena_repository((frame(0, 52),))
        season = dict(seasonId=2, startAt=PERIOD.start, endAt=PERIOD.end, title='激奏舞台',
                      leagues=[dict(bandId=i, name=name) for i, name in BANDS.items()])
        catalog = PublicSnapshot(json.dumps({'entries': {'2': season}}).encode(), NOW/1000, 'jp', game_region='jp')
        repo.public_queries.arena = lambda *a, **kw: catalog

        def scores(repository, region, data, band, positions, *args, **kwargs):
            end = NOW - (1440 * MINUTE if band == 1 else 0)
            return {p: {end-MINUTE: 42, end: 52} for p in positions}

        with patch('ournotes_bot.query.arena_metrics.cutoff_series', side_effect=scores):
            for action in ('时速表', '分速表'):
                prefix = '/查激奏榜线 ' + action
                for date in ('第3天', '12月24日'):
                    with self.subTest(action=action, date=date):
                        result = resolve_command(f'{prefix} {date} 11:59-12:00', repo).watch
                        self.assertEqual(result.status, 'success')
                        self.assertNotIn(BANDS[1], result.text)
                        for band in list(BANDS)[1:]:
                            self.assertIn(BANDS[band], result.text)
                self.assertEqual(resolve_command(prefix+' 第4天', repo).watch.status, 'invalid_arguments')

    def test_fixed_hourly_preserves_the_requested_stop_when_observations_end_early(self):
        for delay, status in ((5*MINUTE, 'success'), (5*MINUTE+1, 'no_history')):
            endpoint = replace(frame(-65, 155, 1), stamp=NOW-60*MINUTE-delay)
            repo = arena_repository((frame(-120, 100, 1), endpoint, frame(0, 240, 1)))
            hourly = resolve_command('/查激奏榜线 时速表 10:00-11:00', repo).watch
            self.assertEqual(hourly.status, status)
            if status == 'success':
                self.assertEqual(hourly.sections[0].measurement.blocks[0].rows[0][1], '+60')

    def test_speed_absent_endpoint_is_not_a_zero_or_a_shorter_hour(self):
        from ournotes_bot.domain.ranking_tables import cutoff_rates
        a = NOW - 60*MINUTE
        rates = cutoff_rates({1: {a: 42, NOW: 42}, 2: {a: None, NOW: 100},
                              3: {a+20*MINUTE: 80, NOW: 100}, 10: {a: 100, NOW: 90}}, a, NOW)
        self.assertEqual(rates, ('0', '—', '—', '-10'))

    def test_period_scope_and_history_anchor(self):
        from ournotes_bot.query.ranking_reports import _select_periods
        for query, ids in (('狗 T10 历史 S3', [3, 2, 1]), ('狗 T10 历史 S1-2,4', [4, 2, 1]),
                           ('历史 最近2季', [5, 4]), ('历史 全部', [5, 4, 3, 2, 1])):
            req = parse_watch(query, arena=True, action='历届对比')
            items = [(replace(PERIOD, identity=i, start=i), None, ()) for i in (1, 4, 2, 5, 3)]
            self.assertEqual([p.identity for p, *_ in _select_periods(req, items)], ids)
        r = parse_watch('MyGO 60min -a 上季', arena=True, action='分速表')
        self.assertEqual((r.anchor_selection.offset, r.duration, r.include_all), (1, 60, True))

    def test_previous_event_counts_live_edition_before_the_first_archive_snapshot(self):
        from ournotes_bot.query.event_cutoff_query import _matching_events, parse_cutoff
        repo = repository((frame(-5, 200), frame(0, 230)))
        source = repo.event_cutoffs
        source.clock = lambda: NOW / 1000
        older = tuple(replace(source.event(), event_id=str(i), start_ms=PERIOD.start-(7-i)*7*86400000,
                              end_ms=PERIOD.end-(7-i)*7*86400000) for i in (5, 6))
        source.player_observations.events = lambda *a: older
        chosen, = _matching_events(parse_cutoff('查榜线 总榜 上期'), repo, older, {}, source.deadline())
        self.assertEqual(chosen.event_id, '6')

    def test_population_never_sums_leagues_or_compares_an_unrelated_tier(self):
        from ournotes_bot.domain.ranking_history import population_blocks
        modern = (3, NOW, 20, ((200, 5), (100, 10), (0, 5)))
        older = (2, NOW-60000, 18, ((200, 4), (120, 10), (0, 4)))
        total, _, current, previous = population_blocks([modern, older], 'jp')
        self.assertEqual(total.rows[0][-1], '+2')
        self.assertEqual([row[-1] for row in current.rows], ['+1', '—', '—'])
        self.assertNotIn('比上季', previous.columns)
        self.assertNotIn('比上季', population_blocks([modern], 'jp')[0].columns)
        self.assertNotIn('比上季', population_blocks([modern, (1, *older[1:])], 'jp')[0].columns)

    def test_selected_editions_break_at_missing_observations(self):
        from ournotes_bot.domain.ranking_history import period_blocks, population_blocks
        population = population_blocks([(3, NOW, 10, ()), (1, NOW, 9, ())], 'jp', order=(3, 2, 1))[1]
        items = [(replace(PERIOD, identity=s), {1: {NOW: score}}) for s, score in ((3, 10), (1, 9))]
        final = period_blocks(items, (1,), 'jp', arena=True, final=True, day=None, order=(3, 2, 1))[1]
        for block in (population, final):
            self.assertEqual(block.ticks, ('第1季', '第2季', '第3季'))
            self.assertEqual(block.curves[0], ((0, 9, True), (2, 10, True)))

    def test_total_trends_keep_high_scores_but_exclude_disputed_and_source_zero_rows(self):
        repo = repository((frame(-60, 6_834_296), frame(-5, 95_300_747),
                           frame(-4, 96_000_000, unreliable=True),
                           Frame(NOW, {PLAYER: Entry(10, 10, 0, '星灯', source_zero=True)}, False)))
        repo.event_cutoffs.clock = lambda: NOW / 1000
        for query in ('单档 T10', '多档', '单档 T10 历史 id7'):
            with self.subTest(query=query):
                answer = resolve_command('/查榜线 总榜 ' + query, repo).watch
                self.assertEqual(answer.status, 'success')
                self.assertIn('95,300,747', answer.text)
                self.assertNotIn('96,000,000', answer.text)

    def test_total_trend_can_start_above_song_score_limit(self):
        repo = repository((frame(-10, 34_847_343, 1), frame(0, 135_012_224, 1)))
        repo.event_cutoffs.clock = lambda: NOW / 1000
        answer = resolve_command('/查榜线 总榜 单档 T1', repo).watch
        self.assertEqual(answer.status, 'success')
        self.assertIn('135,012,224', answer.text)
        self.assertIn('+100,164,881', answer.text)

    def test_event_trend_uses_total_score_units_and_only_the_current_event_can_read_live(self):
        repo = repository((frame(0, 456),))
        source = repo.event_cutoffs
        source.clock = lambda: NOW/1000
        observations = source.player_observations
        observations.read = Mock(return_value=())
        observations.current = Mock(return_value=frame(0, 456))
        result = resolve_command('/查榜线 总榜 T10走势', repo).watch
        self.assertIn('456', result.text)
        self.assertNotIn('AP', result.text)
        observations.current.assert_called_once()
        old = resolve_command('/查榜线 总榜 T10走势 id7', repo).watch
        self.assertEqual(old.status, 'no_history')
        observations.current.assert_called_once()

    def test_event_total_history_fallback_uses_only_this_edition_and_rank(self):
        from ournotes_bot.sources.cutoff_history import HistoryPoint, HistoryView
        repo = repository((frame(0, 500),))
        source = repo.event_cutoffs
        source.clock = lambda: NOW/1000
        source.player_observations.read = Mock(return_value=())
        source.total_rankings = SimpleNamespace(history=SimpleNamespace(read=Mock(return_value=HistoryView((
            HistoryPoint(PERIOD.start-1, (999,), NOW), HistoryPoint(NOW-60000, (123,), NOW),
            HistoryPoint(NOW, (456,), NOW), HistoryPoint(PERIOD.end+1, (999,), NOW))))))
        answer = resolve_command('/查榜线 总榜 单档 T10 历史 id7', repo).watch
        self.assertEqual(answer.status, 'success')
        self.assertIn('456', answer.text)
        self.assertNotIn('999', answer.text)
        self.assertEqual(source.total_rankings.history.read.call_args.args[1], (10,))


class WatchActivityTests(TestCase):
    def test_irregular_window_uses_real_elapsed_and_closed_period(self):
        frames = tuple(frame(i, 5000 + (i+62)*10) for i in (-62, -59, -45, -30, -15, -5, 0))
        period = replace(PERIOD, end=NOW)
        row = report(frames, mode='main', period=period)
        self.assertEqual(dict(row.measurement.metrics)['近 1 小时'], '+600')
        self.assertEqual(dict(row.measurement.metrics)['近 3 小时'], '暂无')
        for bad in ((frame(-66, 4800), *frames[1:]), frames[1:], frames + (frame(5, 5800),),
                    frames[:2] + frames[3:], frames + (frame(0, 5621),)):
            row = report(bad, mode='main', period=period)
            self.assertEqual(dict(row.measurement.metrics)['近 1 小时'], '暂无')

    def test_zero_and_missing_are_distinct_for_all_windows(self):
        frames = tuple(frame(i, 1000) for i in range(-1440, 1, 15))
        row = report(frames, mode='main')
        self.assertEqual([v for _, v in row.measurement.metrics[-4:]], ['0']*4)
        self.assertEqual(report(frames).measurement.metrics[0][1], '0')
        self.assertEqual(report(frames[:1]).measurement.metrics[0][1], '暂无')
        row = report(frames, mode='main', period=replace(PERIOD, start=NOW-50*MINUTE))
        self.assertEqual([v for _, v in row.measurement.metrics[-4:]], ['暂无']*4)

    def test_watch_observed_change_counts_respect_windows_and_missing_pairs(self):
        frames = tuple(frame(i, value, 1) for i, value in (
            (-1430, 1000), (-1425, 1040), (-180, 1100), (-175, 1120),
            (-65, 1130), (-60, 1135), (-55, 1150), (-50, 1150),
            (-45, 1145), (-40, None), (-35, 1140), (-30, 1150),
            (-5, 1190), (0, 1200)))
        query = '/查激奏榜线 查岗 MyGO T1'
        answer = resolve_command(query, arena_repository(frames)).watch
        block = answer.sections[0].measurement.blocks[0]
        self.assertEqual(block.title, '观测变化')
        self.assertEqual(block.columns, ('时段', '涨分次数', '掉分次数', '平均间隔', '平均变化 AP'))
        # Exclude the pair crossing the -60 minute boundary and never treat
        # the missing frame or the 25-minute observation gap as a change.
        self.assertEqual(block.rows, (
            ('近 1 小时', '3', '1', '0:10:00', '+7.5'),
            ('近 3 小时', '5', '1', '0:07:30', '+9.2'),
            ('近 12 小时', '5', '1', '0:07:30', '+9.2'),
            ('近 24 小时', '6', '1', '0:07:30', '+14'),
            ('本季', '6', '1', '0:07:30', '+14')))
        quiet = report((frame(-5, 1000), frame(0, 1000)), mode='main').measurement.blocks[0]
        self.assertEqual(quiet.rows[0][1:], ('0', '0', '—', '—'))
        missing = report((frame(-5, None), frame(0, 1000)), mode='main').measurement.blocks[0]
        self.assertEqual(missing.rows[0][1:], ('—', '—', '—', '—'))
        self.assertNotIn('·', answer.text)

    def test_reentry_preserves_record_but_never_invents_an_adjacent_change(self):
        frames = (frame(0, 1000), frame(5, 1100), frame(10, 1100), Frame(NOW+15*MINUTE, {}, True),
                  frame(20, 1300))
        data = report(frames).measurement
        self.assertEqual(data.dots, ((NOW+5*MINUTE, 100),))
        self.assertEqual(data.rows[0][1:], ('0:05:00', '1', '+100', '+1,200'))
        self.assertEqual([r.delta for r in report(frames, mode='records').records], [200, 100, None])
        table = speed_table(frames, PERIOD, 1, 'jp', selected={10: PLAYER})
        self.assertEqual([r[-1] for r in table.rows], ['暂无', '暂无', '0', '+100'])

    def test_invalid_adjacent_samples_and_cross_period_data(self):
        zero = replace(frame(5, 0), rows={PLAYER: Entry(10, 10, 0, '星灯', source_zero=True)})
        for bad in (zero, frame(5, 0), frame(5, None), frame(5, 99, legacy_archive=True),
                    frame(5, 600, profile='11000000011'), frame(5, 105, unreliable=True)):
            samples = (frame(0, 100), bad, frame(10, 120))
            self.assertFalse(report(samples).measurement.dots)
        for frames in ((frame(0, 100), frame(16, 120)), (frame(0, 100, truncated=True), frame(5, 120)),
                       (frame(0, 100), frame(5, 105), frame(5, 110), frame(10, 120))):
            self.assertEqual(report(frames).measurement.metrics[0][1], '暂无')
        frames = (frame(-5, 100), frame(0, 110), frame(5, 111), frame(10, 150))
        period = replace(PERIOD, start=NOW, end=NOW+5*MINUTE)
        self.assertEqual(report(frames, period=period).measurement.dots, ((NOW+5*MINUTE, 1),))

        short = (frame(-1, 120), frame(0, 123))
        self.assertEqual(dict(report(short, mode='main').measurement.metrics)['最近两次'], '+180')
        subminute = (replace(short[0], stamp=NOW-59_999), short[1])
        self.assertEqual(dict(report(subminute, mode='main').measurement.metrics)['最近两次'], '暂无')
        fractional = (frame(-10, 100), frame(-5, 112), frame(0, 125))
        self.assertEqual(dict(report(fractional).measurement.metrics)['中位数'], '+12.5')

    def test_sessions_use_observed_edges_and_never_extend_into_quiet_tail(self):
        frames = tuple(frame(i, score) for i, score in
                       [(0, 100), (5, 130), (15, 130), (25, 130), (30, 140), (40, 140),
                        (50, 140), (55, 140), (60, 150), (65, 150)])
        rows = report(frames).measurement.rows
        self.assertEqual([r[1:4] for r in rows], [('0:05:00', '1', '+10'), ('0:30:00', '2', '+40')])
        self.assertEqual(report(frames, hours=1).measurement.metrics[0][1], '2')

    def test_signed_ap_and_rank_switches(self):
        frames = (frame(-10, 1300, 1), frame(-5, 1250, 1), frame(0, 1280, 1))
        repo = arena_repository(frames)
        command = '/查激奏榜线 稼动 MyGO T1 1小时'
        result = resolve_command(command, repo).watch
        data = result.sections[0].measurement
        self.assertEqual(dict(data.metrics)['累计加分'], '+30')
        self.assertEqual(dict(data.metrics)['AP 净变化'], '-20')
        self.assertEqual(data.rows[0][1:], ('0:10:00', '2', '-20', '-120'))
        self.assertEqual([v for _, v in data.dots], [-50, 30])
        repo.arena_history.player_frames.assert_called_once_with('jp', 1, repo.arena_history.player_frames.call_args.args[2], {PLAYER})
        self.assertEqual(repo.arena_history.player_frames.call_args.args[2]['seasonId'], 2)
        self.assertIn('最近两次 +360', resolve_command('/查激奏榜线 查岗 MyGO T1', repo).watch.text)
        self.assertIn('最近两次 -600', resolve_command('/查激奏榜线 查岗 MyGO T1', arena_repository(frames[:2])).watch.text)
        repo = arena_repository(frames)
        table = resolve_command('/查激奏榜线 分速表 MyGO 60分', repo).watch.sections[0].measurement
        repo.public_queries.board.assert_called_once()
        repo.arena_history.player_frames.assert_not_called()
        repo.arena_history.exchange.assert_called_once()
        self.assertEqual(repo.arena_history.exchange.call_args.kwargs,
                         dict(race=True, start_ms=NOW - 60 * MINUTE, end_ms=NOW))
        self.assertEqual([r[1] for r in table.rows], ['+30', '-50'])

    def test_ten_profiles_one_series_no_position_substitution(self):
        frames = [Frame(NOW+i*MINUTE, {str(11000000000+p): Entry(
            11-p if i == 0 else p, 1, 600+i*p, '同名') for p in range(1, 11) if i or p != 3}, False)
                  for i in (0, 5, 15)]
        repo = arena_repository(frames)
        answer = resolve_command('/查激奏榜线 分速表 MyGO 60分', repo).watch
        repo.public_queries.board.assert_called_once()
        self.assertNotIn(PLAYER, answer.text)
        self.assertEqual(answer.sections[0].measurement.rows[1][1:5], ('+5', '+10', '暂无', '+20'))
        self.assertEqual(answer.sections[0].measurement.rows[0][-1], '+100')

    def test_four_regions_and_order(self):
        frames = tuple(frame(i, 1000 + i, 1) for i in range(-60, 1, 5))
        for region in REGIONS:
            repo = arena_repository(frames, region)
            for query, expected in (('查岗', '近 1 小时 +60'), ('稼动', 'AP 净变化 +60'), ('分速表', 'T10')):
                target = '' if query == '分速表' else 'T1'
                result = resolve_command(f'/查激奏榜线 {query} {region} MyGO 赛季=2 {target}', repo).watch
                self.assertIn(expected, result.text)
                self.assertEqual(result.region, region)
                self.assertNotIn('PT', result.text)
            self.assertEqual(repo.arena_history.exchange.call_args.args[:2], (region, 1))
        repo = arena_repository(frames)
        for args in ('MyGO 分速表', 'jp 稼动 MyGO T1', '分速表 60分', '稼动 T1 4小时'):
            with self.subTest(args=args):
                self.assertEqual(resolve_command('/查激奏榜线 ' + args, repo).status, 'success')
        for args in ('查岗 稼动 T10', '稼动 T10 查岗', '分速表 MyGO T10', '稼动 T10 记录',
                     '稼动 MyGO T10 1小时 3小时', '稼动 MyGO T10 前十竞速'):
            with self.subTest(args=args):
                self.assertEqual(resolve_command('/查激奏榜线 ' + args, repo).status, 'invalid_arguments')
        self.assertEqual(parse_watch('赛季=2 MyGO T10 12小时', arena=True, action='稼动').hours, 12)
        self.assertIsNone(resolve_command('/稼动 T10', repo))
        self.assertEqual(resolve_command('/查激奏榜线 稼动 MyGO 赛季=3 T1', repo).status, 'not_found')
        for command in ('查岗 MyGO T1 记录', '查岗 MyGO T1 历史'):
            result = resolve_command('/查激奏榜线 ' + command, repo).watch
            self.assertEqual(result.status, 'success')
            self.assertNotIn('AP/h', result.text)
        self.assertIn('分速表 MyGO 60分', command_help('/帮助 查激奏榜线').text())

    def test_challenge_scores_and_records_are_unchanged(self):
        frames = tuple(frame(i, 1000+i) for i in range(-60, 1, 5))
        repo = repository(frames)
        for option, size in [('', 5), (' 记录', 13)]:
            result = resolve_command('/查榜线 查岗 T10' + option, repo).watch
            self.assertEqual([r.board.music_id for r in result.sections], ['', '101'])
            self.assertNotIn('AP/h', result.text)
            self.assertNotIn('近 1 小时', result.text)
            for row in result.sections:
                self.assertEqual(len(row.records), size)
                self.assertFalse(row.measurement.metrics)
        self.assertNotIn('稼动', command_help('/帮助 查榜线').text())
        for args in ('稼动 T10', '分速表 60分'):
            self.assertIsNone(resolve_command('/查榜线 ' + args, repo).watch)

    def test_historical_race_needs_matching_identity_even_at_the_same_rank_and_ap(self):
        def pair(minute, ap, leader):
            return Frame(NOW + minute*MINUTE, {leader: Entry(1, 1, ap, '同名'),
                         '11000000003': Entry(2, 2, ap-50, '同名')}, False)

        season = dict(seasonId=2, startAt=PERIOD.start, endAt=PERIOD.end)
        now = NOW + MINUTE
        for leader, expected in ((PLAYER, 'success'), ('11000000022', 'no_history')):
            repo = arena_repository((pair(-5, 1250, leader), pair(0, 1280, leader)))
            samples = repo.arena_history.exchange.return_value
            direct = arena_repository((pair(0, 1280, PLAYER),)).arena_history.exchange.return_value
            with self.subTest(leader=leader), TemporaryDirectory() as root, patch(
                    'ournotes_bot.sources.arena_store.arena_free_bytes', return_value=2**35):
                path = Path(root) / 'arena.db'
                repo.arena_history = store = ArenaHistory(path, scope=('bot', 'app', 'x', 'y', 'z'),
                    access='public', enabled=True, min_free_mb=0, clock=lambda: now / 1000)
                for page in samples:
                    record_arena_sample(path, 'bot', 'app', 'jp', 1, page, now)
                store.exchange('jp', 1, [season], (), direct, race=False, start_ms=None, end_ms=None)
                for args in (f'对比 {PLAYER} T2', f'前十竞速 对比 {PLAYER}'):
                    result = resolve_command(f'/查激奏榜线 MyGO {args} 第3天', repo).watch
                    self.assertEqual(result.status, expected)
                self.assertEqual(resolve_command('/查激奏榜线 MyGO T1vsT2 第3天', repo).watch.status, 'success')

    def test_real_store_private_and_sampled_history_are_scoped(self):
        frames = tuple(frame(i, score, 1) for i, score in [(-10, 1300), (-5, 1250), (0, 1280)])
        repo = arena_repository(frames)
        pages = repo.arena_history.exchange.return_value
        season = dict(seasonId=2, startAt=PERIOD.start, endAt=PERIOD.end)
        with TemporaryDirectory() as root, patch('ournotes_bot.sources.arena_store.arena_free_bytes', return_value=2**35):
            path = Path(root) / 'arena.db'
            now = NOW + MINUTE
            repo.arena_history = store = ArenaHistory(path, scope=('bot', 'app', 'x', 'y', 'z'),
                access='public', enabled=True, min_free_mb=0, clock=lambda: now / 1000)
            for page in pages[:2]:
                record_arena_sample(path, 'bot', 'app', 'jp', 1, page, now)
            table = resolve_command('/查激奏榜线 分速表 MyGO', repo).watch.sections[0].measurement
            self.assertEqual([r[1] for r in table.rows], ['+30', '-50'])
            # End-page scope token is private; the visible identity must still
            # come from the raw, validated current row rather than the token.
            self.assertEqual(table.blocks[0].players[0][0].profile, PLAYER)
            self.assertEqual(table.blocks[0].players[0][0].entry.name, '星灯')
            self.assertEqual(len(store.player_frames('jp', 1, season, {PLAYER})), 1)
            for region, band, sid in [('tw', 1, 2), ('jp', 2, 2), ('jp', 1, 3)]:
                self.assertFalse(store.player_frames(region, band, dict(season, seasonId=sid), {PLAYER}))
            store.exchange('jp', 1, [season], (), pages[:2], race=False, start_ms=None, end_ms=None)
            result = resolve_command('/查激奏榜线 稼动 MyGO T1', repo).watch
            self.assertEqual(result.sections[0].measurement.rows[0][3], '-20')
            recent = resolve_command('/查激奏榜线 查岗 MyGO T1', repo).watch.sections[0].records
            self.assertEqual([r.delta for r in recent], [30, -50])
            # Conflicting at -5 min. Neither private history nor race may bridge the disputed point.
            bad = replace(pages[1], slots=pages[0].slots)
            store.exchange('jp', 1, [season], (), [bad], race=False, start_ms=None, end_ms=None)
            self.assertFalse(resolve_command('/查激奏榜线 稼动 MyGO T1', repo).watch.sections[0].measurement.dots)
            self.assertFalse(resolve_command('/查激奏榜线 查岗 MyGO T1', repo).watch.sections[0].records)
            self.assertFalse(resolve_command('/查激奏榜线 查睡觉 MyGO T1', repo).watch.sections[0].measurement.paths)
            table = resolve_command('/查激奏榜线 分速表 MyGO', repo).watch.sections[0].measurement
            self.assertEqual([r[1] for r in table.rows], ['暂无', '暂无'])
            self.assertNotIn(PLAYER.encode(), path.read_bytes())

    def test_live_race_conflict_with_equal_score_and_rank_rejects_wrong_identity(self):
        frames = (frame(-5, 1000, 1), frame(0, 1010, 1))
        repo = arena_repository(frames)
        prior, _ = repo.arena_history.exchange.return_value
        disputed = arena_repository((frame(0, 1010, 1, profile='11000000999'),)).arena_history.exchange.return_value[0]
        with TemporaryDirectory() as root, patch('ournotes_bot.sources.arena_store.arena_free_bytes', return_value=2**35):
            path = Path(root) / 'arena.db'
            now = NOW + MINUTE
            repo.arena_history = ArenaHistory(path, scope=('bot', 'app', 'x', 'y', 'z'),
                access='public', enabled=True, min_free_mb=0, clock=lambda: now/1000)
            for page in (prior, disputed):
                record_arena_sample(path, 'bot', 'app', 'jp', 1, page, now)
            answer = resolve_command('/查激奏榜线 MyGO 时速表', repo).watch
            self.assertEqual(answer.status, 'no_history')

    def test_observed_empty_page_breaks_all_three_measurements(self):
        frames = (frame(-10, 1100, 1), frame(-5, None), frame(0, 1500, 1))
        repo = arena_repository(frames)
        with TemporaryDirectory() as root:
            repo.arena_history = ArenaHistory(Path(root) / 'arena.db', scope=('bot', 'app', 'x', 'y', 'z'),
                access='public', enabled=True, min_free_mb=0, clock=lambda: (NOW + MINUTE) / 1000)
            for item in frames:
                repo.public_queries.board.return_value = arena_repository((item,)).public_queries.board.return_value
                result = resolve_command('/查激奏榜线 查岗 MyGO T1', repo).watch
            self.assertIn('最近两次 暂无', result.text)
            self.assertIn('AP 净变化 暂无', resolve_command('/查激奏榜线 稼动 MyGO T1', repo).watch.text)
            table = resolve_command('/查激奏榜线 分速表 MyGO', repo).watch.sections[0].measurement
            self.assertEqual([r[1] for r in table.rows], ['暂无', '暂无'])

    def test_end_identity_survives_missing_ap_but_not_missing_id(self):
        frames = tuple(Frame(NOW + i * MINUTE, {str(11000000000+p): Entry(p, p, 4000-p*100+i*4, '同名')
                                               for p in range(1, 11)}, False) for i in (-15, -10, -5, 0))
        for state, value in [('source_zero', 0), ('null', None), ('missing', None), ('no-id', 3000)]:
            with self.subTest(state=state), TemporaryDirectory() as root:
                repo = arena_repository(frames)
                repo.arena_history = ArenaHistory(Path(root) / 'arena.db', scope=('bot', 'app', 'x', 'y', 'z'),
                    access='public', enabled=True, min_free_mb=0, clock=lambda: (NOW + MINUTE) / 1000)
                for item in frames:
                    page = arena_repository((item,)).public_queries.board.return_value
                    data = json.loads(page.body)
                    if item is frames[-1]:
                        if state == 'no-id':
                            data['rows'][-1].pop('profileId')
                        else:
                            data['rows'][-1].update(pointState=state, point=value)
                    repo.public_queries.board.return_value = replace(page, body=json.dumps(data).encode())
                    answer = resolve_command('/查激奏榜线 分速表 MyGO 1小时', repo).watch
                rows = answer.sections[0].measurement.rows
                self.assertEqual([r[9] for r in rows], ['+20'] * 3)
                self.assertEqual([r[10] for r in rows], ['暂无'] * 3 if state == 'no-id' else ['暂无', '+20', '+20'])

    def test_joined_actions_filters_and_ap_template_fallback(self):
        from ournotes_bot.application.replies import _capture_ranking
        from ournotes_bot.rendering.html_sheet import HtmlRenderError
        repo = arena_repository((frame(-5, 100, 1), frame(0, 120, 1)))
        for action in ('分速表', '稼动 T1', '稼動T1', '查岗T1'):
            query = action + ' MyGO 2026年12月' + ('' if '查岗' in action else ' 3小时')
            result = resolve_command('/查激奏榜线' + query, repo).watch
            self.assertEqual(result.text, resolve_command('/查激奏榜线 ' + query, repo).watch.text)
            self.assertIn('2026', result.filter_label)
            if '查岗' not in action:
                self.assertIn('近 3 小时', result.filter_label)
            sheet = build_watch(result, catalogs=({}, {}), assets={}, load=lambda *_: None, thumbnails={})
            self.assertEqual(sheet.template, 'cutoff-ap-detail' if '查岗' in action else 'cutoff-ap')
            with patch('ournotes_bot.application.replies._capture', side_effect=HtmlRenderError), \
                    patch('ournotes_bot.rendering.watch_pillow.render', return_value=b'local') as draw:
                self.assertEqual(_capture_ranking(sheet), b'local')
                draw.assert_called_once_with(sheet)
        for text in ('查激奏榜线稼动是什么意思', '查激奏榜线分速表在哪里', '查榜线分速表 MyGO'):
            self.assertIsNone(resolve_command(text, repo))

    def test_failed_and_contested_data(self):
        frames = (frame(-5, 200, 1), frame(0, 190, 1))
        repo = arena_repository(frames)
        repo.arena_history.player_frames.return_value = (frames[0], frame(0, 191, 1))
        self.assertIn('最近两次 暂无', resolve_command('/查激奏榜线 查岗 MyGO T1', repo).watch.text)
        self.assertFalse(resolve_command('/查激奏榜线 稼动 MyGO T1', repo).watch.sections[0].measurement.dots)
        repo.arena_history.player_frames.return_value = frames
        page = repo.public_queries.board.return_value
        repo.public_queries.board.return_value = replace(page, freshness='stale')
        self.assertIn('最近两次 暂无', resolve_command('/查激奏榜线 查岗 MyGO T1', repo).watch.text)
        self.assertEqual(resolve_command('/查激奏榜线 分速表 MyGO', repo).status, 'no_history')
        repo.public_queries.board.return_value = page
        repo.arena_history.enabled = False
        self.assertEqual(resolve_command('/查激奏榜线 分速表 MyGO', repo).watch.status, 'no_history')
        self.assertIn('最近两次 暂无', resolve_command('/查激奏榜线 查岗 MyGO T1', repo).watch.text)

    def test_pagination_and_text_fallback(self):
        frames = tuple(frame(i, 1000+i, 1) for i in range(-480, 1, 5))
        repo = arena_repository(frames)
        answer = resolve_command('/查激奏榜线 分速表 MyGO 3小时', repo).watch
        self.assertEqual([len(p.sections[0].measurement.rows) for p in paginate(answer)], [24, 12])
        limited = resolve_command('/查激奏榜线 分速表 MyGO 12小时', repo).watch
        self.assertIn('最近 72 段', limited.text)
        self.assertEqual(len(list(paginate(limited))), 3)
        for command in ('/查激奏榜线 稼动 MyGO T1', '/查激奏榜线 分速表 MyGO 60分', '/查激奏榜线 查岗 MyGO T1'):
            result = resolve_command(command, repo).watch
            sheet = build_watch(result, catalogs=({}, {}), assets={}, load=lambda *_: None, thumbnails={})
            for key, value in sheet.model['sections'][0]['metrics']:
                self.assertIn(f'{key} {value}', result.text)
            with patch.dict(os.environ, OURNOTES_HTML_SOCKET=''):
                reply = prepare_reply(command, repo, None)
                with Image.open(BytesIO(reply.image)) as image:
                    self.assertEqual(image.width, 1680)
                with patch('ournotes_bot.rendering.watch_pillow.render', side_effect=ValueError):
                    fallback = prepare_reply(command, repo, None)
                self.assertEqual((fallback.text, fallback.image), (result.text, None))

    def test_recent_twenty_signed_pairs_and_separate_complete_log(self):
        frames = tuple(frame(i, 1200 + (i//5 % 2)*50, 1) for i in range(-115, 1, 5))
        repo = arena_repository(frames)
        answer = resolve_command('/查激奏榜线 查岗 MyGO T1', repo).watch
        repo.public_queries.board.assert_called_once()
        repo.arena_history.player_frames.assert_called_once()
        self.assertEqual([r.delta for r in answer.sections[0].records], [-50, 50]*10)
        self.assertEqual(answer.sections[0].records[-1].stamp, NOW - 95*MINUTE)
        self.assertEqual(answer.text.count('观测时间'), 1)
        sheet = build_watch(answer, catalogs=({}, {}), assets={}, load=lambda *_: None, thumbnails={})
        self.assertEqual(sheet.model['sections'][0]['recent'], 10)
        log = resolve_command('/查激奏榜线 查岗 MyGO T1 记录', repo).watch.sections[0].records
        self.assertEqual(len(log), len(frames))
        self.assertTrue(log[-1].initial)
        for n in (0, 1, 2, 5, 9, 11, 19, 20):
            self.assertEqual(len(report(frames[-n-1:], mode='main').records), n)
        series = (frame(0, 1000), frame(5, 1100), frame(10, 1100),
                  Frame(NOW+15*MINUTE, {}, True), frame(20, 1300))
        self.assertEqual([r.delta for r in report(series, mode='main').records], [100])
        self.assertEqual(report(series, mode='records').records[0].delta, 200)

    def test_personal_layout_keeps_observation_context_and_hides_unrelated_comparisons(self):
        frames = tuple(frame(i, 3300 if i < -720 else 3400, 1) for i in range(-780, -649, 5))
        repo = arena_repository(frames)

        def model(action):
            answer = resolve_command('/查激奏榜线 '+action+' MyGO T1', repo).watch
            return build_watch(answer, catalogs=({}, {}), assets={}, load=None, thumbnails={}).model

        watch = model('查岗')
        row, = watch['sections']
        self.assertEqual(row['recent'], 1)
        self.assertEqual(row['rankTicks'], ['12/23 23:00', '12/24 01:10'])
        self.assertEqual(row['daily'], ['12/24', 100])
        self.assertTrue(row['priorStamp'])
        self.assertFalse(row['gains'])
        sleep = model('查睡觉')
        self.assertEqual(sleep['labels'], watch['labels'])
        self.assertNotIn('持平', sleep['filter'])
        rest_row, = sleep['sections']
        self.assertEqual(rest_row['metrics'][0], ('AP 持平超过 25 分钟', '2 段'))
        self.assertEqual(rest_row['observedLabel'], '观测 12/23 23:00–12/24 01:10')
        self.assertFalse(rest_row['gains'] or rest_row['priorStamp'] or rest_row['prior'])

    def test_short_observations_and_large_ap_use_readable_unique_axes(self):
        from ournotes_bot.rendering.night_board import measure

        repo = arena_repository((frame(-1, 1_122_000, 1), frame(0, 1_122_001, 1)))

        def section(action):
            answer = resolve_command(f'/查激奏榜线 {action} MyGO T1', repo).watch
            sheet = build_watch(answer, catalogs=({}, {}), assets={}, load=None, thumbnails={})
            return sheet.model['sections'][0]

        self.assertEqual(section('查岗')['rankTicks'], ['11:59', '12:00'])
        plot = section('查睡觉')['plot']
        self.assertEqual(plot['ticks'], ['12/24 11:59', '12/24 12:00'])
        self.assertEqual(plot['high'], '1,122,001 AP')
        for label in (plot['high'], plot['low']):
            self.assertGreaterEqual(plot['left'] - 19 - measure(label, 41), 24)

    def test_rank_plot_breaks_inside_sampled_bins_without_inventing_an_exit(self):
        frames = tuple(frame(i, 1200) for i in range(-60, 1, 5))
        self.assertFalse(report(frames, mode='main').rank_breaks)
        for missing in (frames[:3] + frames[4:], frames[:3] + (frame(-45, None),) + frames[4:]):
            row = report(missing, mode='main')
            self.assertTrue(row.rank_breaks)
            self.assertNotIn(None, [rank for _, rank in row.points])
            self.assertEqual(row.records, ())

    def test_confirmed_plateaus_only_and_no_cross_gap_delta(self):
        frames = tuple(frame(i, 1300) for i in range(-30, 1, 5))
        self.assertEqual(report(frames, mode='rest').measurement.rows[0][-1], '0:30:00')
        short = report(frames[1:], mode='rest').measurement
        self.assertFalse(short.rows)
        self.assertEqual(dict(short.metrics)['累计时长'], '0:00:00')
        self.assertEqual(dict(report(frames[:1], mode='rest').measurement.metrics)['累计时长'], '暂无')
        zero = replace(frames[3], rows={PLAYER: replace(frames[3].rows[PLAYER], source_zero=True)})
        for middle in ((), (zero,), (frame(-15, 0),), (frame(-15, 1300, profile='11000000011'),),
                       (frame(-15, None),), (Frame(NOW-15*MINUTE, {}, True),),
                       (frame(-15, 1300, unreliable=True),), (frame(-15, 1300, legacy_archive=True),),
                       (frame(-15, 1300, truncated=True),), (frame(-15, 1300), frame(-15, 1200))):
            broken = frames[:3] + middle + frames[4:]
            data = report(broken, mode='rest').measurement
            self.assertFalse(data.rows)
            self.assertEqual(len(data.paths), 2)
            changed = frames[:3] + middle + (frame(-10, 1280),)
            self.assertFalse(report(changed, mode='main').records)
        downs = frames + (frame(5, 1250), frame(10, 1280), frame(15, 1280))
        self.assertEqual([r.delta for r in report(downs, mode='main').records], [30, -50])
        self.assertEqual(dict(report(downs, mode='rest').measurement.metrics)['累计时长'], '0:30:00')
        ended = replace(PERIOD, end=NOW-5*MINUTE)
        self.assertFalse(report(downs, mode='rest', period=ended).measurement.rows)
        self.assertFalse(report(downs, mode='main', period=ended).records)
        self.assertEqual(len(report((frame(-6, 1100), frame(0, 1110)), mode='main').records), 1)
        self.assertFalse(report((frame(-7, 1100), frame(0, 1110)), mode='main').records)

    def test_rest_midnight_full_local_days_and_threshold(self):
        frames = tuple(frame(i, 1300, 1) for i in range(-735, -704, 5))
        for region in REGIONS:
            repo = arena_repository(frames, region)
            cmd = f'/查激奏榜线 查睡觉 {region} MyGO 赛季=2 T1'
            answer = resolve_command(cmd, repo).watch
            repo.public_queries.board.assert_called_once()
            repo.arena_history.player_frames.assert_called_once()
            self.assertEqual(answer.mode, 'rest')
            self.assertIn('AP 持平超过 25 分钟', answer.text)
            self.assertIn('完整日均 暂无', answer.text)
            self.assertNotIn('AP/h', answer.text)
            self.assertEqual('12/23–12/24' in answer.text, region in ('jp', 'kr'))
            alias = cmd.replace('查睡觉', '查睡眠').replace('T1', PLAYER)
            self.assertEqual(answer.text, resolve_command(alias, repo).watch.text)
            self.assertFalse(resolve_command(cmd+' 30分', repo).watch.sections[0].measurement.rows)
            self.assertIn('0:30:00', resolve_command(cmd+' 29分钟', repo).watch.text)
        full = tuple(frame(i, 1100, 1) for i in range(-2175, -704, 5))
        data = report(full, mode='rest').measurement
        self.assertEqual(dict(data.metrics)['完整日均'], '24:00:00')
        self.assertEqual(dict(data.metrics)['累计时长'], '24:30:00')
        self.assertEqual(dict(report(full[:55]+full[56:], mode='rest').measurement.metrics)['完整日均'], '暂无')

    def test_rest_syntax_aliases_help_and_fallback(self):
        repo = arena_repository(tuple(frame(i, 1100, 1) for i in range(-30, 1, 5)))
        for args in ('查岗 查睡眠 MyGO T1', '查睡觉 稼动 MyGO T1', '查睡觉 MyGO',
                     '查睡觉 MyGO T1 记录', '查睡觉 MyGO T1 历史', '查睡觉 MyGO T1 0分',
                     '查睡觉 MyGO T1 1441分', '查睡觉 MyGO T1 近1小时', '查睡觉 T1 10分 20分'):
            with self.subTest(args=args):
                self.assertEqual(resolve_command('/查激奏榜线 '+args, repo).status, 'invalid_arguments')
        self.assertFalse(repo.public_queries.board.called)
        self.assertIn('查睡觉 MyGO T10 25分', command_help('/帮助 查激奏榜线').text())
        self.assertNotIn('查睡觉', command_help('/帮助 查榜线').text())
        self.assertIsNone(resolve_command('/查榜线 查睡觉 T1', repository((frame(0, 1100),))).watch)
        for cmd in ('/查激奏榜线查睡覺T1 MyGO', '/查激奏榜线 查睡眠 MyGO T1', '/查激奏榜线 MyGO 查睡觉 T1'):
            answer = resolve_command(cmd, repo).watch
            self.assertIn('0:30:00', answer.text)
            sheet = build_watch(answer, catalogs=({}, {}), assets={}, load=lambda *_: None, thumbnails={})
            self.assertEqual(sheet.template, 'cutoff-ap-detail')
            self.assertEqual(len(sheet.model['sections'][0]['plot']['paths']), 1)
            with patch.dict(os.environ, {'OURNOTES_HTML_SOCKET': ''}):
                result = prepare_reply(cmd, repo, None)
                with Image.open(BytesIO(result.image)) as image:
                    image.verify()
                with patch('ournotes_bot.rendering.watch_pillow.render', side_effect=ValueError):
                    self.assertEqual(prepare_reply(cmd, repo, None).text, answer.text)
