# L3
# Input: fixed ordered server events, synthetic boards and isolated history/network/QQ stubs.
# Output: A01-A28 cutoff view and flexible-parameter regressions, independent of current events.
# Pos: Tests / cutoff-query adjustment; see L2.md and docs/EVENT_CUTOFFS.md.
# Effects: temporary caches and offline image rendering; no real QQ, model or external network.
import io
import itertools
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock

from PIL import Image

from ournotes_bot.query.event_cutoff_query import execute_cutoff, parse_cutoff
from ournotes_bot.sources.moenotes_events import EventCutoffRepository
from ournotes_bot.sources.cutoff_history import CutoffHistory
from ournotes_bot.structured_query import QuerySpec
from ournotes_bot.rendering.event_cutoff_visuals import render_cutoff
from ournotes_bot.platforms.qq.qq import PreparedReply, _expand_replies
from test_event_cutoffs import PublicFixture, encoded


class CutoffQueryV2Tests(unittest.TestCase):
    def halloween_event(self):
        from ournotes_bot.sources.moenotes_events import EventSnapshot, EventSong
        songs = tuple(EventSong(str(10+i), mid, '合成课题曲'+str(i+1), collect_status='collecting')
                      for i, mid in enumerate(('100118','100115','100005','100029')))
        return EventSnapshot('jp','4','万圣节 · 合成验收','nowOn',1793156400000,1794031199000,songs)

    def test_joined_ranking_and_help_are_recognized_without_stealing_chat(self):
        from ournotes_bot.application.replies import recognizes_message
        from ournotes_bot.commands import handle_command, split_commands
        from ournotes_bot.query.public_queries import RANK_COMMAND, parse_arena

        for joined, spaced in (
                ('/查榜线11月单曲T10', '11月 单曲 T10'), ('/查榜线id7T10', 'id7 T10'),
                ('/查榜线总榜11月英服T10', 'en 总榜 11月 T10'), ('/查榜线第7期', 'id7'),
                ('/查榜线日服11月 单档10', 'jp 11月 单档 10')):
            self.assertTrue(recognizes_message(joined), joined)
            request = parse_cutoff(split_commands(joined)[0])
            self.assertFalse(request.error, joined)
            self.assertEqual(request, parse_cutoff(spaced))
        self.assertEqual(parse_cutoff('活动="单曲T10 jp 11月"').event_name, '单曲T10 jp 11月')
        self.assertFalse(recognizes_message('榜线多久更新一次'))
        self.assertFalse(recognizes_message('查激奏榜线要多久'))
        self.assertIn('紧跟', parse_cutoff('日服 查岗 T10').error)
        self.assertEqual(split_commands('/查榜线查岗T10'), ['查榜线 查岗 T10'])
        for command in ('查榜线', '查激奏榜线', '查活动', '查角色', '查卡池', '一图流'):
            line = '/帮助 ' + command
            self.assertTrue(recognizes_message(line))
            self.assertIn('/' + command, handle_command(line, self.repo))
        line = '/查激奏榜线MyGO11月T10'
        self.assertTrue(recognizes_message(line))
        args = split_commands(line)[0].split(None, 1)[1]
        self.assertEqual(parse_arena(args, command=RANK_COMMAND),
                         parse_arena('MyGO 11月 T10', command=RANK_COMMAND))

    def test_song_movement_uses_observed_ranks_and_complete_previous_day(self):
        from ournotes_bot.domain.player_watch import Entry, Frame
        from ournotes_bot.domain.ranking_changes import board_changes, DAY, HOUR

        now = 1793782800000
        old = Frame(now - DAY * 2, {'back': Entry(4, 3, 81, 'A')}, True)
        previous = Frame(now - DAY, {'known': Entry(7, 5, 95, 'A')}, True)
        recent = Frame(now - HOUR // 2, {'known': Entry(4, 4, 96, 'B')}, True)
        current = Frame(now, {'known': Entry(2, 1, 101, 'C'), 'new': Entry(3, 3, 96, 'A'),
                              'back': Entry(8, 8, 83, 'A')}, True)
        def compare(*frames, end=now + HOUR):
            return board_changes(frames, current, 'jp', end=end)

        result = compare(old, previous, recent)
        self.assertEqual((result.prior_stamp, result.step), (previous.stamp, HOUR // 2))
        self.assertEqual((result.rows[2].previous, result.rows[2].best), (5, 1))
        self.assertEqual(result.rows[2].gains, (None,) * 11 + (5,))
        self.assertEqual((result.rows[3].entry, result.rows[8].entry, result.rows[8].best), ('NEW', 'RE', 3))
        self.assertFalse(compare(old, replace(previous, complete=False)).rows[3].entry)
        self.assertIsNone(compare(old).prior_stamp)
        self.assertEqual(compare(previous, end=now + 2 * DAY).step, DAY)
        self.assertEqual(compare(replace(recent, stamp=now - 2 * HOUR), end=now + DAY).step, 2 * HOUR)
        self.assertEqual(compare(previous).step, DAY)
        self.assertEqual(compare(previous, end=now - HOUR).observed, now - HOUR)
        for score, zero in ((0, True), (105, False), (10**10, False)):
            invalid = replace(recent, rows={'known': Entry(4, 4, score, 'C', source_zero=zero)})
            self.assertIsNone(board_changes((invalid,), current, 'jp', score_limit=1000).rows[2].gains[-1])

    def test_latest_archive_preserves_holes_and_only_attaches_identical_profiles(self):
        from ournotes_bot.domain.player_watch import Entry, Frame
        from ournotes_bot.query.event_cutoff_query import _attach_profiles
        from ournotes_bot.sources.player_observations import PlayerObservations

        event = self.halloween_event()
        row = Entry(2, 1, 123, 'A')
        current = Frame(event.start_ms + 4000, {'11': row, '22': Entry(4, 4, 0, 'A', source_zero=True)}, False)
        reader = Mock()
        reader.latest.return_value = current
        saved = PlayerObservations.latest_board(reader, event, event.songs[0], None)
        self.assertEqual(saved.scores, (None, 123, None, 0))
        self.assertEqual(saved.value_states, ('missing', 'value', 'missing', 'source_zero'))
        self.assertEqual(saved.player_id(2), '11')
        self.assertEqual(saved.display_ranks, (None, 1, None, 4))
        card = {'thumbnailUrls': ['example.png']}
        profile = replace(row, detail={'profileCard': card})
        timeline = replace(current, rows={'11': profile})
        updated = _attach_profiles(saved, current, (timeline,))
        self.assertEqual(updated.player_detail(2)['profileCard'], card)
        self.assertIsNone(saved.player_detail(2))
        for other in (replace(timeline, stamp=current.stamp - 1), replace(timeline, rows={'12': profile}),
                      *(replace(timeline, rows={'11': replace(profile, **diff)}) for diff in
                        ({'position': 3}, {'rank': 2}, {'score': 122}))):
            self.assertIs(_attach_profiles(saved, current, (other,)), saved)

    def test_start_date_and_period_filter_precede_board_choice(self):
        from datetime import datetime
        from ournotes_bot.domain.regions import REGIONS
        from ournotes_bot.query.event_cutoff_query import _choose_event, _matching_events

        event = self.halloween_event()
        earlier = replace(event, event_id='3', start_ms=event.start_ms - 10 * 86400000)
        other = replace(event, server='en')
        start = datetime.fromtimestamp(event.start_ms / 1000, REGIONS['jp'].tz).date()
        def match(args):
            return _matching_events(parse_cutoff(args), self.repo, (earlier, event, other), {}, None)

        self.assertEqual(match(f'id3-4 {start}'), (event,))
        self.assertFalse(match('id4 2026年11月'))
        self.assertEqual(match('id3-4'), (event, earlier))
        choices = _choose_event(parse_cutoff('id3-4 单曲 T10'), (event, earlier)).choices
        self.assertEqual([parse_cutoff(r.command).event_id for r in choices.views[0].rows], ['4', '3'])
        self.assertTrue(all(parse_cutoff(r.command).target_rank == 10 for r in choices.views[0].rows))

    def test_rank_50_keeps_missing_song_in_place_on_timeout(self):
        from ournotes_bot.query.event_cutoff_query import CutoffAnswer, _with_movements
        from ournotes_bot.rendering.cutoff_html import cutoff_sheets
        from ournotes_bot.sources.moenotes_events import BoardSnapshot

        event = self.halloween_event()
        boards = [BoardSnapshot(s, tuple(range(200, 100, -1)), fetched_ms=event.start_ms + 1)
                  for s in event.songs[:3]]
        boards[1] = BoardSnapshot(event.songs[1], error_code='timeout')
        answer = _with_movements(CutoffAnswer(parse_cutoff('/查榜线 50'), event, tuple(boards)),
                                 self.source, None)
        self.assertEqual(answer.status, 'partial')
        self.assertIn(event.songs[1].title, answer.text)
        page, = cutoff_sheets(answer, assets={}, load=None, server_label='日服')
        first, missing, last = page.model['boards']
        self.assertEqual([len(b['rows']) for b in (first, missing, last)], [21, 0, 21])
        self.assertEqual(missing['title'], '暂未获取　' + event.songs[1].title)
        self.assertIsNone(missing['observed'])
        self.assertEqual(first['rows'][10]['position'], 50)
        self.assertEqual(last['rows'][10]['score'], 151)
        self.assertEqual(page.model['notes'], [])
        expired = replace(boards[1], source='haneoka', quality='stale', error_code=None,
                          observed_scores=(123,) * 100, fetched_ms=event.start_ms)
        old = _with_movements(replace(answer, boards=(boards[0], expired), status='success'),
                              self.source, None)
        self.assertEqual(old.status, 'partial')
        page, = cutoff_sheets(old, assets={}, load=None, server_label='日服')
        header = page.model['boards'][1]
        self.assertEqual(header['title'], '数据已过期　' + event.songs[1].title)
        self.assertEqual(header['rows'], [])

    def test_full_sheets_pack_columns_and_keep_partial_results(self):
        from ournotes_bot.query.event_cutoff_query import CutoffAnswer, _with_movements
        from ournotes_bot.rendering.cutoff_html import cutoff_sheets
        from ournotes_bot.sources.moenotes_events import BoardSnapshot

        event = self.halloween_event()
        boards = tuple(BoardSnapshot(s, tuple(range(200, 100, -1)), fetched_ms=event.start_ms + 1)
                       for s in event.songs)
        def sheets(answer):
            return tuple(cutoff_sheets(answer, assets={}, load=None, server_label='日服'))

        for count, columns in ((1, 1), (2, 2), (3, 3), (4, 2)):
            answer = CutoffAnswer(parse_cutoff('单曲 1-100'), event, boards[:count])
            sheet, = sheets(answer)
            self.assertEqual(sheet.model['columns'], columns)
            self.assertEqual(len(sheet.model['boards']), count)
            self.assertEqual(len(sheet.model['boards'][0]['rows']), 100)
            self.assertGreater(sheet.scale, 0)
            self.assertLessEqual(sheet.scale, 1)
            self.assertEqual(sheet.scale * 64, int(sheet.scale * 64))
        self.assertLess(sheet.scale, 1)
        first, second = sheets(replace(answer, boards=boards + boards[:1]))
        self.assertEqual([s.model['pages'] for s in (first, second)], ['1/2', '2/2'])
        short, = sheets(replace(answer, request=parse_cutoff('单曲 1-40')))
        self.assertEqual(short.model['columns'], 1)
        empty = replace(boards[1], scores=(None,) * 100)
        partial = _with_movements(replace(answer, boards=(boards[0], empty)), self.source, None)
        page, = sheets(partial)
        self.assertEqual(len(page.model['boards']), 1)
        self.assertEqual(page.model['notes'], [])
        self.assertIn(empty.song.title, partial.text)
        stale_board = replace(boards[0], freshness="stale")
        stale = replace(answer, boards=(stale_board, boards[1]))
        stale_page, = sheets(stale)
        self.assertTrue(all(not board['status'] for board in stale_page.model['boards']))
        self.assertEqual(stale.board_label(stale_board), '旧快照')
        self.assertEqual(stale.board_label(boards[1]), '')
        self.assertEqual(_with_movements(replace(answer, boards=(empty,)), self.source, None).status, 'data_unavailable')

    def test_period_headers_require_matching_templates_without_changing_the_sheet(self):
        from ournotes_bot.application import replies
        from ournotes_bot.rendering.html_sheet import HtmlSheet

        for template in ('cutoff', 'arena-rank'):
            sheet = HtmlSheet(template, {'mode': 'list'}, {}, 1680)
            with patch.object(replies, '_capture', return_value=b'image') as capture:
                self.assertEqual(replies._capture_ranking(sheet), b'image')
                capture.assert_called_once_with(replace(sheet, template=template + '-period'))
                self.assertEqual(sheet.template, template)

    def test_template_mismatch_falls_back_on_the_same_sheet_except_after_timeout(self):
        from ournotes_bot.application import replies
        from ournotes_bot.rendering.html_sheet import HtmlRenderError, HtmlSheet

        for mode, renderer in (('watch', 'watch_pillow.render'), ('list', 'ranking_layout.render_sheet')):
            sheet = HtmlSheet('cutoff', {'mode': mode}, {}, 1680)
            with patch.object(replies, '_capture', side_effect=HtmlRenderError('layout')), \
                    patch('ournotes_bot.rendering.' + renderer, return_value=b'ok') as render:
                self.assertEqual(replies._capture_ranking(sheet), b'ok')
                render.assert_called_once_with(sheet)
                token = replies.CURRENT_CONTENT_DEADLINE.set(0)
                try:
                    with self.assertRaises(HtmlRenderError):
                        replies._capture_ranking(sheet)
                finally:
                    replies.CURRENT_CONTENT_DEADLINE.reset(token)
                self.assertEqual(render.call_count, 1)
            with patch.object(replies, '_capture', side_effect=TimeoutError):
                with self.assertRaises(TimeoutError):
                    replies._capture_ranking(sheet)

    def test_ranking_scope_roundtrip_and_conflicts(self):
        for tokens in itertools.permutations(('总榜','100','jp','仅数值')):
            request = parse_cutoff(' '.join(tokens))
            self.assertFalse(request.error)
            self.assertEqual(request.board_scope, 'total')
            self.assertEqual(parse_cutoff(request.command_label()), request)
        for query in ('总榜 单曲', '总榜 歌曲1', '总榜 歌曲ID=100118', '总榜 歌名="总榜"', '总榜 abc'):
            self.assertTrue(parse_cutoff(query).error, query)
        self.assertTrue(parse_cutoff('歌名="总榜"').error)
        self.assertEqual(parse_cutoff('单曲 20-40').board_scope, 'song')

    def test_activity_link_uses_live_only_when_the_locked_event_matches(self):
        from ournotes_bot.sources.moenotes_events import ACTIVITY_STALE_NOTE, BoardSnapshot, SourceError

        event = self.halloween_event()
        song = event.songs[0]
        board = BoardSnapshot(song, (225,) * 100, fetched_ms=event.start_ms + 1000)
        from ournotes_bot.sources.cutoff_history import HistoryView
        archive = SimpleNamespace(events=Mock(return_value=(event,)), read=Mock(return_value=HistoryView()),
                                  latest=Mock(side_effect=lambda e, song: replace(board, song=song)))
        source = self.source
        repository = SimpleNamespace(event_cutoffs=source)
        request = parse_cutoff('锁定活动4 仅数值')
        self.assertTrue(request.lock_event)
        self.assertEqual(parse_cutoff(request.command_label()), request)
        self.assertTrue(parse_cutoff('锁定活动4 id4').error)
        with patch.object(source, 'event', return_value=event) as current, \
                patch.object(source, 'boards', return_value=tuple(replace(board, song=s) for s in event.songs)) as boards, \
                patch.object(source, 'history', archive):
            live = execute_cutoff(request, repository)
            self.assertFalse(live.historical)
            self.assertEqual(tuple(b.song for b in live.boards), event.songs)
            self.assertEqual(live.event.event_id, '4')
            boards.assert_called_once()
            archive.latest.assert_not_called()
            boards.reset_mock()
            current.return_value = replace(event, event_id='5')  # same selected song in a different event
            history = execute_cutoff(request, repository)
            self.assertTrue(history.historical)
            self.assertEqual(history.event.event_id, '4')
            self.assertEqual(history.boards[0].fetched_ms, board.fetched_ms)
            boards.assert_not_called()
            self.assertEqual([call.args[1] for call in archive.latest.call_args_list], list(event.songs))
            current.return_value = replace(event, notes=(ACTIVITY_STALE_NOTE,))
            self.assertTrue(execute_cutoff(request, repository).historical)
            boards.assert_not_called()
            archive.events.return_value = ()
            self.assertIn('未找到', execute_cutoff(request, repository).message)
            current.side_effect = SourceError('pending')
            self.assertIn('暂时无法确认当前活动', execute_cutoff(request, repository).message)
            boards.assert_not_called()

    def test_verified_format_is_scoped_to_complete_event_identity(self):
        from ournotes_bot.sources.moenotes_events import event_ranking_format
        event = self.halloween_event()
        self.assertTrue(event_ranking_format(event).total_enabled)
        self.assertTrue(event_ranking_format(replace(event, songs=event.songs[::-1])).total_enabled)
        for changed in (replace(event, server='tw'), replace(event, event_id='5'),
                        replace(event, start_ms=event.start_ms+1), replace(event, songs=event.songs[:3])):
            self.assertIsNone(event_ranking_format(changed).total_enabled)
        old = replace(event, event_id='1', start_ms=1790758800000, end_ms=1791460799000,
                      songs=tuple(replace(s, challenge_id=str(i+1),music_id=mid)
                                  for i,(s,mid) in enumerate(zip(event.songs,('100109','100056','100063')))))
        self.assertFalse(event_ranking_format(old).total_enabled)

    def test_tracker_total_switch_does_not_stop_five_minute_song_sampling(self):
        from ournotes_bot.sources.cutoff_sampler import HistorySampler
        from ournotes_bot.sources.moenotes_events import SourceError

        self.source.scheduled_history_only = True
        self.source.total_rankings = Mock(connected=True)
        self.source.total_rankings.sample.return_value = 'valid'
        original = self.source._json
        state = dict(rankingEnabled=False, collectStatus='disabled')
        songs = False

        def current(url, deadline):
            data, headers = original(url, deadline)
            if url.endswith('/events/current'):
                data.update(eventId='8', stale=False, totalRanking=state.copy())
                if not songs:
                    data['challengeRankings'] = []
            return data, headers

        sampler = HistorySampler(self.source, clock=lambda: self.fx.now)
        with patch.object(self.source, '_json', side_effect=current):
            result = sampler.sample_once()
            self.assertEqual(result['_state'], 'succeeded')
            self.assertEqual([r['code'] for r in result['regions']], ['no_collecting_songs'] * 4)
            self.assertEqual(self.ask('总榜').status, 'empty')
            self.source.total_rankings.capture.assert_not_called()
            self.source.total_rankings.sample.assert_not_called()
            self.fx.now += 900
            songs = True
            self.assertEqual(sampler.interval, 300)
            for _ in range(2):
                result = sampler.sample_once()
                self.assertEqual(result['new_valid_observations'], 12)
                self.assertEqual(result['regions'][0]['board_count'], 3)
                self.fx.now += sampler.interval
            self.source.total_rankings.sample.assert_not_called()
            event = self.source.event('jp', self.source.deadline())
            points = self.source.history.read(event, event.songs[0], (1,)).points
            self.assertEqual(points[1].time_ms - points[0].time_ms, 300_000)
            self.fx.now += 300
            self.fx.errors['/events/current'] = SourceError('network')
            self.assertIsNone(self.source.event('jp', self.source.deadline()).total_ranking_enabled)
            self.fx.errors.clear()
            state.update(rankingEnabled=True, collectStatus='finalizing')
            songs = False
            self.fx.status = 'aggregation'
            self.fx.now += 300
            sampler.sample_once()
            self.assertEqual(self.source.total_rankings.sample.call_count, 4)

    def test_tracker_never_infers_total_closure_from_other_flags_or_stale_data(self):
        rows = ((None, False), ({}, False), (dict(rankingEnabled=False), False),
                (dict(rankingEnabled=0, collectStatus='disabled'), False),
                (dict(rankingEnabled=False, collectStatus='collecting'), False),
                (dict(rankingEnabled=True, collectStatus='disabled'), False),
                (dict(rankingEnabled=False, collectStatus='disabled'), True))
        for total, stale in rows:
            self.fx.now += 300
            data = dict(eventId='8', eventStatus='nowOn', challengeRankings=[], stale=stale,
                        rankingDisabled=True, totalMusicRankingDisabled=True, totalRanking=total)
            with self.subTest(total=total, stale=stale), patch.object(self.source, 'transport',
                                                                     return_value=(encoded(data), {})):
                event = self.source.event('jp', self.source.deadline())
                self.assertIsNone(event.total_ranking_enabled)

    def test_total_query_never_reads_song_boards_or_writes_history(self):
        event = self.halloween_event()
        with patch.object(self.source, 'event', return_value=event), \
                patch.object(self.source, 'boards', side_effect=AssertionError('song read')), \
                patch.object(self.source.history, 'read', side_effect=AssertionError('history read')):
            answer = self.ask('总榜 100')
            self.assertIn('综合榜数据暂未接入', answer.text)
            self.assertEqual(answer.status, 'data_unavailable')
            self.assertFalse(answer.boards)
            self.assertFalse(render_cutoff(answer))

    def test_four_song_overview_and_outage_keep_total_capability(self):
        from ournotes_bot.sources.moenotes_events import BoardSnapshot
        event = self.halloween_event()
        boards = tuple(BoardSnapshot(song, tuple(20_000_000-r for r in range(100))) for song in event.songs)
        with patch.object(self.source, 'event', return_value=event), patch.object(self.source, 'boards', return_value=boards):
            answer = self.ask('100')
            self.assertEqual(len(answer.boards), 4)
            self.assertIn('综合榜数据暂未接入', answer.text)
            self.assertFalse(self.ask('单曲 100').ranking_notes)
            self.assertEqual(len(render_cutoff(answer)), 1)
            self.assertEqual(len(render_cutoff(self.ask())), 2)
        missing = tuple(BoardSnapshot(song, status='来源暂不可用') for song in event.songs)
        with patch.object(self.source, 'event', return_value=event), patch.object(self.source, 'boards', return_value=missing):
            answer = self.ask()
            self.assertIn('综合榜数据暂未接入', answer.text)
            self.assertFalse(render_cutoff(answer))
            self.assertIn('所选单曲榜暂无可用分数', answer.text)
        partial = (boards[0], *missing[1:])
        with patch.object(self.source, 'event', return_value=event), patch.object(self.source, 'boards', return_value=partial):
            self.assertEqual(self.ask().status, 'success')
            self.assertFalse(self.ask().message)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fx = PublicFixture()
        def transport(url, timeout):
            raw, headers = self.fx(url, timeout)
            if '/tw/events/current' in url:
                import json
                payload = json.loads(raw)
                payload['challengeRankings'].reverse()
                raw = encoded(payload)
            return raw, headers
        self.source = EventCutoffRepository(Path(self.tmp.name)/'current', transport=transport,
                                           clock=lambda: self.fx.now, monotonic=lambda: self.fx.now)
        self.source.history = CutoffHistory(Path(self.tmp.name)/'history.sqlite3', min_free_mb=0)
        self.repo = SimpleNamespace(event_cutoffs=self.source)

    def ask(self, text=''):
        return execute_cutoff(parse_cutoff('/查榜线 ' + text), self.repo)

    def test_song_score_limit_defaults_and_environment_override(self):
        import os
        from ournotes_bot.config import Settings

        self.assertEqual(Settings('', '', '', Path(self.tmp.name), 1).cutoff_score_display_limit, 50_000_000)
        with patch('ournotes_bot.config.load_dotenv'), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(Settings.from_env().cutoff_score_display_limit, 50_000_000)
            os.environ['OURNOTES_CUTOFF_SCORE_DISPLAY_LIMIT'] = '30000000'
            self.assertEqual(Settings.from_env().cutoff_score_display_limit, 30_000_000)
            os.environ['OURNOTES_CUTOFF_SCORE_DISPLAY_LIMIT'] = '0'
            with self.assertRaises(ValueError):
                Settings.from_env()

    def test_historical_song_without_latest_rank_uses_configured_score_limit(self):
        from test_cutoff_history import NOW, board, event

        for score, limit, visible in ((60_000_000, 100_000_000, True), (40_000_000, 30_000_000, False),
                                      (40_000_000, 40_000_000, True)):
            with self.subTest(score=score, limit=limit):
                edition = event(ident=str(limit // 1_000_000))
                self.source.score_display_limit = limit
                for i, scores in enumerate(((score,), (None, None, 120))):
                    sample = board(edition, NOW + i * 60_000, scores=scores)
                    self.assertEqual(self.source.history.record(edition, sample), 'valid')
                answer = self.ask(f'id{edition.event_id} 单曲 T1 T2')
                if visible:
                    self.assertEqual(answer.status, 'success', answer.text)
                    self.assertIsNone(answer.boards[0].score(1))
                    line = answer.timeline(answer.boards[0])[1][0].lines[0]
                    self.assertEqual(line.points, ((NOW, score, True),))
                else:
                    self.assertEqual(answer.status, 'data_unavailable')
                    self.assertIn('所选排名暂无有效历史分数', answer.message)
                raw = self.source.history.read(edition, edition.songs[0], (1,))
                self.assertEqual(raw.points[0].scores, (score,))

    def test_missing_latest_song_rank_reaches_the_actual_reply_as_a_dated_observation(self):
        from ournotes_bot.application.replies import prepare_reply
        from ournotes_bot.rendering.cutoff_html import build_cutoff
        from ournotes_bot.sources.moenotes_events import display_time
        from test_cutoff_history import NOW, board, event

        edition = event(ident='97')
        for i, values in enumerate(((49_999_999,), (50_000_000,), (None, None, 123))):
            self.assertEqual(self.source.history.record(edition, board(edition, NOW+i*60_000, scores=values)), 'valid')
        query = 'id97 单曲 T1 T2'
        result = self.ask(query)
        self.assertEqual(len(result.boards), 1)
        self.assertIsNone(result.boards[0].score(1))
        self.assertIn('50,000,000', result.text)
        self.assertIn(display_time(NOW+60_000, 'jp'), result.text)
        model = build_cutoff(result, assets={}, load=None, server_label='日服').model
        song, = model['boards']
        self.assertFalse(song['rows'])
        self.assertTrue(song['insights'])
        self.assertIsNone(song['observed'])
        self.assertTrue(model.get('hasInsights'))
        with patch('ournotes_bot.application.replies.html_sheet.enabled', return_value=False), \
             patch('ournotes_bot.rendering.event_cutoff_visuals.load_artwork', return_value={}):
            reply = prepare_reply('/查榜线 ' + query, self.repo, None)
        self.assertIn('历史观测', reply.text)
        self.assertNotIn('T1：暂无数据', reply.text)
        with Image.open(io.BytesIO(reply.image)) as image:
            self.assertGreater(image.height, song['insightHeight'])

    def test_live_missing_song_recovers_only_valid_history_and_keeps_other_boards_current(self):
        from ournotes_bot.rendering.cutoff_html import build_cutoff
        from ournotes_bot.sources.moenotes_events import BoardSnapshot, display_time
        from test_cutoff_history import board

        event = self.halloween_event()
        stamp = event.start_ms + 5_000
        for i, values in enumerate(((50_000_000, 42), (50_000_001, 43))):
            self.assertEqual(self.source.history.record(event, board(event, stamp+i*5000, scores=values)), 'valid')
        unavailable = tuple(BoardSnapshot(s, error_code='timeout') for s in event.songs)
        current = replace(unavailable[1], scores=(75, 40), error_code=None, fetched_ms=stamp+7000)
        for boards in (unavailable, (unavailable[0], current, *unavailable[2:])):
            with patch.object(self.source, 'event', return_value=event), patch.object(self.source, 'boards', return_value=boards):
                result = self.ask('单曲 T1 T2')
            self.assertEqual(result.status, 'partial')
            self.assertFalse(result.message)
            self.assertIn(display_time(stamp, 'jp'), result.text)
            self.assertIn('50,000,000', result.text)
            self.assertNotIn('50,000,001', result.text)
            self.assertIsNone(result.boards[0].score(1))
            model = build_cutoff(result, assets={}, load=None, server_label='日服').model
            first, second, *rest = model['boards']
            self.assertTrue(first['insights'])
            self.assertEqual(first['rows'], [])
            self.assertIsNone(first['observed'])
            self.assertEqual([r['score'] for r in second['rows']], [] if boards is unavailable else [75, 40])
            self.assertFalse(any(b.get('insights') for b in rest))

    def test_missing_song_uses_the_season_without_extending_the_daily_plot(self):
        from ournotes_bot.sources.moenotes_events import BoardSnapshot, display_time
        from test_cutoff_history import NOW, board, event

        for ident, last in (('97', (None,)*6 + (123,)), ('98', (50_000_001,))):
            edition = event(ident=ident)
            for stamp, values in ((NOW, (49_999_999,)), (NOW + 25*3_600_000, last)):
                self.assertEqual(self.source.history.record(edition, board(edition, stamp, scores=values)), 'valid')
            empty = BoardSnapshot(edition.songs[0], error_code='timeout')
            with patch.object(self.source, 'event', return_value=edition), patch.object(self.source, 'boards', return_value=(empty,)):
                live = self.ask('单曲')
            answers = [live]
            if ident == '97':
                answers.extend((self.ask('id97 单曲'), self.ask('id97 单曲 T1 T2')))
            for answer in answers:
                with self.subTest(event=ident, mode=answer.request.mode, archived=answer.historical):
                    self.assertIn('49,999,999', answer.text)
                    self.assertIn(display_time(NOW, 'jp'), answer.text)
                    self.assertIsNone(answer.boards[0].score(1))
                    daily = answer.timeline(answer.boards[0])[1][-1]
                    self.assertIn('近 24 小时', daily.title)
                    self.assertFalse(daily.lines[0].points)

    def test_song_history_error_leaves_peer_scores_and_other_history_available(self):
        from ournotes_bot.sources.cutoff_history import HistoryPoint, HistoryView
        from ournotes_bot.sources.moenotes_events import BoardSnapshot, SourceError

        event = self.halloween_event()
        boards = tuple(BoardSnapshot(song, (123,) if i == 2 else ()) for i, song in enumerate(event.songs))
        point = HistoryPoint(event.start_ms+1_000, (444_555,), event.start_ms+1_000)
        reads = [SourceError('storage_error'), HistoryView((point,)), HistoryView(), HistoryView()]
        with patch.object(self.source, 'event', return_value=event), patch.object(self.source, 'boards', return_value=boards), \
             patch.object(self.source.history, 'read', side_effect=reads):
            result = self.ask('单曲')
        self.assertIn('444,555', result.text)
        self.assertEqual(result.boards[2].score(1), 123)
        self.assertIsNone(result.missing_history(result.boards[0]))

    def test_unreadable_archived_song_does_not_hide_other_songs(self):
        from ournotes_bot.sources.moenotes_events import BoardSnapshot, SourceError

        event = self.halloween_event()
        def latest(edition, song):
            if song == event.songs[0]:
                raise SourceError('history_unavailable')
            return BoardSnapshot(song, (23_456,), fetched_ms=edition.start_ms+1_000)

        with patch.object(self.source.history, 'events', return_value=(event,)), \
             patch.object(self.source.history, 'latest', side_effect=latest):
            answer = self.ask('id4 单曲')
        self.assertEqual(answer.status, 'partial')
        self.assertEqual([b.score(1) for b in answer.boards], [None, 23_456, 23_456, 23_456])
        self.assertIn('23456', answer.text)

    def _official_fixture(self):
        from ournotes_bot.sources.cutoff_history import HaneokaCutoffHistory, OpenCutoffHistory, SourceHistory
        from ournotes_bot.sources.haneoka.event_cutoffs import HaneokaEventCutoffRepository
        from ournotes_bot.sources.history_partitions import ProviderHistory
        from test_haneoka_cutoffs import Fixture

        path = Path(self.tmp.name)
        fixture = Fixture()
        fixture.provider = 'official'
        fixture.rows[0]['score'] = 40_123_456
        source = HaneokaEventCutoffRepository(path/'live', transport=fixture,
                                              clock=lambda: fixture.now, monotonic=lambda: fixture.now)
        store = ProviderHistory(HaneokaCutoffHistory(path/'official.db', min_free_mb=0))
        source.history = SourceHistory(self.source.history, OpenCutoffHistory(path/'open.db'),
                                       active='haneoka', haneoka=store)
        source.player_observations = Mock()
        event = source.event('jp', source.deadline())
        song, = event.songs
        recorded = source.board(event, song, source.deadline())
        self.assertEqual(store.read_board(event, recorded, (1,)).points[0].scores, (40_123_456,))
        return fixture, source, store, event, recorded

    def test_public_archive_partial_song_has_no_local_storage_diagnostic(self):
        from contextlib import nullcontext
        from ournotes_bot.commands import resolve_command
        from ournotes_bot.sources.moenotes_events import BoardSnapshot

        _, source, _, event, sample = self._official_fixture()
        source.total_rankings = SimpleNamespace(archive=SimpleNamespace(query_scope=nullcontext))
        source.player_observations.read.return_value = ()
        source.player_observations.latest_board.return_value = BoardSnapshot(
            sample.song, (40_123_456,), sample.fetched_ms, source='haneoka_archive',
            provider='official', game_region='jp', status='Haneoka 历史观测')
        repo = SimpleNamespace(event_cutoffs=source)
        with patch.object(source.history, 'events', return_value=(event,)), \
                patch.object(source.history, 'latest', return_value=BoardSnapshot(sample.song, source='haneoka')):
            answer = resolve_command(f'/查榜线 id{event.event_id} 单曲', repo).cutoff
        self.assertTrue(answer.historical)
        self.assertEqual(answer.boards[0].source, 'haneoka_archive')
        self.assertIn('40123456', answer.text)
        self.assertIsNone(answer.boards[0].score(100))
        self.assertNotIn('历史存储', answer.text)

    def test_current_total_fallback_uses_the_same_public_event_notes_as_songs(self):
        from ournotes_bot.commands import resolve_command
        from ournotes_bot.sources.moenotes_events import ACTIVITY_STALE_NOTE
        from ournotes_bot.sources.total_rankings import TotalRankingSnapshot, event_key

        _, source, _, event, sample = self._official_fixture()
        internal = '静态活动身份尚未匹配，名称与素材暂不可用。'
        event = replace(event, total_ranking_enabled=True)
        stamp = sample.fetched_ms
        total = TotalRankingSnapshot(event_key(event), 'haneoka', (125_000_001,)*100, stamp, stamp, stamp)
        source.total_rankings = SimpleNamespace(connected=True, capture=lambda *args: total)
        repo = SimpleNamespace(event_cutoffs=source)
        for stale in (False, True):
            notes = (internal, ACTIVITY_STALE_NOTE) if stale else (internal,)
            with patch.object(source, 'event', return_value=replace(event, notes=notes)):
                answer = resolve_command('/查榜线 总榜', repo).cutoff
            self.assertEqual(answer.total.score(1), 125_000_001)
            self.assertNotIn(internal, answer.text)
            self.assertEqual(ACTIVITY_STALE_NOTE in answer.text, stale)

    def test_official_total_missing_positions_only_read_matching_history_for_overviews(self):
        from ournotes_bot.commands import resolve_command
        from ournotes_bot.sources.moenotes_events import SourceError, display_time
        from ournotes_bot.sources.total_rankings import TotalRankingHistory, TotalRankingRepository, TotalRankingSnapshot, event_key

        fixture, source, _, event, song = self._official_fixture()
        event = replace(event, total_ranking_enabled=True)
        store = TotalRankingHistory(Path(self.tmp.name)/'total.db', 'haneoka', min_free_mb=0)
        source.total_rankings = TotalRankingRepository(store, fetch=Mock(side_effect=SourceError('network')),
                                                       clock=lambda: fixture.now)
        source.player_observations.read.return_value = ()
        repository = SimpleNamespace(event_cutoffs=source)
        stamp = int(fixture.now*1000) - 60_000
        saved = TotalRankingSnapshot(event_key(event), 'haneoka', (125_000_001, 0), stamp, stamp, stamp,
                                     player_ids=('444', None), player_names=('旧玩家', None))
        self.assertEqual(store.record(event, saved), 'valid')

        def ask(args, edition=event):
            with patch.object(source, 'event', return_value=edition), patch.object(source, 'boards', return_value=(song,)):
                return resolve_command('/查榜线 ' + args, repository).cutoff

        with patch.object(store, 'read', wraps=store.read) as read:
            for command in ('总榜 T1', '总榜 前100', '单曲'):
                self.assertNotIn('125,000,001', ask(command).text)
            now = int(fixture.now*1000)
            current = TotalRankingSnapshot(event_key(event), 'haneoka', (120,)*100, now, now, now)
            with patch.object(source.total_rankings, 'capture', return_value=current):
                complete = ask('总榜')
                self.assertIsNone(complete.missing_history(complete.total))
            read.assert_not_called()
        for command in ('总榜', ''):
            answer = ask(command)
            self.assertFalse(answer.message)
            self.assertIsNone(answer.total.score(1))
            self.assertIn('125,000,001', answer.text)
            self.assertNotIn('旧玩家', answer.text)
            self.assertEqual(answer.missing_history(answer.total).rows[:2],
                             (('T1', display_time(stamp, 'jp'), '125,000,001'), ('T2', '—', '—')))
            if not command:
                self.assertEqual(answer.boards[0].score(1), song.score(1))
        shifted = replace(event, api_start_ms=event.start_ms+1000, api_end_ms=event.end_ms)
        self.assertEqual(ask('总榜', shifted).status, 'data_unavailable')
        self.assertEqual(store.save_current(event, replace(current, scores=(None, 110_000_000))), 'cached')
        answer = ask('总榜')
        self.assertIsNone(answer.total.score(1))
        self.assertEqual(answer.total.score(2), 110_000_000)
        self.assertIn('125,000,001', answer.text)

    def test_partial_current_total_does_not_publish_storage_diagnostics(self):
        from ournotes_bot.commands import resolve_command
        from ournotes_bot.sources.cutoff_history import HistoryView
        from ournotes_bot.sources.total_rankings import TotalRankingSnapshot, event_key

        _, source, _, event, sample = self._official_fixture()
        event = replace(event, total_ranking_enabled=True)
        stamp = sample.fetched_ms
        note = '综合榜历史暂不可用，未改查单曲历史。'
        total = TotalRankingSnapshot(event_key(event), 'haneoka', (None, 110_000_000), stamp, stamp, stamp)
        history = SimpleNamespace(read=lambda *a, **kw: HistoryView(warning=note))
        source.total_rankings = SimpleNamespace(connected=True, capture=lambda *a: total, history=history)
        with patch.object(source, 'event', return_value=event):
            answer = resolve_command('/查榜线 总榜', SimpleNamespace(event_cutoffs=source)).cutoff
        self.assertEqual(answer.total_history.warning, note)
        self.assertIn('110000000', answer.text)
        self.assertNotIn(note, answer.text)

    def test_haneoka_outage_reads_only_a_matching_local_song_partition(self):
        from ournotes_bot.sources.history_partitions import TIMES

        fixture, source, store, event, recorded = self._official_fixture()
        later = recorded.fetched_ms + 1_000
        bridge = replace(recorded, provider='moenotes', time_kind=TIMES['moenotes'],
                         fetched_ms=later, server_ms=later, received_ms=later,
                         scores=(38_123_456, None, 0), observed_scores=None)
        self.assertEqual(store.record(replace(event, provider='moenotes'), bridge), 'valid')
        self.assertEqual(store.latest(event, recorded.song).provider, 'moenotes')
        fixture.now += 900
        fixture.failure = True
        with patch.object(source, 'event', return_value=event):
            result = execute_cutoff(parse_cutoff('/查榜线 单曲'), SimpleNamespace(event_cutoffs=source))
        self.assertEqual(result.status, 'partial')
        self.assertFalse(result.boards[0].has_values)
        self.assertIn('40,123,456', result.text)
        self.assertNotIn('synthetic user', result.text)
        source.player_observations.read.assert_not_called()
        with patch.object(source, 'event', return_value=replace(event, provider='moenotes')):
            other = execute_cutoff(parse_cutoff('/查榜线 单曲'), SimpleNamespace(event_cutoffs=source))
        self.assertNotIn('40,123,456', other.text)

    def test_expired_song_can_still_show_the_same_verified_historical_observation(self):
        from ournotes_bot.sources.moenotes_events import display_time

        fixture, source, store, event, recorded = self._official_fixture()
        for offset in (0, 120_000):
            with self.subTest(offset=offset):
                fetched = recorded.fetched_ms + offset
                stamp = fetched + offset
                if offset:
                    adjusted = replace(recorded, fetched_ms=fetched, server_ms=fetched, received_ms=stamp, http_date_ms=stamp)
                    self.assertEqual(store.record(event, adjusted), 'valid')
                stale = replace(recorded, scores=(), fetched_ms=fetched, server_ms=fetched+900_000,
                                received_ms=stamp+900_000, quality='stale', freshness='stale')
                with patch.object(source, 'event', return_value=event), patch.object(source, 'boards', return_value=(stale,)):
                    result = execute_cutoff(parse_cutoff('/查榜线 单曲'), SimpleNamespace(event_cutoffs=source))
                self.assertEqual(result.status, 'partial')
                self.assertIn(display_time(stamp, 'jp'), result.text)
                self.assertNotIn('synthetic user', result.text)
                self.assertIsNone(result.boards[0].score(1))

    def test_song_text_uses_explicit_gaps_without_internal_history_diagnostics(self):
        _, source, store, event, recorded = self._official_fixture()
        stamp = recorded.fetched_ms + 60_000
        anomalous = replace(recorded, scores=(50_000_001, None, 0), observed_scores=None,
                            fetched_ms=stamp, received_ms=stamp, server_ms=stamp)
        self.assertEqual(store.record(event, anomalous), 'valid')
        current = replace(recorded, scores=(None, 49_000_000), fetched_ms=stamp+60_000, player_ids=())
        with patch.object(source, 'event', return_value=event), patch.object(source, 'boards', return_value=(current,)):
            result = execute_cutoff(parse_cutoff('/查榜线 单曲 T1 T2'), SimpleNamespace(event_cutoffs=source))
        self.assertIn('40,123,456', result.text)
        self.assertIn('49000000', result.text)
        self.assertIn('异常分数', result.text)
        self.assertNotIn('official', result.text)
        self.assertNotIn('分区', result.text)
        self.assertEqual(result.text.count('近1小时 —　近24小时 —'), 2)

    def test_song_score_limit_keeps_boundary_and_breaks_only_the_outlier(self):
        from ournotes_bot.rendering.cutoff_html import build_cutoff
        from ournotes_bot.sources.cutoff_history import HistoryPoint, HistoryView
        from ournotes_bot.sources.moenotes_events import BoardSnapshot

        event = self.halloween_event()
        boards = tuple(BoardSnapshot(song, (50_000_001, 50_000_000, 30_000_001)) for song in event.songs)
        board = boards[0]
        with patch.object(self.source, 'event', return_value=event), patch.object(self.source, 'boards', return_value=boards):
            answer = self.ask('单曲 T1 T2 T3')
            self.source.score_display_limit = 30_000_000
            custom = self.ask('单曲 T1 T2 T3')
        self.assertEqual(answer.status, 'success', answer.text)
        self.assertEqual(custom.score_label(board, 3), '异常分数 30000001')
        self.assertEqual(answer.score_label(board, 2), '50000000')
        self.assertEqual(answer.gap(board, 3), -19_999_999)
        self.assertIsNone(answer.gap(board, 2))
        self.assertIn('异常分数 50000001', answer.text)
        self.assertEqual([answer.table_cells(board, p, {})[1] for p in answer.ranks],
                         ['异常 50000001', '50000000', '30000001'])
        rows = build_cutoff(answer, assets={}, load=lambda *_: None, server_label='jp').model['boards'][0]['rows']
        self.assertEqual([(row['score'], row['abnormal']) for row in rows],
                         [(50_000_001, True), (50_000_000, False), (30_000_001, False)])
        points = tuple(HistoryPoint(event.start_ms + 60_000 * i, (score,), event.start_ms + 60_000 * i)
                       for i, score in enumerate((30_000_001, 50_000_001, 50_000_000)))
        answer = replace(answer, histories=((board.song.challenge_id, HistoryView(points)),))
        self.assertIn('50,000,000', answer.history_for(board).warning)
        line = answer.timeline(board)[1][0].lines[0]
        self.assertEqual([(v, gap) for _, v, gap in line.points], [(30_000_001, True), (50_000_000, True)])
        self.assertEqual(points[1].scores, (50_000_001,))

    def test_server_scope_rank_all_six_orders_and_dedup(self):  # A11/A14/A17
        requests = []
        for groups in itertools.permutations(('hk', '单曲', '100')):
            answer = self.ask(' '.join(groups))
            self.assertEqual(answer.status, 'success', answer.text)
            self.assertEqual(answer.request.server, 'tw')
            self.assertEqual(answer.ranks, tuple(range(90, 101)))
            self.assertEqual(answer.request.target_rank, 100)
            self.assertEqual(answer.boards[0].song.music_id, '103')
            requests.append(answer.request)
        self.assertTrue(all(r == requests[0] for r in requests))
        self.assertEqual(self.ask('100 单曲 hk 国服 單曲 100').request, requests[0])
        self.assertEqual(sum(u.endswith('/ranking') for u in self.fx.calls), 3)

    def test_range_and_modifier_all_orders(self):  # A07/A12/A20
        canonical = self.ask('hk 单曲 20-40 仅数值')
        for groups in itertools.permutations(('hk', '单曲', '20—40', '仅数值')):
            with patch.object(self.source.history, 'read', side_effect=AssertionError('history read')):
                answer = self.ask(' '.join(groups))
            self.assertEqual(answer.request, canonical.request)
            self.assertEqual(answer.ranks, tuple(range(20, 41)))
            self.assertEqual(answer.request.mode, 'range')

    def test_near_boundaries_and_t_compatibility(self):  # A04/A06/A08/A10
        for n, first, last in ((1,1,11),(5,1,15),(50,40,60),(95,85,100),(100,90,100)):
            answers = [self.ask(token) for token in (str(n),f'T{n}',f't{n}')]
            self.assertTrue(all(a.ranks == tuple(range(first,last+1)) for a in answers))
            self.assertTrue(all(a.request.mode == 'near' and a.request.target_rank == n for a in answers))
        exact = self.ask('50-50')
        self.assertEqual(exact.ranks, (50,))
        self.assertEqual(exact.request.mode, 'range')
        self.assertIsNone(exact.request.target_rank)

    def test_old_song_selectors_fail_before_reading_any_source(self):
        for text in ('单曲 曲ID=100119', '单曲 歌曲ID=7', '单曲 曲id=7 id3',
                     '歌曲2', '歌曲二', '歌2', '第2首', '第二首', '歌曲ID=101',
                     '歌名="GO en 50-50 37"', '夢我夢中', '歌名="123"'):
            answer = self.ask('hk ' + text)
            self.assertEqual(answer.status, 'invalid_arguments', text)
            self.assertIn('榜线按活动查询', answer.text)
        self.assertFalse(self.fx.calls)
        self.assertEqual(len(self.ask('1').boards), 3)

    def test_conflicting_and_invalid_slots_never_guess(self):  # A17/A18
        for text in ('jp hk 歌曲1','歌曲1 歌曲2','50 40-60',
                     '40-20','0-110','-1','T1.5','101','T1 T2 T3 T4 T5 T6 T7',
                     '歌曲1 50 server=us','歌曲1 50 美服'):
            self.assertEqual(self.ask(text).status,'invalid_arguments',text)



    def test_ranked_queries_skip_trend_reads_and_still_record_boards(self):  # A20/A21
        # Even when one SQLite transaction exceeds the store's external-contention budget,
        # the other boards from this same response must still reach history.
        import time
        original_connect = self.source.history._connect
        def slow_write(*, write=False):
            if write:
                time.sleep(0.22)
            return original_connect(write=write)

        with patch.object(self.source.history, '_connect', side_effect=slow_write), \
                patch.object(self.source.history, 'read', wraps=self.source.history.read) as read:
            answer = self.ask('1-100')
        read.assert_not_called()
        self.assertEqual(answer.history_ranks, ())
        self.assertEqual(len(answer.ranks),100)
        for board in answer.boards:
            self.assertEqual(self.source.history.read(answer.event, board.song, (50,)).total, 1)
        self.assertEqual(sum(u.endswith('/ranking') for u in self.fx.calls),3)

    def test_command_labels_preserve_modes_and_target(self):  # A27
        for query in ('hk 单曲 100', '50-50', 'T1,T10,T37', '活动="长活动名 37" 仅数值'):
            answer = self.ask(query)
            label = QuerySpec('event_cutoff',cutoff_request=answer.request).command_label()
            again = self.ask(label.removeprefix('查榜线 '))
            self.assertEqual(answer.request,again.request,label)

    def test_default_three_songs_are_one_image_even_without_history(self):  # A01/A22
        for answer in (self.ask(), replace(self.ask(), histories=())):
            pages = render_cutoff(answer, preview_label='合成离线测试')
            self.assertEqual(len(pages),1)
            for number in range(1,4):
                self.assertIn(f'歌曲{number}',pages[0].text)
            with Image.open(io.BytesIO(pages[0].image)) as image:
                self.assertLessEqual(image.width*image.height,12_000_000)
            self.assertLessEqual(len(pages[0].image),3_000_000)

    def test_rank_table_does_not_enter_trend_renderer(self):  # A04/A05/A20
        with patch('ournotes_bot.rendering.cutoff_trends.render_trends',side_effect=AssertionError('trend drawing')):
            pages = render_cutoff(self.ask('50'))
        self.assertEqual(len(pages),1)
        self.assertIn('歌曲2',pages[0].text)
        self.assertIn('歌曲1',pages[0].text)
        for rank in range(40,61):
            self.assertIn(f'T{rank}：',pages[0].text)

    def test_full_100_rows_rank_pages_complete_before_budget(self):  # A09/A24
        import re
        answer = self.ask('1-100')
        pages = render_cutoff(answer)
        self.assertLessEqual(len(pages),5)
        rows = []
        for page in pages:
            per_rank = re.findall(r'^T(\d+)：',page.text,re.M)
            rows += list(map(int,per_rank))
            for line in page.text.splitlines():
                if re.match(r'^T\d+：',line):
                    self.assertEqual(len(line.split('：',1)[1].split('｜')),3)
            self.assertLessEqual(len(page.text),1800)
            for number in range(1,4):
                self.assertIn(f'歌曲{number}',page.text)
        self.assertEqual(rows,list(range(1,101)))
        expanded = _expand_replies([PreparedReply(answer.text,pages=tuple(PreparedReply(p.text,p.image) for p in pages))])
        self.assertEqual(len(expanded),len(pages))
        self.assertTrue(all(p.image for p in expanded))

    def test_render_failure_or_capacity_never_sends_a_truncated_table(self):  # A24
        from ournotes_bot.platforms.qq.qq import _render_prepared
        answer = self.ask('1-100')
        result = SimpleNamespace(cutoff=answer,catalog=None)
        with patch('ournotes_bot.rendering.ranking_layout.render',side_effect=ValueError('render')):
            prepared = _render_prepared(answer.text,result,self.repo,'zh')
        expanded = _expand_replies([prepared])
        self.assertLessEqual(len(expanded),5)
        self.assertIn('T100：','\n'.join(p.text for p in expanded + list(getattr(expanded[-1].context,"remaining",()))))
        self.assertTrue(all(len(p.text)<=1800 for p in expanded))
        pages = render_cutoff(answer)
        batch = [PreparedReply(answer.text,pages=tuple(PreparedReply(p.text,p.image) for p in pages))] + [PreparedReply('other')]*4
        constrained = _expand_replies(batch)
        self.assertEqual(len(constrained),5)
        self.assertTrue(constrained[0].image)
        self.assertTrue(constrained[-1].context.remaining)
        self.assertEqual(sum(p.text=='other' for p in constrained[-1].context.remaining),4)



    def test_repeated_music_id_preserves_both_challenge_boards(self):  # A15/A17
        import json
        original = self.source.transport
        def repeated(url, timeout):
            raw, headers = original(url, timeout)
            if url.endswith('/jp/events/current'):
                payload = json.loads(raw)
                payload['challengeRankings'][1]['musicId'] = '101'
                raw = encoded(payload)
            return raw, headers
        self.source.transport = repeated
        self.fx.table_rows['jp']['MasterChallengeMusic'][1]['liveMusicId'] = 101
        overview = self.ask('50-50')
        self.assertEqual([(b.song.challenge_id, b.song.music_id) for b in overview.boards],
                         [('1', '101'), ('2', '101'), ('3', '103')])
        self.assertIn('歌曲2　夢我夢中', overview.text)
        self.assertEqual(sum(u.endswith('/ranking') for u in self.fx.calls), 3)

    def test_supported_range_separators_and_invalid_chinese_numbers(self):  # A07/A18
        expected=self.ask('20-40').request
        for text in ('20—40','20 - 40','20～40','20到40','Ｔ２０－Ｔ４０','２０　～　４０'):
            self.assertEqual(self.ask(text).request,expected,text)
        for text in ('歌曲一二','歌曲十十','歌名="未闭合'):
            self.assertEqual(self.ask(text).status,'invalid_arguments',text)

    def test_local_natural_entry_shares_new_semantics_without_model(self):  # A26/A28
        from ournotes_bot.ai_query import AIQueryParser
        from ournotes_bot.config import Settings
        from ournotes_bot.data import SongRepository
        repo = SongRepository('https://offline.invalid',Path(self.tmp.name)/'main.json')
        repo.event_cutoffs = self.source
        parser = AIQueryParser(Settings('', '', 'https://offline.invalid',repo.cache_file,6,'','','https://offline.invalid',0))
        expected = self.ask('hk 100')
        with patch.object(parser,'_request',side_effect=AssertionError('model called')) as model:
            text,result = parser.answer_with_plan('/问 查榜線 100 hk',repo)
            self.assertEqual(result.cutoff.request,expected.request)
            self.assertEqual(text,expected.text)
            self.assertIn('不同服务器',parser.answer('/问 查榜线 hk jp 100',repo))
            from ournotes_bot.natural_query.native_tools import TOOLS, execute
            for question, direct in (('这期活动总榜多少', 'jp 总榜'), ('日服活动总榜现在多少', 'jp 总榜'),
                                     ('活動的綜合榜多少分', 'jp 总榜'), ('hk 活动榜线T100多少', 'hk T100')):
                expected = self.ask(direct)
                self.assertEqual(parser.answer_with_plan('/问 ' + question, repo)[1].cutoff.request, expected.request)
                receipt = execute(TOOLS['event_cutoff'], {}, question, repo)
                self.assertEqual(receipt.results[0].cutoff.request, expected.request)
                self.assertEqual(receipt.status, 'ok' if expected.status == 'success' else expected.status)
            for invalid in ('这期活动歌曲ID=101榜线多少', '活动夢我夢中榜线多少'):
                receipt = execute(TOOLS['event_cutoff'], {}, invalid, repo)
                self.assertEqual(receipt.status, 'invalid_arguments')
                self.assertIn('去掉歌名', receipt.texts[0])
            model.assert_not_called()

    def test_closed_song_and_holes_do_not_move_ordinal_or_rank(self):  # A15/A23
        import json
        original = self.source.transport
        def closed(url, timeout):
            raw,headers = original(url,timeout)
            if url.endswith('/events/current'):
                payload = json.loads(raw)
                payload['challengeRankings'][1]['rankingEnabled']=False
                raw=encoded(payload)
            return raw,headers
        self.source.transport=closed
        self.fx.players=[{'score':5},None,{'score':0}]+self.fx.players[3:]
        answer=self.ask('1-3')
        self.assertEqual([b.song.music_id for b in answer.boards],['101','102','103'])
        self.assertEqual(answer.boards[0].score(2),None)
        self.assertEqual(answer.boards[0].score(3),0)
        self.assertFalse(answer.boards[1].scores)
        self.assertIn('歌曲3',self.ask('3-3').text)
        pages=render_cutoff(answer)
        self.assertEqual(len(pages),1)
        self.assertIn('T2：暂无数据',pages[0].text)
        self.assertIn('T3：0',pages[0].text)

    def test_non_three_song_activity_is_complete_and_not_reindexed(self):  # A15
        answer=self.ask()
        songs=tuple(replace(answer.event.songs[i%3],challenge_id=str(i+1),music_id=str(201+i),title=f'合成歌曲 {i+1}') for i in range(5))
        answer=replace(answer,event=replace(answer.event,songs=songs),boards=tuple(replace(answer.boards[i%3],song=s) for i,s in enumerate(songs)),histories=())
        pages=render_cutoff(answer)
        text='\n'.join(p.text for p in pages)
        for n in range(1,6):
            self.assertIn(f'歌曲{n}　合成歌曲 {n}',text)

    def test_flat_large_integer_overview_ticks_have_readable_signs(self):  # A22
        from ournotes_bot.rendering import cutoff_trends
        from ournotes_bot.sources.cutoff_history import HistoryPoint, HistoryView
        answer = self.ask()
        giant = 10**15
        points = tuple(HistoryPoint(answer.boards[0].fetched_ms + i * 300000, (giant,) * 5,
                                    answer.boards[0].received_ms + i * 300000) for i in range(2))
        # Explicitly include the synthetic large values to keep testing axis geometry.
        answer = replace(answer, score_display_limit=giant,
                         histories=tuple((b.song.challenge_id, HistoryView(points)) for b in answer.boards))
        with patch.object(cutoff_trends, '_text', wraps=cutoff_trends._text) as draw:
            pages = render_cutoff(answer)
        rendered = '\n'.join(line for call in draw.call_args_list for line in call.args[1])
        self.assertEqual(len(pages), 1)
        self.assertIn('-1', rendered)
        self.assertIn('+0', rendered)
        self.assertNotIn('+-', rendered)
        self.assertIn('T1 / T2 / T3 / T10 / T100', rendered)


class RankingOrdinalTests(unittest.TestCase):
    def test_race_tied_first_medal_fits_under_the_column_headers(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from ournotes_bot.domain.arena_history import ArenaResult, ArenaRow
        from ournotes_bot.rendering import night_board
        from ournotes_bot.rendering.arena_panels import arena_panel

        rows = tuple(ArenaRow(p, rank, '玩家', 100, 1000, 'value', 0, 0, 0)
                     for p, rank in ((1, 1), (2, 1), (3, 3), (4, 4)))
        race = ArenaResult('race', 'jp', 1, 5, 'success', rows, end_ms=1000)
        panel = arena_panel(SimpleNamespace(standings=race, region='jp', season=5, players=()))
        sheet = night_board.Sheet(panel['rowHeight'])
        self.addCleanup(sheet.image.close)
        with patch.object(sheet, 'mark', return_value=True) as medal:
            sheet.place(80, sheet.image.height / 2, 2, 1, night_board.INK)
        _, _, cy, _, height = medal.call_args.args
        self.assertGreaterEqual(cy - height / 2, 0)

    def test_rank_ink_stays_inside_the_ring_with_clearance(self):
        from unittest.mock import patch
        from PIL import Image
        from ournotes_bot.rendering import night_board

        # The original ring's inner radius is about 41.5 px in its 100 px box.
        sheet = night_board.Sheet(1200, width=1200)
        self.addCleanup(sheet.image.close)
        with Image.new('RGBA', (100, 100)) as blank, patch.object(night_board, 'icon', return_value=blank):
            for i, rank in enumerate(range(4, 101)):
                cx, cy = 60 + 120 * (i % 10), 60 + 120 * (i // 10)
                sheet.place(cx, cy, rank, rank, night_board.INK)
                tile = sheet.image.crop((cx-50, cy-50, cx+50, cy+50)).getchannel('R')
                ink = [(x, y) for x in range(100) for y in range(100) if tile.getpixel((x, y)) >= 165]
                self.assertTrue(ink, rank)
                self.assertLessEqual(max((x-49.5)**2 + (y-49.5)**2 for x, y in ink), 38**2, rank)
                if rank in (20, 22, 23):
                    left, right = min(x for x, y in ink), max(x for x, y in ink)
                    third = (right - left) / 3
                    digits = [y for x, y in ink if x < left + third]
                    suffix = [y for x, y in ink if x > right - third]
                    self.assertAlmostEqual(min(digits), min(suffix), delta=3, msg=rank)
                    self.assertAlmostEqual(max(digits), max(suffix), delta=3, msg=rank)

    def test_native_ring_range_and_ordinal_exceptions(self):
        from ournotes_bot.rendering.night_board import rank_suffix

        for rank in (None, 0, 1, 2, 3, 101, 1000):
            self.assertEqual(rank_suffix(rank), '')
        for rank in range(4, 101):
            suffix = 'th'
            for ending, special in enumerate(('st', 'nd', 'rd'), 1):
                if rank in range(20 + ending, 100, 10):
                    suffix = special
            self.assertEqual(rank_suffix(rank), suffix, rank)


class RankingProfileTests(unittest.TestCase):
    def setUp(self):
        from ournotes_bot.rendering import ranking_profiles
        self.api = ranking_profiles
        self.addCleanup(self.api._recent.clear)
        out = io.BytesIO()
        Image.new('RGB', (80, 45), 'red').save(out, 'PNG')
        self.raw = out.getvalue()
        self.load = Mock(return_value=self.raw)

    def render(self, rows, server='jp', prepare=lambda: {}):
        files = {}
        _, result = self.api.roster_profiles(files, server, rows, self.load, False, prepare)
        self.assertEqual(set(files), set(result.values()))
        return result

    def test_missing_or_reassigned_rows_cannot_borrow_a_thumbnail(self):
        row = ('123', 10, ('one',))
        self.assertTrue(self.render([row, row]))
        self.assertTrue(self.render([row]))
        self.assertFalse(self.render([('123', 10, ()), (None, 10, ('one',))]))
        self.load.assert_called_once()
        self.load.return_value = None
        for changed in [('456', 10, ('one',)), ('123', 11, ('one',)), ('123', 10, ('two',))]:
            self.assertFalse(self.render([changed]))
        self.assertFalse(self.render([row], 'tw'))
        self.assertEqual(self.load.call_count, 5)
        now = self.api.monotonic()
        with patch.object(self.api, 'monotonic', return_value=now + 299):
            self.assertTrue(self.render([row]))
        self.assertEqual(self.load.call_count, 5)
        with patch.object(self.api, 'monotonic', return_value=now + 301):
            self.assertFalse(self.render([row]))
        self.assertEqual(self.load.call_count, 6)

    def test_selected_rank_downloads_first_with_stable_ties(self):
        from ournotes_bot.rendering.cutoff_html import _profile_order
        rows = [(98, 'a'), (99, 'b'), (100, 'c'), (101, 'd'), (102, 'e')]
        self.assertEqual(list(_profile_order(iter(rows), 100)), list('cbdae'))
        self.assertEqual(list(_profile_order(iter(rows), None)), list('abcde'))

    def test_late_cdn_reads_use_cache_and_only_start_for_a_longer_waiter(self):
        cached = ('123', 10, ('one',))
        expected = self.render([cached], 'tw')
        self.load.assert_called_once_with('tw', 'one', 9)
        with self.api.profile_scope():
            late = self.api.profile_budget()
            late.deadline = self.api.monotonic() + 1
            self.assertEqual(self.render([cached, ('456', 10, ('two',))], 'tw'), expected)
            self.assertEqual(late.left, 24)
            transfer = self.api._Transfer(b'queued', late)
            self.assertIsNone(self.api._read(self.load, 'tw', 'two', False, transfer))
            self.assertEqual(self.load.call_count, 1)
            transfer.waiters.add(self.api.ProfileBudget())
            self.assertTrue(self.api._read(self.load, 'tw', 'two', False, transfer))
            self.assertEqual(self.load.call_count, 2)

    def test_first_pages_share_one_cap_with_fallback_pages_and_sheets(self):
        self.load.return_value = b'not an image'
        rows = [(str(i), 11, (f'first-{i}', f'other-{i}')) for i in range(22)]
        with self.api.profile_scope():
            self.assertFalse(self.render(rows))
            self.assertFalse(self.render(rows))
        self.assertEqual(self.load.call_count, 24)
        self.assertEqual(sum(c.args[1].startswith('first-') for c in self.load.call_args_list), 22)
        self.assertFalse(self.api._recent)

    def test_fast_failures_leave_one_fallback_for_each_unresolved_first_page(self):
        from threading import Event

        for stamp, reverse, outcome in ((30, False, 'miss'), (31, True, 'miss'),
                                        (32, False, 'hit'), (33, True, 'cached')):
            with self.subTest(reverse=reverse, outcome=outcome):
                release, stalled = Event(), Event()
                a = ('a', stamp, tuple(f'a{i}' for i in range(9)))
                b = ('b', stamp, ('slow', 'backup'))
                rows = [a, b] + [(str(i), stamp, (str(i),)) for i in range(14)]
                if outcome == 'cached':
                    self.load.side_effect = lambda _, url, t: self.raw if url == 'backup' else None
                    self.assertTrue(self.render([b]))

                finished = self.api._Roster.finished

                def signal(roster, group, index, future):
                    finished(roster, group, index, future)
                    if group[0] == 'a' and index == 7:
                        release.set()

                def fetch(server, url, timeout):
                    if url.startswith('a'):
                        return None
                    if url == 'slow':
                        if not release.wait(2):
                            stalled.set()
                        return self.raw if outcome == 'hit' else None
                    return self.raw

                self.load.reset_mock()
                self.load.side_effect = fetch
                with patch.object(self.api._Roster, 'finished', signal):
                    result = self.render(rows[::-1] if reverse else rows)
                urls = [call.args[1] for call in self.load.call_args_list]
                self.assertFalse(stalled.is_set())
                self.assertIn(('b', b[2]), result)
                self.assertEqual(len(result), 15)
                self.assertEqual(len(urls), 24)
                self.assertEqual(urls.count('backup'), int(outcome == 'miss'))
                self.assertEqual(urls.count('a8'), int(outcome != 'miss'))

    def test_timeout_uses_only_reserved_backup_without_another_read(self):
        from threading import Event

        for case in ('timeout', 'changed', 'expiring', 'cancelled', 'late'):
            with self.subTest(case=case):
                self.api._recent.clear()
                row = ('owner', 1, ('first', 'second'))
                self.load.side_effect = lambda _, url, t: self.raw if url == 'second' else None
                expected = self.render([row])
                self.assertTrue(expected)
                if case == 'changed':
                    row = ('owner', 2, row[2])
                elif case == 'expiring':
                    key, (_, data) = self.api._recent.popitem()
                    self.api._recent[key] = (self.api.monotonic() + 1, data)

                started, release = Event(), Event()

                def fetch(*args):
                    started.set()
                    release.wait(3)
                    return None

                def prepare():
                    self.assertTrue(started.wait(1))
                    if case == 'cancelled':
                        budget.stop.set()
                    else:
                        budget.deadline = self.api.monotonic()
                    if case == 'late':
                        with self.api._lock:
                            task = next(iter(self.api._pending.values()))
                        release.set()
                        task.future.result(timeout=1)

                self.load.reset_mock()
                self.load.side_effect = fetch
                try:
                    with self.api.profile_scope():
                        budget = self.api.profile_budget()
                        budget.stop = Event()
                        actual = self.render([row], prepare=prepare)
                finally:
                    release.set()
                self.assertEqual(actual, expected if case in ('timeout', 'late') else {})
                self.load.assert_called_once_with('jp', 'first', 7.5)


    def test_warm_backup_only_releases_a_slot_for_the_same_observation_through_deadline(self):
        from threading import Event

        for stamp, case in enumerate(('warm', 'changed', 'expiring'), 40):
            with self.subTest(case=case):
                a = ('a', stamp, ('first', 'second', 'third'))
                b = ('b', stamp, ('slow', 'backup'))
                self.load.side_effect = lambda _, url, t: self.raw if url == 'backup' else None
                self.assertTrue(self.render([b]))
                if case == 'changed':
                    b = ('b', stamp + 100, b[2])
                elif case == 'expiring':
                    key, (_, data) = self.api._recent.popitem()
                    self.api._recent[key] = (self.api.monotonic() + 3, data)

                release, third = Event(), Event()

                def fetch(server, url, timeout):
                    if url == 'slow':
                        release.wait(3)
                    if url == 'third':
                        third.set()
                        return self.raw
                    return self.raw if url == 'backup' else None

                def prepare():
                    try:
                        self.assertEqual(third.wait(1 if case == 'warm' else .15), case == 'warm')
                        if case == 'warm':
                            self.api._recent.clear()
                    finally:
                        release.set()

                self.load.reset_mock()
                self.load.side_effect = fetch
                with self.api.profile_scope():
                    self.api.profile_budget().left = 4
                    result = self.render([a, b], prepare=prepare)
                self.assertIn(('b', b[2]), result)
                self.assertEqual(self.load.call_count, 4)
                self.assertEqual(len(result), 1 if case == 'changed' else 2)


    def test_reserved_slot_does_not_block_a_cached_third_page(self):
        from threading import Event

        a = ('a', 34, ('first', 'second', 'cached'))
        b = ('b', 34, ('slow', 'backup'))
        self.load.side_effect = lambda _, url, t: self.raw if url == 'cached' else None
        self.assertTrue(self.render([a]))
        self.load.reset_mock()
        release, stalled = Event(), Event()
        submit = self.api._submit

        def observe(*args):
            task = submit(*args)
            if args[3] == 'cached' and isinstance(task, bytes):
                release.set()
            return task

        def fetch(server, url, timeout):
            if url == 'slow' and not release.wait(2):
                stalled.set()
            return self.raw if url == 'backup' else None

        self.load.side_effect = fetch
        with self.api.profile_scope(), patch.object(self.api, '_submit', side_effect=observe):
            self.api.profile_budget().left = 4
            self.assertEqual(len(self.render([a, b])), 2)
        self.assertFalse(stalled.is_set())
        self.assertCountEqual([c.args[1] for c in self.load.call_args_list],
                              ['first', 'slow', 'second', 'backup'])

    def test_failed_page_advances_during_art_without_overtaking_queued_first_pages(self):
        from threading import Event

        backup, release = Event(), Event()
        rows = [('target', 10, ('missing', 'ready'))]
        rows.extend((str(i), 10, (f'peer-{i}',)) for i in range(9))

        def fetch(server, url, timeout):
            if url == 'missing':
                return None
            if url == 'ready':
                backup.set()
            elif url == 'peer-0':
                release.wait(3)
            return self.raw

        def art():
            try:
                self.assertTrue(backup.wait(2))
            finally:
                release.set()
            return {}

        submitted = []
        submit = self.api._submit

        def record(*args):
            submitted.append(args[3])
            return submit(*args)

        self.load.side_effect = fetch
        with patch.object(self.api, '_submit', side_effect=record):
            self.assertEqual(len(self.render(rows, prepare=art)), 10)
        self.assertEqual(submitted, [row[2][0] for row in rows] + ['ready'])

    def test_fallback_does_not_wait_for_a_slow_peer_or_cross_observations(self):
        from threading import Event

        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                release = Event()
                stamp = 20 + reverse
                rows = [('one', stamp, ('missing', 'ready')), ('two', stamp, ('slow',))]

                def fetch(server, url, timeout):
                    if url == 'missing':
                        raise TimeoutError()
                    if url == 'ready':
                        release.set()
                    elif not release.wait(1):
                        return None
                    return self.raw

                self.load.side_effect = fetch
                self.load.reset_mock()
                self.assertEqual(len(self.render(rows[::-1] if reverse else rows)), 2)
                self.assertEqual(self.load.call_count, 3)

    def test_full_queue_can_recover_while_preparing_art(self):
        from threading import Event

        release = Event()
        api = self.api
        budgets = [api.ProfileBudget(), api.ProfileBudget()]

        def hold(*args):
            release.wait(3)

        def art():
            release.set()
            for task in occupied:
                task.future.result(timeout=2)
            return {}

        self.load.side_effect = lambda server, url, timeout: self.raw if url == 'ready' else None
        try:
            occupied = [api._submit(object(), hold, 'jp', str(i), False, budgets[i // 16])
                        for i in range(32)]
            self.assertEqual(len(api._pending), 32)
            self.assertTrue(self.render([('1', 10, ('missing', 'ready'))], prepare=art))
        finally:
            release.set()
        self.assertEqual([call.args[1] for call in self.load.call_args_list], ['missing', 'ready'])

    def test_last_download_can_still_join_or_reuse_a_fallback_page(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        first = ('1', 10, ('bad', 'fallback'))
        others = [(str(i), 10, (str(i),)) for i in range(2, 25)]
        for n, warm, expected in ((23, False, 23), (24, False, 23), (23, True, 23), (24, True, 24)):
            with self.subTest(n=n, warm=warm):
                self.api._recent.clear()
                self.load.side_effect = lambda server, url, timeout: None if url == 'bad' else self.raw
                if warm:
                    self.assertTrue(self.render([first]))
                self.load.reset_mock()
                self.assertEqual(len(self.render([first, *others[:n - 1]])), expected)
                self.assertEqual(self.load.call_count, n if warm else 24)

        self.api._recent.clear()
        started, release = Event(), Event()

        def delayed(server, url, timeout):
            if url == 'fallback':
                started.set()
                release.wait(3)
            return None if url == 'bad' else self.raw

        self.load.side_effect = delayed
        self.load.reset_mock()
        with ThreadPoolExecutor(1) as pool:
            warmup = pool.submit(self.render, [first])
            try:
                self.assertTrue(started.wait(2))
                with self.api._lock:
                    transfer = next(iter(self.api._pending.values()))
                    joined = Event()
                    original = self.api._submit

                def submit(*args):
                    task = original(*args)
                    if task is transfer:
                        joined.set()
                        release.set()
                    return task

                with patch.object(self.api, '_submit', side_effect=submit):
                    self.assertEqual(len(self.render([first, *others])), 24)
                self.assertTrue(joined.is_set())
            finally:
                release.set()
            self.assertTrue(warmup.result(timeout=2))
        self.assertEqual(self.load.call_count, 2 + 24)

    def test_slow_first_page_starts_during_roster_and_two_callers_share_it(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        started, release = Event(), Event()

        def slow(server, url, timeout):
            started.set()
            release.wait(3)
            return self.raw

        def art():
            self.assertTrue(started.wait(2))
            release.set()
            return {}

        self.load.side_effect = slow
        rows = [('321', 44, ('image',))]
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.render, rows)
            self.assertTrue(started.wait(2))
            second = self.render(rows, prepare=art)
            self.assertTrue(second)
            self.assertEqual(first.result(), second)
        self.load.assert_called_once()

    def test_first_waiter_cannot_shorten_or_cancel_another_reply(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        for cancel in (False, True):
            with self.subTest(cancel=cancel), ThreadPoolExecutor(2) as pool:
                started, joined, release = Event(), Event(), Event()
                first = self.api.ProfileBudget()
                first.stop = Event()
                first.deadline = self.api.monotonic() + 1
                rows = [('321', 44 + cancel, ('image',))]

                def slow(server, url, timeout):
                    started.set()
                    release.wait(3)
                    return self.raw if timeout >= 2.554 else None

                self.load.reset_mock()
                self.load.side_effect = slow
                a = pool.submit(self.api.roster_profiles, {}, 'jp', rows, self.load, False, dict, first)
                self.assertTrue(started.wait(2))
                b = pool.submit(self.render, rows, 'jp', joined.set)
                self.assertTrue(joined.wait(2))
                if cancel:
                    first.stop.set()
                self.assertFalse(a.result(timeout=2)[1])
                release.set()
                self.assertTrue(b.result(timeout=2))
                self.load.assert_called_once()

    def test_finished_waiter_cannot_remove_a_queued_retry_of_the_same_key(self):
        api = self.api
        key = b'retry'
        self.load.side_effect = [None, self.raw]
        first, second = api.ProfileBudget(), api.ProfileBudget()
        old = api._submit(key, self.load, 'jp', 'url', False, first)
        self.assertIsNone(old.future.result(timeout=2))
        # Hold the dispatch lock to keep the replacement queued during cleanup.
        with api._lock:
            retry = api._submit(key, self.load, 'jp', 'url', False, second)
            old.leave(first)
            self.assertIs(api._pending.get(key), retry)
            self.assertIn(key, api._queued)
        self.assertTrue(retry.future.result(timeout=2))
        retry.leave(second)
        self.assertEqual(self.load.call_count, 2)

    def test_last_waiter_aborts_http_without_cancelling_same_key_retry(self):
        import asyncio
        from contextlib import asynccontextmanager
        from threading import Event
        from ournotes_bot.sources.haneoka import arena_profiles as profiles

        entered, cancelled, finish = Event(), Event(), Event()
        key = b'http-retry'
        url = '/api/v1/game/records/jp/cards/123_demo.png'

        @asynccontextmanager
        async def delayed(*args, **kwargs):
            entered.set()
            try:
                await asyncio.sleep(5)
                yield None
            except asyncio.CancelledError:
                cancelled.set()
                while not finish.is_set():
                    await asyncio.sleep(.01)
                raise

        api = self.api
        first, second = api.ProfileBudget(), api.ProfileBudget()
        with patch('aiohttp.ClientSession.get', delayed):
            old = api._submit(key, profiles.profile_thumbnail, 'jp', url, False, first)
            try:
                self.assertTrue(entered.wait(2))
                old.leave(first)
                self.assertTrue(cancelled.wait(1))
                retry = api._submit(key, self.load, 'jp', url, False, second)
                self.assertIsNot(old, retry)
                self.assertTrue(retry.future.result(timeout=2))
            finally:
                finish.set()
            self.assertIsNone(old.future.result(timeout=2))
            self.assertEqual(api._recent[key][1], retry.future.result())
            retry.leave(second)

    def test_retired_before_http_registration_cannot_start_or_drop_new_request(self):
        from threading import Event
        from ournotes_bot.sources.haneoka import arena_profiles as profiles

        entered, proceed, retrying, release = Event(), Event(), Event(), Event()
        api = self.api
        key = b'late-register'
        url = '/api/v1/game/records/jp/cards/123_late.png'

        def delayed(*args):
            entered.set()
            proceed.wait(3)
            return profiles.profile_thumbnail(*args)

        def replacement(*args):
            retrying.set()
            release.wait(3)
            return self.raw

        first, second = api.ProfileBudget(), api.ProfileBudget()
        with patch('aiohttp.ClientSession.get') as get:
            old = api._submit(key, delayed, 'jp', url, False, first)
            try:
                self.assertTrue(entered.wait(2))
                old.leave(first)
                retry = api._submit(key, replacement, 'jp', url, False, second)
                self.assertTrue(retrying.wait(2))
                proceed.set()
                self.assertIsNone(old.future.result(timeout=2))
                get.assert_not_called()
                self.assertIs(api._pending.get(key), retry)
                self.assertNotIn(key, api._recent)
            finally:
                proceed.set()
                release.set()
            self.assertTrue(retry.future.result(timeout=2))
            retry.leave(second)

    def test_abandoned_queue_neither_fetches_more_nor_populates_cache(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, Barrier
        from time import sleep, monotonic

        gate, release, queued = Barrier(9), Event(), Event()
        budget = self.api.ProfileBudget()
        budget.stop = Event()

        def slow(*args):
            gate.wait(timeout=3)
            release.wait(3)
            return self.raw

        self.load.side_effect = slow
        rows = [(str(i), 22, (str(i),)) for i in range(24)]
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.api.roster_profiles, {}, 'jp', rows, self.load, False, queued.set, budget)
            gate.wait(timeout=3)
            self.assertTrue(queued.wait(2))
            budget.stop.set()
            try:
                self.assertFalse(job.result(timeout=2)[1])
                self.assertFalse(self.api._pending)
                self.assertEqual(len(self.api._retiring), 8)
            finally:
                release.set()
        end = monotonic() + 2
        while self.api._retiring and monotonic() < end:
            sleep(.01)
        self.assertFalse(self.api._pending)
        self.assertFalse(self.api._retiring)
        self.assertFalse(self.api._recent)
        self.assertEqual(self.load.call_count, 8)

    def test_small_budget_and_cancellation_still_prepare_the_roster(self):
        from threading import Event
        from time import monotonic
        from ournotes_bot.domain.query_policy import CURRENT_CONTENT_DEADLINE
        from ournotes_bot.domain.query_cancellation import thread_cancel_event
        stop = Event()
        stop.set()
        art = Mock(return_value={})
        for var, value in [(CURRENT_CONTENT_DEADLINE, monotonic() + 3), (thread_cancel_event, stop)]:
            token = var.set(value)
            try:
                self.assertFalse(self.render([('123', 12, ('one',))], prepare=art))
            finally:
                var.reset(token)
        self.assertEqual(art.call_count, 2)
        self.load.assert_not_called()

    def test_shared_fallback_survives_one_cancelled_waiter(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        started, joined, failed, backup, finish = (Event() for _ in range(5))
        rows = [('123', 10, ('missing', 'ready'))]
        first = self.api.ProfileBudget()
        first.stop = Event()

        def fetch(server, url, timeout):
            if url == 'missing':
                started.set()
                failed.wait(3)
                return None
            backup.set()
            finish.wait(3)
            return self.raw

        self.load.side_effect = fetch
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(self.api.roster_profiles, {}, 'jp', rows, self.load, False, dict, first)
            try:
                self.assertTrue(started.wait(2))
                b = pool.submit(self.render, rows, 'jp', joined.set)
                self.assertTrue(joined.wait(2))
                failed.set()
                self.assertTrue(backup.wait(2))
                first.stop.set()
                self.assertFalse(a.result(timeout=2)[1])
            finally:
                failed.set()
                finish.set()
            self.assertTrue(b.result(timeout=2))
        self.assertEqual([call.args[1] for call in self.load.call_args_list], ['missing', 'ready'])
        self.assertFalse(self.api._pending)

    def test_all_pending_pages_stop_at_cap_and_respect_each_retry_deadline(self):
        from ournotes_bot.sources.haneoka import arena_profiles

        rows = [(str(i), 10, tuple(f'/api/v1/game/records/jp/cards/{i}_{j}.png' for j in range(3)))
                for i in range(1, 9)]
        self.load = arena_profiles.profile_thumbnail
        pending = (404, b'{"error":{"kind":"pending","retryAfter":60}}', {})
        with patch.object(arena_profiles, '_retry_at', {}), \
             patch.object(arena_profiles, 'public_response', return_value=pending) as fetch:
            self.assertFalse(self.render(rows))
            self.assertEqual(len({call.args[0] for call in fetch.call_args_list}), 24)
            self.assertFalse(self.render(rows))
            self.assertEqual(fetch.call_count, 24)
        self.assertFalse(self.api._pending)
        self.assertFalse(self.api._recent)

    def test_generated_card_retries_only_after_pending_expires(self):
        from ournotes_bot.sources.haneoka import arena_profiles
        url = '/api/v1/game/records/jp/cards/123_synthetic.png'
        row = ('123', 123, (url,))
        self.load = arena_profiles.profile_thumbnail
        with patch.object(arena_profiles, '_retry_at', {}), \
             patch.object(arena_profiles, 'monotonic', return_value=100) as clock, \
             patch.object(arena_profiles, 'public_response', side_effect=[
                 (404, b'{"error":{"kind":"pending","retryAfter":60}}', {}),
                 (200, self.raw, {'content-type':'image/png'})]) as fetch:
            self.assertFalse(self.render([row]))
            clock.return_value = 159
            self.assertFalse(self.render([row]))
            clock.return_value = 160
            self.assertTrue(self.render([row]))
            self.assertTrue(self.render([row]))
            self.assertEqual(fetch.call_count, 2)


class TotalRankingOfflineTests(unittest.TestCase):
    """Normalized adapter fixtures only; no claim about an upstream HTTP schema."""
    def setUp(self):
        from ournotes_bot.sources.total_rankings import TotalRankingHistory, TotalRankingRepository
        self.case=CutoffQueryV2Tests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.event=self.case.halloween_event()
        self.now=self.event.start_ms/1000+300
        self.history=TotalRankingHistory(Path(self.case.tmp.name)/'totals.sqlite3','tracker',
                                        min_free_mb=0,clock=lambda:self.now)
        self.calls=0
        def fetch(event,deadline):
            self.calls+=1
            return self.snapshot()
        self.totals=TotalRankingRepository(self.history,fetch=fetch,clock=lambda:self.now)
        self.case.source.total_rankings=self.totals

    def snapshot(self):
        from ournotes_bot.sources.total_rankings import TotalRankingSnapshot, event_key
        return TotalRankingSnapshot(event_key(self.event),'tracker',tuple(60_000_000-i*12345 for i in range(100)),
                                    int(self.now*1000)-1000,int(self.now*1000),
                                    player_ids=tuple(str(11000000001+i) for i in range(100)),
                                    player_names=tuple('合成玩家'+str(i+1) for i in range(100)))

    def ask(self,query='总榜'):
        with patch.object(self.case.source,'event',return_value=self.event):
            return self.case.ask(query)

    def test_disconnected_source_never_creates_files_or_calls_adapter(self):
        self.totals.fetch=None
        self.assertIn('暂未接入',self.ask().text)
        self.assertEqual(self.totals.sample(self.event,0),'not_connected')
        self.assertFalse(self.history.path.exists())
        self.assertEqual(self.calls,0)

    def test_current_queries_do_not_write_history_and_accept_large_totals(self):
        import sqlite3
        answer=self.ask()
        self.assertIn('60000000',answer.text)
        self.assertNotIn('异常分数',answer.text)
        self.assertEqual(answer.score_label(answer.total, 1), '60000000')
        self.assertFalse(answer.boards)
        self.assertEqual(answer.total.player_id(1),'11000000001')
        with sqlite3.connect(self.history.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM samples').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM current_totals').fetchone()[0],1)
        with patch.object(self.history,'read',side_effect=AssertionError('numeric history read')):
            self.assertTrue(render_cutoff(self.ask('总榜 100 仅数值')))
        self.assertEqual(self.calls,1)
        import json
        self.assertEqual(self.totals.sample(self.event, 0), 'valid')
        with sqlite3.connect(self.history.path) as db:
            for table in ('current_totals', 'samples'):
                payload = db.execute(f'SELECT payload FROM {table}').fetchone()[0]
                fields = json.loads(payload)
                self.assertNotIn('snapshot_id', fields)
                self.assertNotIn('source_read_ms', fields)


    def test_full_overview_splits_total_and_four_songs_without_duplicate_text(self):
        from ournotes_bot.sources.moenotes_events import BoardSnapshot
        boards=tuple(BoardSnapshot(s,(10_000_000,)*100) for s in self.event.songs)
        with patch.object(self.case.source,'boards',return_value=boards):
            answer=self.ask('')
            pages=render_cutoff(answer,preview_label='合成离线验收')
            self.assertEqual(len(pages),3)
            self.assertIn('60000000',pages[0].text)
            self.assertNotIn('60000000',pages[1].text)
            self.assertTrue(all(len(p.text)<1800 for p in pages))
            self.assertFalse(self.ask('单曲').total)

    def test_total_only_event_can_sample_without_song_history(self):
        from ournotes_bot.sources.cutoff_sampler import HistorySampler
        self.event=replace(self.event,event_id='99',songs=(),total_ranking_enabled=True)
        self.case.source.history=None
        with patch.object(self.case.source,'event',return_value=self.event):
            sampler=HistorySampler(self.case.source,servers=('jp',),clock=lambda:self.now)
            self.assertEqual(sampler.sample_once()['new_valid_observations'],1)
            self.assertEqual(sampler.sample_once()['new_valid_observations'],0)
            self.now+=300
            self.assertEqual(sampler.sample_once()['new_valid_observations'],1)
        self.assertEqual(len(self.history.read(self.event,(1,)).points),2)
        self.assertEqual(self.history.events('jp')[0].event_id,'99')
        self.assertTrue(self.ask('').total)

    def test_validation_rejects_wrong_identity_source_precision_and_position(self):
        from ournotes_bot.sources.total_rankings import validate
        from ournotes_bot.sources.moenotes_events import SourceError
        base=self.snapshot()
        for changed in (replace(base,event_key='wrong'),replace(base,source='haneoka'),
                        replace(base,scores=(True,)),replace(base,scores=(2**53,)),
                        replace(base,scores=(0,),player_ids=base.player_ids),
                        replace(base,scores=(None,),player_ids=('11000000001',),player_names=('name',))):
            with self.assertRaises(SourceError):validate(self.event,changed,'tracker')
        self.assertNotEqual(base.event_key,__import__('ournotes_bot.sources.total_rankings',fromlist=['event_key']).event_key(
            replace(self.event,songs=self.event.songs[:3])))

    def test_expired_total_read_does_not_delay_the_next_query(self):
        from ournotes_bot.sources.moenotes_events import SourceError

        self.totals.fetch = Mock(side_effect=[SourceError('budget'), SourceError('timeout'), self.snapshot()])
        self.assertIsNone(self.totals.capture(self.event, 0))
        self.assertIsNone(self.totals.capture(self.event, 0))
        self.assertEqual(self.totals.capture(self.event, 12).score(1), 60_000_000)

    def test_restart_cache_fallback_expiry_conflict_and_recovery(self):
        from ournotes_bot.sources.total_rankings import TotalRankingRepository
        from ournotes_bot.sources.moenotes_events import SourceError
        board=self.totals.capture(self.event,0)
        self.now+=61
        restored=TotalRankingRepository(self.history,fetch=Mock(side_effect=SourceError('upstream')),clock=lambda:self.now)
        self.assertEqual(restored.capture(self.event,0).score(1),60_000_000)
        self.now+=600
        self.assertIsNone(restored.capture(self.event,0).score(1))
        self.now+=61
        self.totals.capture(self.event,0)
        cached=self.totals.current[board.event_key]
        self.now+=61
        self.totals.fetch=lambda e,d:replace(cached,scores=(99,)*100,server_ms=int(self.now*1000))
        self.assertEqual(self.totals.capture(self.event,0).quality,'conflict')
        self.assertEqual(self.totals.sample(self.event,0),'conflict')
        self.assertFalse(self.history.read(self.event,(1,)).points)
        self.now+=61
        self.totals.fetch=lambda e,d:self.snapshot()
        self.assertEqual(self.totals.sample(self.event,0),'valid')
        self.assertTrue(self.history.read(self.event,(1,)).points)

    def test_sampling_gaps_old_history_and_independent_database(self):
        import sqlite3
        self.assertEqual(self.totals.sample(self.event,0),'valid')
        self.now+=300
        self.history.failure(self.event,'offline')
        self.now+=300
        self.assertEqual(self.totals.sample(self.event,0),'valid')
        view=self.history.read(self.event,(1,100))
        self.assertTrue(view.points[1].break_before)
        answer=self.ask('id4 总榜')
        self.assertEqual(answer.total.score(1),60_000_000)
        self.assertIn('最后有效观测',answer.text)
        with patch.object(self.case.source,'event',side_effect=AssertionError('historical network')):
            self.assertTrue(self.case.ask('id4 总榜').total)
        with sqlite3.connect(self.history.path) as db:
            self.assertFalse(db.execute("SELECT name FROM sqlite_master WHERE name='observations'").fetchone())

    def test_same_time_player_change_is_a_conflict_in_cache_and_history(self):
        from ournotes_bot.sources.total_rankings import TotalRankingRepository
        self.assertEqual(self.totals.sample(self.event,0),'valid')
        original=self.history.cached(self.event)
        changed=replace(original,player_ids=('11999999999',*original.player_ids[1:]))
        self.now+=61
        restarted=TotalRankingRepository(self.history,fetch=lambda e,d:replace(changed,server_ms=int(self.now*1000)),clock=lambda:self.now)
        self.assertEqual(restarted.capture(self.event,0).quality,'conflict')
        self.assertEqual(restarted.sample(self.event,0),'conflict')
        self.assertFalse(self.history.read(self.event,(1,)).points)
        self.assertIsNone(self.history.latest(self.event))

    def test_history_keeps_same_score_player_conflict_as_distinct_raw_rows(self):
        import sqlite3
        original=replace(self.snapshot(),received_ms=int(self.now*1000))
        self.assertEqual(self.history.record(self.event,original),'valid')
        changed=replace(original,player_names=('另一位合成玩家',*original.player_names[1:]))
        self.assertEqual(self.history.record(self.event,changed),'conflict')
        self.assertFalse(self.history.read(self.event,(1,)).points)
        with sqlite3.connect(self.history.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM samples').fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM samples WHERE quality='conflict'").fetchone()[0],2)

    def test_sampler_foreground_yield_marks_total_gap_without_fetching(self):
        from ournotes_bot.sources.cutoff_sampler import HistorySampler
        self.case.source.history=None
        with patch.object(self.case.source,'event',return_value=self.event):
            sampler=HistorySampler(self.case.source,servers=('jp',),clock=lambda:self.now)
            sampler.sample_once()
            self.now+=300
            with self.case.source.foreground():sampler.sample_once()
            self.assertEqual(self.calls,1)
            self.now+=300
            sampler.sample_once()
        self.assertTrue(self.history.read(self.event,(1,)).points[1].break_before)

    def test_past_combined_board_keeps_total_when_song_scores_are_missing(self):
        from ournotes_bot.sources.moenotes_events import BoardSnapshot
        board = replace(self.snapshot(), received_ms=int(self.now * 1000))
        self.assertEqual(self.history.record(self.event, board), 'valid')
        with patch.object(self.case.source.history, 'latest',
                          side_effect=lambda event, song: BoardSnapshot(song, status='未采集')):
            overview = self.case.ask('id4 100 仅数值')
            explicit = self.case.ask('id4 总榜 100 仅数值')
        self.assertEqual(overview.status, 'success')
        self.assertEqual(overview.total.score(100), explicit.total.score(100))
        self.assertIn('未采集', overview.text)

    def test_full_range_pagination_keeps_all_ranks(self):
        pages=render_cutoff(self.ask('总榜 1-100'))
        text='\n'.join(p.text for p in pages)
        for rank in range(1,101):self.assertIn(f'T{rank}：',text)
        self.assertTrue(all(len(p.text)<1800 for p in pages))

    @patch('ournotes_bot.sources.haneoka.game_assets.asset_bytes',return_value=None)
    def test_total_uses_real_command_and_reply_renderer_with_captured_fallback(self, _game_art):
        from ournotes_bot.commands import resolve_command
        from ournotes_bot.application.replies import render_prepared
        from ournotes_bot.natural_query.query_agent import QueryAgent
        from ournotes_bot.structured_query import QueryResult
        with patch.object(self.case.source,'event',return_value=self.event):
            result=resolve_command('/查榜线 总榜 100',self.case.repo)
        with patch('ournotes_bot.rendering.event_cutoff_visuals.load_artwork',return_value={}):
            prepared=render_prepared(result.cutoff.text,result,self.case.repo,'zh')
        self.assertTrue(prepared.image)
        self.assertIn('58777845',prepared.text)
        self.assertIn('综合分数榜',prepared.text)
        self.assertEqual(self.calls,1)
        query_result=QueryResult(QuerySpec(intent='event_cutoff'),cutoff=result.cutoff)
        self.assertTrue(QueryAgent._has_useful_result(query_result))
        with patch('ournotes_bot.rendering.ranking_layout.render',side_effect=ValueError('synthetic render failure')):
            failed=render_prepared(result.cutoff.text,result,self.case.repo,'zh')
        self.assertFalse(failed.image)
        self.assertEqual(failed.text,prepared.text)
        self.assertIn(result.cutoff.text, failed.text)
        self.assertEqual(self.calls,1)
        from ournotes_bot.sources.moenotes_events import BoardSnapshot
        boards=tuple(BoardSnapshot(s,(10_000_000,)*100) for s in self.event.songs)
        with patch.object(self.case.source,'event',return_value=self.event),patch.object(self.case.source,'boards',return_value=boards):
            overview=resolve_command('/查榜线',self.case.repo)
        with patch('ournotes_bot.rendering.event_cutoff_visuals.load_artwork',return_value={}):
            prepared=render_prepared(overview.cutoff.text,overview,self.case.repo,'zh')
        self.assertTrue(prepared.image)
        self.assertFalse(prepared.pages)
        self.assertIn('60000000', prepared.text)
        self.assertLess(prepared.text.index('60000000'), prepared.text.index(boards[0].song.title))

    @patch('ournotes_bot.sources.haneoka.game_assets.asset_bytes', return_value=None)
    def test_current_qq_renderer_keeps_a_complete_overview_when_scaled(self, _game_art):
        from ournotes_bot.commands import resolve_command
        from ournotes_bot.application.replies import render_prepared
        from ournotes_bot.sources.moenotes_events import BoardSnapshot
        boards = tuple(BoardSnapshot(song, (10_000_000,) * 100) for song in self.event.songs)
        with patch.object(self.case.source, 'event', return_value=self.event), \
                patch.object(self.case.source, 'boards', return_value=boards), \
                patch('ournotes_bot.rendering.event_cutoff_visuals.load_artwork', return_value={}):
            result = resolve_command('/查榜线 单曲', self.case.repo)
            full = render_prepared(result.cutoff.text, result, self.case.repo, 'zh')
            self.assertTrue(full.image)
            self.assertFalse(full.pages)
            self.assertNotIn('60000000', full.text)
            for board in boards:
                self.assertIn(board.song.title, full.text)
            with patch('ournotes_bot.rendering.readable_pages.MAX_IMAGE_PIXELS', 12_000_000), \
                    patch('ournotes_bot.rendering.readable_pages.MAX_IMAGE_EDGE', 8192):
                legacy = render_prepared(result.cutoff.text, result, self.case.repo, 'zh')
            self.assertTrue(legacy.image)
            self.assertFalse(legacy.pages)
            self.assertEqual(legacy.text, full.text)
            # A constrained canvas must still fit every board in one image.
            with patch('ournotes_bot.rendering.night_board.MAX_IMAGE_EDGE', 1800):
                prepared = render_prepared(result.cutoff.text, result, self.case.repo, 'zh')
        self.assertFalse(prepared.pages)
        self.assertTrue(prepared.image)
        from io import BytesIO
        from PIL import Image
        with Image.open(BytesIO(prepared.image)) as image:
            self.assertLessEqual(image.height, 1800)
        self.assertEqual(prepared.text, full.text)
        self.assertNotIn('60000000', prepared.text)
        for board in boards:
            self.assertIn(board.song.title, prepared.text)

    def test_concurrent_capture_coalesces_and_corrupt_cache_is_replaced(self):
        import sqlite3
        from concurrent.futures import ThreadPoolExecutor
        from ournotes_bot.sources.total_rankings import TotalRankingRepository
        with ThreadPoolExecutor(max_workers=4) as pool:
            boards=list(pool.map(lambda _:self.totals.capture(self.event,0),range(4)))
        self.assertEqual(self.calls,1)
        self.assertTrue(all(b.scores==boards[0].scores for b in boards))
        with sqlite3.connect(self.history.path) as db:
            db.execute("UPDATE current_totals SET payload='{}'")
        restored=TotalRankingRepository(self.history,fetch=self.totals.fetch,clock=lambda:self.now)
        self.assertEqual(restored.capture(self.event,0).score(1),60_000_000)
        self.assertEqual(self.calls,2)

    def test_slow_region_does_not_block_cached_region_and_waiters_share_refresh(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from ournotes_bot.sources.total_rankings import event_key

        jp = self.event
        hk = replace(jp, server='tw')
        self.totals.capture(jp, 0)
        started, waiting, release = Event(), Event(), Event()
        lock = self.totals._event_lock
        fetches = []

        def fetch(event, deadline):
            fetches.append(event.server)
            started.set()
            self.assertTrue(release.wait(5))
            return replace(self.snapshot(), event_key=event_key(event))

        def wait_for_hk(key):
            waiting.set()
            return lock(key)

        self.totals.fetch = fetch
        with ThreadPoolExecutor(max_workers=3) as pool:
            first_hk = pool.submit(self.totals.capture, hk, 0)
            try:
                self.assertTrue(started.wait(5))
                warm_jp = pool.submit(self.totals.capture, jp, 0)
                self.assertEqual(warm_jp.result(timeout=3).score(1), 60_000_000)
                with patch.object(self.totals, '_event_lock', side_effect=wait_for_hk):
                    second_hk = pool.submit(self.totals.capture, hk, 0)
                    self.assertTrue(waiting.wait(5))
                    self.now += 2
                    release.set()
                    self.assertEqual(first_hk.result(timeout=5), second_hk.result(timeout=5))
            finally:
                release.set()
        self.assertEqual(fetches, ['tw'])

    def test_bad_clock_preserves_trusted_current_across_restart_and_is_quarantined(self):
        import sqlite3
        from ournotes_bot.sources.total_rankings import TotalRankingRepository

        original = self.totals.capture(self.event, 0)
        self.now += 61
        self.totals.fetch = lambda event, deadline: replace(
            self.snapshot(), scores=(99,) * 100,
            fetched_ms=int(self.now * 1000) + 119_000, server_ms=int(self.now * 1000) + 120_000)
        fallback = self.totals.capture(self.event, 0)
        self.assertEqual((fallback.score(1), fallback.fetched_ms), (original.score(1), original.fetched_ms))
        self.assertIn('最后可用观测', fallback.status)
        self.assertEqual(self.history.cached(self.event).fetched_ms, original.fetched_ms)
        self.assertEqual(self.totals.sample(self.event, 0), 'clock_unknown')
        with sqlite3.connect(self.history.path) as db:
            self.assertEqual(db.execute('SELECT quality FROM samples').fetchall(), [('clock_unknown',)])
        restored = TotalRankingRepository(self.history, fetch=self.totals.fetch, clock=lambda: self.now)
        self.assertEqual(restored.capture(self.event, 0).score(1), original.score(1))
        self.now += 61
        self.totals.fetch = lambda event, deadline: self.snapshot()
        self.assertGreater(self.totals.capture(self.event, 0).fetched_ms, original.fetched_ms)

    def test_foreign_legacy_database_and_low_disk_are_not_modified(self):
        import sqlite3
        from ournotes_bot.sources.total_rankings import TotalRankingHistory
        other=Path(self.case.tmp.name)/'legacy.sqlite3'
        with sqlite3.connect(other) as db:
            db.execute('CREATE TABLE observations (score INTEGER)')
            db.execute('INSERT INTO observations VALUES (123)')
            db.execute('PRAGMA user_version=7')
        before=other.read_bytes()
        foreign=TotalRankingHistory(other,'tracker',min_free_mb=0,clock=lambda:self.now)
        raw=replace(self.snapshot(),received_ms=int(self.now*1000))
        self.assertEqual(foreign.record(self.event,raw),'storage_error')
        self.assertEqual(other.read_bytes(),before)
        self.history.min_free_bytes=1
        self.history.disk_usage=lambda _:SimpleNamespace(free=0)
        self.assertEqual(self.history.record(self.event,raw),'low_disk')
        self.assertFalse(self.history.path.exists())

    def test_other_source_cannot_write_existing_total_database(self):
        from ournotes_bot.sources.total_rankings import TotalRankingHistory
        self.totals.sample(self.event,0)
        before=self.history.path.read_bytes()
        foreign=TotalRankingHistory(self.history.path,'haneoka',min_free_mb=0,clock=lambda:self.now)
        raw=replace(self.snapshot(),source='haneoka',received_ms=int(self.now*1000))
        self.assertEqual(foreign.record(replace(self.event,source='haneoka'),raw),'storage_error')
        self.assertEqual(self.history.path.read_bytes(),before)

    def test_clock_quarantine_and_recovery_preserve_raw_without_plotting(self):
        import sqlite3,json
        base=self.snapshot()
        self.totals.fetch=lambda e,d:replace(base,fetched_ms=base.fetched_ms+120000,server_ms=base.server_ms+120000)
        self.assertEqual(self.totals.sample(self.event,0),'clock_unknown')
        self.assertFalse(self.history.read(self.event,(1,)).points)
        with sqlite3.connect(self.history.path) as db:
            payload,state=db.execute('SELECT payload,quality FROM samples').fetchone()
            self.assertEqual(json.loads(payload)['scores'][0],60_000_000)
            self.assertEqual(state,'clock_unknown')
        self.now+=300
        self.totals.fetch=lambda e,d:self.snapshot()
        self.assertEqual(self.totals.sample(self.event,0),'valid')
        view=self.history.read(self.event,(1,))
        self.assertEqual(len(view.points),1)
        self.assertTrue(view.points[0].break_before)

    def test_latest_orders_by_corrected_time_and_only_decodes_the_winner(self):
        from ournotes_bot.sources import total_rankings as totals

        history = totals.TotalRankingHistory(self.history.path, 'tracker', compressed=True, min_free_mb=0)
        base = replace(self.snapshot(), received_ms=int(self.now * 1000))
        skew = 3 * 60 * 60 * 1000
        late = replace(base, received_ms=base.received_ms + skew, http_date_ms=base.server_ms + skew)
        self.assertEqual(history.record(self.event, late), 'valid')
        for step in range(1, 20):
            offset = step * 300_000
            newer_raw = replace(base, fetched_ms=base.fetched_ms + offset,
                                server_ms=base.server_ms + offset, received_ms=base.received_ms + offset)
            self.assertEqual(history.record(self.event, newer_raw), 'valid')
        quarantined = replace(newer_raw, fetched_ms=newer_raw.fetched_ms + skew, http_date_ms=None)
        self.assertEqual(history.record(self.event, quarantined), 'clock_unknown')
        with patch.object(totals, 'decode', wraps=totals.decode) as decode:
            latest = history.latest(self.event)
        decode.assert_called_once()
        self.assertEqual(latest.fetched_ms, late.fetched_ms)
        self.assertEqual(latest.received_ms, late.received_ms)
        self.assertEqual(latest.player_names, late.player_names)
        self.totals.history = history
        with patch.object(history, 'read', side_effect=AssertionError('numeric history read')):
            answer = self.case.ask('id4 总榜 1 仅数值')
        self.assertEqual(answer.total.received_ms, late.received_ms)
        self.assertEqual(answer.total.score(1), late.score(1))

    def test_total_player_history_orders_by_corrected_time_and_keeps_matching_rank(self):
        from ournotes_bot.sources import total_rankings as totals
        from ournotes_bot.sources.player_observations import PlayerObservations

        history = totals.TotalRankingHistory(self.history.path, 'tracker', compressed=True, min_free_mb=0)
        self.totals.history = history
        reader = PlayerObservations(self.case.source)
        base = replace(self.snapshot(), received_ms=int(self.now * 1000), display_ranks=tuple(range(1, 101)))
        player = base.player_ids[1]
        skew = 3 * 60 * 60 * 1000
        late = replace(base, received_ms=base.received_ms + skew, http_date_ms=base.server_ms + skew,
                       scores=(base.scores[0], base.scores[0], *base.scores[2:]),
                       display_ranks=(1, 1, *base.display_ranks[2:]))
        early = replace(base, fetched_ms=base.fetched_ms + 300_000, server_ms=base.server_ms + 300_000,
                        received_ms=base.received_ms + 300_000)
        for item in (late, early):
            self.assertEqual(history.record(self.event, item), 'valid')
        with patch.object(totals, 'decode', wraps=totals.decode) as decode:
            latest = reader.latest(self.event)
        decode.assert_called_once()
        self.assertEqual((latest.stamp, latest.rows[player].rank, latest.rows[player].score),
                         (late.fetched_ms + skew, 1, late.scores[1]))
        frames = reader.read(self.event, players={player})
        self.assertEqual([(f.stamp, f.rows[player].rank) for f in frames],
                         [(early.fetched_ms, 2), (late.fetched_ms + skew, 1)])

    def test_latest_accepts_legacy_json_and_validates_selected_full_payload(self):
        import json
        import sqlite3

        from ournotes_bot.sources.moenotes_events import SourceError
        from ournotes_bot.sources import total_rankings as totals

        snapshot = replace(self.snapshot(), received_ms=int(self.now * 1000))
        self.assertEqual(self.history.record(self.event, snapshot), 'valid')
        with sqlite3.connect(self.history.path) as db:
            payload = json.loads(db.execute('SELECT payload FROM samples').fetchone()[0])
            del payload['player_details']
            db.execute('UPDATE samples SET payload=?', (json.dumps(payload),))
        with patch.object(totals, '_snapshot_text', wraps=totals._snapshot_text) as full_payload:
            self.assertEqual(self.history.latest(self.event).scores, snapshot.scores)
        self.assertEqual(full_payload.call_count, 2)  # Legacy layout plus selected full validation.
        with sqlite3.connect(self.history.path) as db:
            payload['player_details'] = [{'invalid_detail': 1}] * 100
            db.execute('UPDATE samples SET payload=?', (json.dumps(payload),))
        with self.assertRaisesRegex(SourceError, 'total_history_unavailable'):
            self.history.latest(self.event)

    def test_latest_wide_headers_do_not_parse_every_full_payload(self):
        import random
        import string

        from ournotes_bot.sources import total_rankings as totals

        history = totals.TotalRankingHistory(self.history.path, 'tracker', compressed=True, min_free_mb=0)
        rng = random.Random(204)
        for _ in range(24):
            self.now += 300
            names = tuple(''.join(rng.choices(string.ascii_letters, k=80)) for _ in range(100))
            snapshot = replace(self.snapshot(), player_names=names, received_ms=int(self.now * 1000))
            self.assertEqual(history.record(self.event, snapshot), 'valid')
        with (patch.object(totals, '_snapshot_text', wraps=totals._snapshot_text) as inflate,
              patch.object(totals, 'decode_json', wraps=totals.decode_json) as parse):
            latest = history.latest(self.event)
        inflate.assert_called_once()
        self.assertEqual(sum('"player_details":' in call.args[0] for call in parse.call_args_list), 1)
        self.assertEqual(latest.player_names, names)

    def test_history_writer_can_commit_during_decode_and_reader_retries_conflict(self):
        from concurrent.futures import ThreadPoolExecutor

        from ournotes_bot.sources import total_rankings as totals

        first = replace(self.snapshot(), received_ms=int(self.now * 1000))
        self.assertEqual(self.history.record(self.event, first), 'valid')
        self.now += 300
        second = replace(self.snapshot(), received_ms=int(self.now * 1000))
        self.assertEqual(self.history.record(self.event, second), 'valid')
        conflicting = replace(first, scores=(first.scores[0] + 1, *first.scores[1:]))
        decode = totals.decode
        commits = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            def write_during_decode(payload):
                if not commits:
                    commits.append(pool.submit(self.history.record, self.event, conflicting).result(timeout=3))
                return decode(payload)

            with (patch.object(totals, 'decode', side_effect=write_during_decode),
                  patch.object(totals, '_HISTORY_BATCH', 1)):
                view = self.history.read(self.event, (1,), max_points=3)
        self.assertEqual(commits, ['conflict'])
        self.assertEqual(view.total, 3)
        self.assertEqual([point.time_ms for point in view.points], [second.fetched_ms])
        self.assertTrue(view.points[0].break_before)

    def test_total_history_cooperates_with_entry_deadline(self):
        from ournotes_bot.sources import total_rankings as totals

        for _ in range(2):
            self.now += 300
            self.assertEqual(self.history.record(
                self.event, replace(self.snapshot(), received_ms=int(self.now * 1000))), 'valid')
        decode = totals.decode
        clock = [0]
        calls = []

        def advance_during_read(payload):
            calls.append(payload)
            if len(calls) == 2:  # The first decode belongs to latest().
                clock[0] = 12
            return decode(payload)

        with (patch.object(self.case.source, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(totals, 'decode', side_effect=advance_during_read)):
            answer = self.case.ask('id4 总榜')
        self.assertIsNotNone(answer.total)
        self.assertFalse(answer.total_history.points)
        self.assertIn('时间预算', answer.total_history.warning)
        self.assertEqual(len(calls), 2)

    def test_total_history_stops_when_query_gate_cancels(self):
        import asyncio
        import threading

        from ournotes_bot.application.replies import QueryGate
        from ournotes_bot.domain.query_cancellation import thread_cancel_event
        from ournotes_bot.sources import total_rankings as totals

        for _ in range(2):
            self.now += 300
            self.assertEqual(self.history.record(
                self.event, replace(self.snapshot(), received_ms=int(self.now * 1000))), 'valid')
        entered = threading.Event()
        signal_seen = []
        calls = []
        decode = totals.decode

        def pause_during_read(payload):
            calls.append(payload)
            if len(calls) == 2:
                entered.set()
                signal_seen.append(thread_cancel_event.get().wait(2))
            return decode(payload)

        async def run():
            gate = QueryGate(1, 0)
            query = asyncio.create_task(gate.run(self.case.ask, 'id4 总榜'))
            self.assertTrue(await asyncio.to_thread(entered.wait, 3))
            query.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await query
            self.assertEqual(gate._pending, 0)

        with patch.object(totals, 'decode', side_effect=pause_during_read):
            asyncio.run(run())
        self.assertEqual(signal_seen, [True])
        self.assertEqual(len(calls), 2)

    def test_total_history_budget_sort_and_gap_use_corrected_times(self):
        from ournotes_bot.sources import total_rankings as totals

        base = replace(self.snapshot(), received_ms=int(self.now * 1000))
        # Raw order is corrected, quarantined, base. Plot order starts with base.
        skew = 120_000
        later = replace(base, fetched_ms=base.fetched_ms - skew, server_ms=base.server_ms - skew,
                        received_ms=base.received_ms + 300_000, http_date_ms=base.server_ms + 300_000)
        bad = replace(base, fetched_ms=base.fetched_ms - 60_000, server_ms=base.server_ms - skew,
                      received_ms=base.received_ms + 150_000)
        self.assertEqual(self.history.record(self.event, later), 'valid')
        self.assertEqual(self.history.record(self.event, bad), 'clock_unknown')
        self.assertEqual(self.history.record(self.event, base), 'valid')
        self.now += 600
        final = replace(self.snapshot(), received_ms=int(self.now * 1000))
        self.assertEqual(self.history.record(self.event, final), 'valid')
        with patch.object(self.history, 'clock', return_value=final.fetched_ms / 1000):
            self.history.failure(self.event, 'offline')

        with patch.object(totals, 'decode', side_effect=AssertionError('budget decoded a payload')):
            over_budget = self.history.read(self.event, (100, 1), max_points=2)
        self.assertEqual(over_budget.total, 3)
        self.assertFalse(over_budget.points)
        self.assertIn('超出绘图预算', over_budget.warning)
        view = self.history.read(self.event, (100, 1), max_points=4)
        self.assertEqual(view.total, 4)
        self.assertEqual([point.time_ms for point in view.points],
                         [base.fetched_ms, base.fetched_ms + 300_000, final.fetched_ms])
        self.assertEqual([point.break_before for point in view.points], [False, True, True])
        self.assertEqual(view.points[1].scores, (base.score(100), base.score(1)))
        self.assertEqual(view.points[1].received_ms, later.received_ms)
        self.assertIn('冲突观测已排除', view.warning)
        self.assertIn('按 HTTP Date', view.warning)
        original_db = self.history.path.read_bytes()
        self.assertEqual(self.history.build_projection(), 4)
        self.assertEqual(self.history.path.read_bytes(), original_db)
        with patch.object(totals, 'decode', side_effect=AssertionError('valid projection decoded raw')):
            self.assertEqual(self.history.read(self.event, (100, 1), max_points=4), view)
            wrong_source = self.history.read(replace(self.event, source='open'), (100, 1))
        self.assertIn('暂不可用', wrong_source.warning)
        self.assertFalse(wrong_source.points)

    def test_projection_tracks_raw_conflict_and_ignores_stale_rows(self):
        import json
        import sqlite3

        from ournotes_bot.sources import total_rankings as totals

        first = replace(self.snapshot(), received_ms=int(self.now * 1000))
        self.assertEqual(self.history.record(self.event, first), 'valid')
        self.assertEqual(self.history.build_projection(), 1)
        conflict = replace(first, scores=(first.scores[0] + 1, *first.scores[1:]))
        self.assertEqual(self.history.record(self.event, conflict), 'conflict')
        self.now += 300
        second = replace(self.snapshot(), received_ms=int(self.now * 1000))
        self.assertEqual(self.history.record(self.event, second), 'valid')
        with patch.object(totals, 'decode', side_effect=AssertionError('record did not update projection')):
            view = self.history.read(self.event, (1,))
        self.assertEqual(view.total, 3)
        self.assertEqual([p.time_ms for p in view.points], [second.fetched_ms])
        self.assertTrue(view.points[0].break_before)

        self.now += 300
        older_writer_sample = replace(self.snapshot(), received_ms=int(self.now * 1000))
        with patch.object(self.history, '_update_projection', return_value=None):
            self.assertEqual(self.history.record(self.event, older_writer_sample), 'valid')
        with sqlite3.connect(self.history.projection_path) as db:
            db.execute("UPDATE score_points SET point='[]' WHERE stamp=?", (second.fetched_ms,))
        with patch.object(totals, 'decode', wraps=totals.decode) as decoded:
            view = self.history.read(self.event, (1,))
        self.assertEqual(decoded.call_count, 2)
        self.assertEqual([p.time_ms for p in view.points], [second.fetched_ms, older_writer_sample.fetched_ms])

        # A cached point cannot cover a corrupted original even at the same key.
        with sqlite3.connect(self.history.path) as db:
            payload = json.loads(db.execute('SELECT payload FROM samples WHERE stamp=?',
                                            (first.fetched_ms,)).fetchone()[0])
            payload['source'] = 'wrong'
            db.execute('UPDATE samples SET payload=? WHERE stamp=?',
                       (json.dumps(payload), first.fetched_ms))
        self.assertIn('暂不可用', self.history.read(self.event, (1,)).warning)

    def test_interrupted_projection_build_preserves_previous_cache(self):
        from ournotes_bot.sources import total_rankings as totals

        snapshot = replace(self.snapshot(), received_ms=int(self.now * 1000))
        self.assertEqual(self.history.record(self.event, snapshot), 'valid')
        self.assertEqual(self.history.build_projection(), 1)
        previous = self.history.projection_path.read_bytes()
        decode = totals.decode

        def change_raw(payload):
            self.history.failure(self.event, 'offline')
            return decode(payload)

        with patch.object(totals, 'decode', side_effect=change_raw):
            with self.assertRaisesRegex(ValueError, 'source changed'):
                self.history.build_projection()
        self.assertEqual(self.history.projection_path.read_bytes(), previous)


if __name__ == '__main__':
    unittest.main()
