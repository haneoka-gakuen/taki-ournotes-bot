"""Event PT is an independent, public Haneoka board, never challenge score."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from ournotes_bot.commands import resolve_command
from ournotes_bot.query.event_cutoff_query import parse_cutoff, execute_cutoff
from ournotes_bot.sources.haneoka.event_cutoffs import HaneokaEventCutoffRepository, decode_point_board, decode_event
from ournotes_bot.sources.moenotes_events import SourceError
from ournotes_bot.rendering.cutoff_html import build_cutoff

NOW = 1798524100000


def event_row(enabled=True):
    row = {'id':'10','startAtMs':NOW-10000,'endAtMs':NOW+1000000,'status':'nowOn',
           'challenges':[], 'totalRankingEnabled':True, 'pointRankingStatus':'collecting'}
    if enabled is not None:
        row['pointRankingEnabled'] = enabled
    return row


def frame(region):
    return {'region':region, 'eventId':'10','provider':'official','start':1,'end':100,
            'observedAtMs':NOW,'fetchedAtMs':NOW,'serverTimeMs':NOW,'stale':False,
            'rows':[{'rank':1, 'point':48_000_000,'score':123,'name':'A','profileId':'12345678901'},
                    {'rank':2, 'score':999,'name':'missing'},
                    {'rank':3, 'point':0,'score':333,'name':'zero'}]}


class EventPointRankingTests(unittest.TestCase):
    def test_pt_does_not_use_song_score_limit(self):
        from ournotes_bot.query.event_cutoff_query import CutoffAnswer
        from ournotes_bot.sources.cutoff_history import HistoryPoint, HistoryView

        event = decode_event(event_row(), 'jp')
        data = frame('jp')
        data['rows'][0]['point'] = 95_300_747
        board = decode_point_board(data, event)
        query = parse_cutoff('/查榜线 jp 积分榜 T1 T3')
        history = HistoryView((HistoryPoint(NOW, board.scores, NOW),))
        answer = CutoffAnswer(query, event, (board,), score_display_limit=1,
                              histories=((board.song.challenge_id, history),))
        self.assertIn('95300747 PT', answer.text)
        self.assertEqual(answer.table_cells(board, 1, {})[1], '95300747')
        self.assertEqual(answer.history_for(board), history)
        self.assertEqual(answer.comparable(board, 1), 95_300_747)
        sheet = build_cutoff(answer, assets={}, load=lambda *_: None, server_label='jp')
        self.assertFalse(sheet.model['boards'][0]['rows'][0]['abnormal'])

    def test_independent_point_parser(self):
        for region in ('jp','tw','en','kr'):
            req=parse_cutoff(f'/查榜线 {region} 积分榜 id10 T3')
            self.assertEqual((req.server,req.board_scope,req.event_id),(region,'points','10'))
            self.assertFalse(req.error)
            self.assertEqual(parse_cutoff(req.command_label()),req)
        self.assertEqual(parse_cutoff('/查榜线 总榜').board_scope,'total')
        self.assertEqual(parse_cutoff('/查榜线 单曲').board_scope,'song')
        self.assertEqual(parse_cutoff('/查榜线').board_scope,'all')
        self.assertTrue(parse_cutoff('/查榜线 积分榜 总榜').error)

    def test_point_not_score_and_identity(self):
        for region in ('jp','tw','en','kr'):
            e=decode_event(event_row(),region)
            b=decode_point_board(frame(region),e)
            self.assertEqual(b.scores,(48_000_000,None,0))
            self.assertEqual(b.player_names,('A',None,'zero'))
            self.assertEqual(b.game_region,region)
            for field,value in (('region','foreign'),('eventId','9'),('provider','other'),('start',2)):
                wrong=frame(region); wrong[field]=value
                with self.assertRaises(SourceError):decode_point_board(wrong,e)
            for bad in (True,-1,1.5,'100'):
                payload=frame(region); payload['rows'][0]['point']=bad
                self.assertIsNone(decode_point_board(payload,e).score(1))

    def test_additive_exact_pt_standalone_and_position_compatibility(self):
        event = decode_event(event_row(), 'jp')
        data = frame('jp')
        data['rows'] = [
            dict(rank=1, position=1, point=0, pointExact=None),
            dict(rank=1, position=2, point=0, pointExact='0'),
            dict(rank=3, position=3, point=0, pointExact='9007199254740993'),
            dict(rank=4, point=8),
        ]
        board = decode_point_board(data, event)
        self.assertEqual(board.scores, (None, 0, 9007199254740993, 8))
        self.assertEqual(board.display_ranks, (1, 1, 3, 4))
        self.assertEqual(board.value_states, ('null', 'value', 'value', 'value'))
        data['rows'][0]['pointExact'] = 'invalid'
        self.assertEqual(decode_point_board(data, event).value_states[0], 'invalid')
        data['rows'][1]['position'] = 1
        with self.assertRaises(SourceError):
            decode_point_board(data, event)

    def test_command_and_source_actual_route_all_four_regions(self):
        with tempfile.TemporaryDirectory() as cache:
            urls=[]
            def transport(url, _timeout):
                urls.append(url)
                region=url.split('/records/')[1].split('/')[0]
                if url.endswith('/current'):
                    payload={'region':region,'stale':False,'fetchedAtMs':NOW,'event':event_row()}
                elif url.endswith('/events/10/points/ranking'):
                    payload=frame(region)
                else:raise AssertionError(url)
                return json.dumps(payload).encode(), {}
            source=HaneokaEventCutoffRepository(Path(cache),transport=transport)
            repo=SimpleNamespace(event_cutoffs=source)
            for region in ('jp','tw','en','kr'):
                answer=execute_cutoff(parse_cutoff(f'/查榜线 {region} 积分榜 id10 T1 T3'),repo)
                self.assertFalse(answer.message)
                self.assertEqual(answer.boards[0].score(1),48_000_000)
                self.assertEqual(answer.score_display_limit, 50_000_000)
                self.assertIn('48000000 PT',answer.text)
                self.assertIn('0 PT',answer.text)
                self.assertNotIn('123 PT',answer.text)
                self.assertIsNone(answer.total)
                sheet=build_cutoff(answer,assets={},load=lambda *_:None,server_label=region)
                self.assertEqual(sheet.model['boards'][0]['title'],'活动积分榜')
                self.assertIsNone(sheet.model['boards'][0]['song'])
                if region == 'jp':
                    from io import BytesIO
                    from PIL import Image
                    from ournotes_bot.rendering.ranking_layout import render_sheet
                    from ournotes_bot.rendering.ranking_pillow import _board_head, measure
                    canvas = Mock()
                    _board_head(canvas, sheet.model, sheet.model['boards'][0], None, 0, 0, sheet.width)
                    title, scope = canvas.text.call_args_list[:2]
                    self.assertGreater(scope.args[0], title.args[0] + measure(title.args[2], title.args[3], True))
                    with Image.open(BytesIO(render_sheet(sheet))) as image:
                        self.assertGreater(image.width, 100)
            self.assertEqual(sum(url.endswith('/points/ranking') for url in urls),4)
            self.assertFalse(any(key.startswith('board:') for key in source._entries))
            default=execute_cutoff(parse_cutoff('/查榜线 jp 积分榜'),repo)
            self.assertEqual(default.request.mode,'discrete')
            self.assertEqual(default.ranks,(1,2,3,10,50,100))
            result=resolve_command('/查榜线 jp 积分榜 id10 T1 T3',repo)
            self.assertEqual(result.cutoff.request.board_scope,'points')

    def test_explicit_activity_never_uses_another_current_event(self):
        source=Mock()
        source.foreground.return_value=__import__('contextlib').nullcontext()
        newer=event_row(); newer['id']='11'
        source.event.return_value=decode_event(newer,'kr')
        requested=decode_event(event_row(),'kr')
        source.total_rankings.archive.event.return_value=requested
        source.point_board.return_value=decode_point_board(frame('kr'),requested)
        repo=SimpleNamespace(event_cutoffs=source)
        req=parse_cutoff('/查榜线 kr 积分榜 id10 T1')
        answer=execute_cutoff(req,repo)
        self.assertEqual(answer.event.event_id,'10')
        self.assertEqual(source.point_board.call_args.args[0],requested)
        source.point_board.reset_mock()
        source.total_rankings.archive.event.return_value=decode_event(newer,'kr')
        self.assertEqual(execute_cutoff(req,repo).message,'暂无活动积分榜')
        source.point_board.assert_not_called()

    def test_live_point_clock_and_freshness_contract(self):
        e=decode_event(event_row(),'jp')
        data=frame('jp')
        data['serverTimeMs']=NOW+600_000
        self.assertEqual(decode_point_board(data,e).score(1),48_000_000)
        for field,value in (('serverTimeMs',NOW+600_001),('stale',True),
                            ('serverTimeMs',NOW-1001),('fetchedAtMs',None),
                            ('serverTimeMs',None),('observedAtMs',None),
                            ('fetchedAtMs',NOW-1),('observedAtMs',NOW-10001)):
            bad=dict(data,**{field:value})
            with self.subTest(field=field,value=value), self.assertRaises(SourceError):
                decode_point_board(bad,e)

    def test_stale_active_command_does_not_render_old_current_values(self):
        with tempfile.TemporaryDirectory() as cache:
            row=dict(event_row(),endAtMs=NOW+7_200_000)
            old=dict(frame('jp'),serverTimeMs=NOW+3_600_000,stale=True)
            def transport(url, _timeout):
                payload=({'region':'jp','stale':False,'fetchedAtMs':NOW,'event':row}
                         if url.endswith('/current') else old)
                return json.dumps(payload).encode(), {}
            source=HaneokaEventCutoffRepository(Path(cache),transport=transport)
            answer=execute_cutoff(parse_cutoff('/查榜线 jp 积分榜 T1'),SimpleNamespace(event_cutoffs=source))
            self.assertEqual(answer.message,'暂无活动积分榜')
            self.assertFalse(answer.boards)
            self.assertEqual(answer.status,'stale')

    def test_archived_last_observed_sample_and_explicit_status(self):
        row=dict(event_row(),status='result',pointRankingStatus='archived',endAtMs=NOW+1)
        e=decode_event(row,'jp')
        old=dict(frame('jp'),serverTimeMs=NOW+1_000_000,stale=True)
        self.assertEqual(decode_point_board(old,e).score(1),48_000_000)
        finalizing=decode_event(dict(row,pointRankingStatus='finalizing'),'jp')
        self.assertEqual(decode_point_board(dict(frame('jp'),serverTimeMs=NOW+2),finalizing).score(1),48_000_000)
        with self.assertRaises(SourceError):decode_point_board(old,finalizing)
        for status in ('upcoming','pending','missed','disabled','unknown',None):
            source=Mock()
            source.foreground.return_value=__import__('contextlib').nullcontext()
            source.event.return_value=decode_event(dict(row,pointRankingStatus=status),'jp')
            answer=execute_cutoff(parse_cutoff('/查榜线 jp 积分榜'),SimpleNamespace(event_cutoffs=source))
            self.assertEqual(answer.message,'暂无活动积分榜')
            source.point_board.assert_not_called()

    def test_older_or_missing_capability_does_not_read_points(self):
        for enabled in (False,None):
            source=Mock()
            source.foreground.return_value=__import__('contextlib').nullcontext()
            source.event.return_value=decode_event(event_row(enabled),'jp')
            answer=execute_cutoff(parse_cutoff('/查榜线 jp 积分榜'),SimpleNamespace(event_cutoffs=source))
            self.assertEqual(answer.message,'暂无活动积分榜')
            source.point_board.assert_not_called()

class CombinedPointsTests(unittest.TestCase):
    def setUp(self):
        import time
        from contextlib import nullcontext
        from ournotes_bot.sources.haneoka.public_queries import PublicQueries
        from ournotes_bot.sources.moenotes_events import BoardSnapshot

        self.now = NOW
        self.calls = []
        self.missing = set()
        self.swap = False
        event = event_row()
        event.update(totalRankingEnabled=False, challenges=[
            dict(id='123', musicId='456', enabled=True, status='collecting')])
        self.current = decode_event(event, 'jp', 'official')
        song = BoardSnapshot(self.current.songs[0], tuple(range(100, 0, -1)),
                             observed_ms=NOW, fetched_ms=NOW, server_ms=NOW, source='haneoka',
                             game_region='jp', provider='official', freshness='fresh', status='正常')
        self.source = SimpleNamespace(source='haneoka', foreground=nullcontext, history=None,
                                      monotonic=time.monotonic, deadline=lambda: time.monotonic()+12,
                                      event=lambda *a: self.current, boards=Mock(return_value=(song,)))
        self.repo = SimpleNamespace(event_cutoffs=self.source,
                                    public_queries=PublicQueries(fetch=self.fetch, clock=self.clock))

    def clock(self):
        return (self.now + 1000)/1000

    def fetch(self, url, limit, timeout):
        from urllib.parse import parse_qs, urlsplit

        uri = urlsplit(url)
        args = parse_qs(uri.query)
        self.calls.append(uri.path)
        page = dict(frame('jp'), observedAtMs=self.now, fetchedAtMs=self.now, serverTimeMs=self.now,
                    maxRank=10000)

        def row(p):
            idx = 3-p if self.swap and p <= 2 else p
            return dict(point=20000-p+(self.now-NOW)//1000, rank=p, name=f'玩家{idx}',
                        profileId=str(8000000000+idx))

        if uri.path.endswith('/points/ranking'):
            first = int(args['start'][0])
            if first in self.missing:
                return 503, b'{}', {}
            page.update(start=first, end=first+99, rows=[row(i) for i in range(first, first+100)])
        elif uri.path.endswith('/points/search'):
            page.update(profileId=args['profileId'][0], searchedTo=100, row=row(1))
        else:
            self.assertTrue(uri.path.endswith('/points/timeline'))
            page = dict(samples=[], nextBefore=None)
        return 200, json.dumps(page).encode(), {}

    def test_additive_exact_pt_live_adapter_and_command(self):
        client = self.repo.public_queries
        serve = client.fetch
        def new_dto(url, limit, timeout):
            status, body, headers = serve(url, limit, timeout)
            data = json.loads(body)
            if '/points/ranking?' in url:
                data['rows'][0].update(position=1, point=0, pointExact=None)
                data['rows'][1].update(position=2, rank=1, point=0, pointExact='0')
                data['rows'][2].update(position=3, point=0, pointExact='9007199254740993')
            if '/points/search?' in url:
                data['row'].update(position=2, rank=1, point=0, pointExact='0')
            return status, json.dumps(data).encode(), headers
        client.fetch = new_dto
        rows = client.event_point_page(self.current, 1, self.source.deadline())
        self.assertEqual([(r.position,r.rank,r.value) for r in rows[:3]],
                         [(1,1,None),(2,1,0),(3,3,9007199254740993)])
        player = client.event_point_player(self.current, '8000000001', self.source.deadline())
        self.assertIsNone(player.position)
        self.assertEqual((player.rank,player.value),(1,0))
        result = resolve_command('/查榜线 PT 多档 T1 T2 T3', self.repo).cutoff
        self.assertEqual([line.score for line in result.point_board.lines], [None,0,9007199254740993])

    def test_additive_exact_pt_bad_position_fails_closed(self):
        from ournotes_bot.domain.public_queries import PublicQueryError
        client = self.repo.public_queries
        serve = client.fetch
        for change in ({'position':2},{'position':True},{'pointExact':False},{'pointExact':'invalid'}):
            def malformed(url, limit, timeout):
                status, body, headers = serve(url, limit, timeout)
                data = json.loads(body)
                data['rows'][0].update(change)
                return status,json.dumps(data).encode(),headers
            client.cache.clear()
            client.fetch = malformed
            with self.subTest(change=change), self.assertRaises(PublicQueryError):
                client.event_point_page(self.current, 1, self.source.deadline())

    def test_refresh_expired_pt_page_even_within_local_cache_lifetime(self):
        client = self.repo.public_queries
        self.now += 600_000
        start = self.now

        def serve(url, limit, timeout):
            status, body, headers = self.fetch(url, limit, timeout)
            page = json.loads(body)
            if self.now == start:
                page.update(observedAtMs=start-590_000, fetchedAtMs=start-590_000)
            return status, json.dumps(page).encode(), headers

        client.fetch = serve
        def current():
            return client.event_point_page(self.current, 1, self.source.deadline())[0].observed_ms

        self.assertEqual(current(), start-590_000)
        self.now += 5000
        self.assertEqual(current(), start-590_000)
        self.now += 10000
        self.assertEqual(current(), self.now)
        self.assertEqual(len(self.calls), 2)

    def test_slow_points_do_not_hold_up_song_requests(self):
        from threading import Event

        songs_started = Event()

        def points(url, limit, timeout):
            if not songs_started.wait(0.5):
                return 503, b'{}', {}
            return self.fetch(url, limit, timeout)

        def songs(*args):
            songs_started.set()
            return self.source.boards.return_value

        self.repo.public_queries.fetch = points
        self.source.boards.side_effect = songs
        answer = resolve_command('/查榜线', self.repo).cutoff
        self.assertEqual(answer.boards[0].score(1), 100)
        self.assertIsNotNone(answer.point_board)
        self.assertEqual(answer.point_board.lines[-1].score, 10000)

    def test_pt_first_song_unchanged_and_explicit_scopes(self):
        from ournotes_bot.application.replies import prepare_reply
        from ournotes_bot.rendering.cutoff_html import cutoff_sheets

        for args in ('', ' T10', ' 1-20'):
            answer = resolve_command('/查榜线'+args, self.repo).cutoff
            sheets = tuple(cutoff_sheets(answer, assets={}, load=lambda *_: None, server_label='日服'))
            self.assertEqual(len(sheets), 2)
            self.assertFalse(sheets[1].model.get('eventPoints'))
            self.assertNotIn('·', answer.text)
            if not args:
                self.assertEqual([r.position for r in answer.point_board.lines],
                                 [1, 2, 3, 10, 100, 1000, 5000, 10000])
                self.assertEqual(sheets[0].template, 'point-lines')
            else:
                self.assertTrue(sheets[0].model['eventPoints'])
        with unittest.mock.patch('ournotes_bot.application.replies.html_sheet.enabled', return_value=False):
            reply = prepare_reply('/查榜线', self.repo, None)
            self.assertEqual(len(reply.pages), 2)
            self.assertTrue(all(p.image for p in reply.pages))
        self.source.boards.reset_mock()
        for arg in ('pT', 'PT榜', '积分榜', 'T5000'):
            self.assertIsNotNone(resolve_command('/查榜线 '+arg, self.repo).cutoff.point_board)
        self.source.boards.assert_not_called()
        self.calls.clear()
        self.assertIsNone(resolve_command('/查榜线 歌榜', self.repo).cutoff.point_board)
        self.assertFalse(self.calls)

    def test_single_pt_rank_reuses_connections_until_history_is_complete(self):
        from ournotes_bot.sources.haneoka import transport

        scopes = []

        def capture(url, limit, timeout):
            scopes.append(getattr(transport._connections, 'scope', None))
            return self.fetch(url, limit, timeout)

        self.repo.public_queries.fetch = capture
        resolve_command('/查榜线 PT 单档 T10000', self.repo)
        self.assertEqual(len(scopes), 2)
        self.assertIsNotNone(scopes[0])
        self.assertIs(scopes[0], scopes[1])
        self.assertIsNone(getattr(transport._connections, 'scope', None))

    def test_slow_first_pt_page_does_not_block_independent_windows(self):
        from threading import Event

        later_page = Event()

        def delayed(url, limit, timeout):
            if url.endswith('/points/ranking?start=4901'):
                later_page.set()
            if url.endswith('/points/ranking?start=1') and not later_page.wait(1):
                return 503, b'{}', {}
            return self.fetch(url, limit, timeout)

        self.repo.public_queries.fetch = delayed
        answer = resolve_command('/查榜线 PT', self.repo).cutoff
        self.assertEqual([row.ap for row in answer.point_board.rows],
                         [19999, 19998, 19997, 19990, 19900, 19000, 15000, 10000])
        self.assertEqual(sum(path.endswith('/points/ranking') for path in self.calls), 4)

    def test_pt_overview_does_not_serialize_all_history_behind_one_late_window(self):
        from threading import Event

        history_started = Event()
        self.missing.update((1, 4901, 9901))
        self.point_history({1: [(-60000, 18000), (-120000, 17000)]})
        serve = self.repo.public_queries.fetch

        def delayed(url, limit, timeout):
            if url.endswith('/points/ranking?start=901') and not history_started.wait(1):
                raise TimeoutError()
            if url.endswith('/points/timeline?rank=1'):
                history_started.set()
            return serve(url, limit, timeout)

        self.repo.public_queries.fetch = delayed
        answer = resolve_command('/查榜线 PT', self.repo).cutoff
        self.assertEqual(answer.status, 'partial')
        lines = {line.position: line for line in answer.point_board.lines}
        self.assertEqual(lines[1000].score, 19000)
        self.assertEqual(lines[1].samples, ((NOW-120000, 17000), (NOW-60000, 18000)))
        self.assertEqual((lines[1].score, lines[1].observed, lines[1].forecast), (None, None, None))

    def test_empty_window_or_missing_score_never_masks_newer_pt_history(self):
        self.point_history({1: [(-30000, 2000), (-60000, 0)]})
        client = self.repo.public_queries
        serve = client.fetch

        def missing_score(url, limit, timeout):
            status, body, headers = serve(url, limit, timeout)
            if '/points/ranking?' in url:
                page = json.loads(body)
                page.update(observedAtMs=NOW-120000, fetchedAtMs=NOW-120000,
                            rows=[] if empty else [dict(page['rows'][0], point=None)])
                body = json.dumps(page).encode()
            return status, body, headers

        client.fetch = missing_score
        for empty in (False, True):
            for suffix in ('', ' 单档 T1', ' 多档 T1 T2', ' 多档 T1 T1000'):
                with self.subTest(empty=empty, suffix=suffix):
                    client.cache.clear()
                    answer = resolve_command('/查榜线 PT' + suffix, self.repo).cutoff
                    self.assertEqual(answer.status, 'partial')
                    first = answer.point_board.lines[0]
                    self.assertEqual(first.samples, ((NOW-60000, 0), (NOW-30000, 2000)))
                    self.assertEqual((first.score, first.observed, first.forecast), (None, None, None))
                    self.assertIn('历史观测', answer.text)

    def test_pt_unbound_experiment_does_not_block_public_history(self):
        from threading import Event

        self.repo.point_experiment = SimpleNamespace(history=lambda event, through: {})
        self.point_history({1: [(-60000, 19000), (-120000, 18000)]})
        client = self.repo.public_queries
        serve = client.fetch
        history_started = Event()

        def delayed(url, limit, timeout):
            if 'start=901' in url and not history_started.wait(1):
                raise TimeoutError()
            if '/timeline?' in url:
                history_started.set()
            return serve(url, limit, timeout)

        client.fetch = delayed
        answer = resolve_command('/查榜线 PT 多档 T1 T1000', self.repo).cutoff
        self.assertEqual([line.score for line in answer.point_board.lines], [19999, 19000])
        self.assertEqual(len(answer.point_board.lines[0].samples), 3)

    def test_slow_but_usable_pt_window_and_timeline_have_time_to_arrive(self):
        import time

        self.point_history({1: [(-60000, 19000), (-120000, 18000)]})
        client = self.repo.public_queries
        serve = client.fetch

        def delayed(url, limit, timeout):
            if timeout < 4.2 or (current != ('/points/ranking?' in url)):
                raise TimeoutError()
            return serve(url, limit, timeout)

        client.fetch = delayed
        for current in (True, False):
            self.source.deadline = lambda: time.monotonic() + (5 if current else 12)
            for suffix in ('', ' 单档 T1', ' 多档 T1 T2', ' 多档 T1 T1000'):
                with self.subTest(current=current, suffix=suffix):
                    client.cache.clear()
                    answer = resolve_command('/查榜线 PT' + suffix, self.repo).cutoff
                    self.assertIsNotNone(answer.point_board)
                    line = answer.point_board.lines[0]
                    self.assertEqual(line.score, 19999 if current else None)
                    self.assertEqual(len(line.samples), 1 if current else 2)

    def test_slow_middle_pt_pages_get_a_usable_window_on_short_overviews(self):
        import time

        self.source.deadline = lambda: time.monotonic() + 5
        client = self.repo.public_queries
        for first in (901, 4901):
            def delayed(url, limit, timeout):
                if not url.endswith(f'/points/ranking?start={first}') or timeout < 4.2:
                    raise TimeoutError()
                return self.fetch(url, limit, timeout)

            client.cache.clear()
            client.fetch = delayed
            with self.subTest(first=first):
                answer = resolve_command('/查榜线 PT', self.repo).cutoff
                self.assertIsNotNone(answer.point_board)
                line, = (r for r in answer.point_board.lines if r.score is not None)
                self.assertEqual(line.position, first + 99)

    def test_pt_batch_bounds_blocked_pages_and_history_without_retrying(self):
        from urllib.parse import urlsplit

        calls = {}
        self.point_history({1000: [(-60000, 16000), (-120000, 15000)]})
        serve = self.repo.public_queries.fetch

        def delayed(url, limit, timeout):
            key = urlsplit(url).query
            calls.setdefault(key, []).append(timeout)
            if 'start=' in key or key in ('rank=1', 'rank=2'):
                raise TimeoutError()
            return serve(url, limit, timeout)

        self.repo.public_queries.fetch = delayed
        for label, ranks in (('PT', (1, 2, 3, 10, 100, 1000, 5000, 10000)),
                             ('PT 多档 T100 T1000', (100, 1000))):
            with self.subTest(label=label):
                calls.clear()
                self.repo.public_queries.cache.clear()
                answer = resolve_command('/查榜线 ' + label, self.repo).cutoff
                self.assertEqual(answer.status, 'partial')
                self.assertEqual(tuple(line.position for line in answer.point_board.lines), ranks)
                self.assertTrue(all(line.score is None for line in answer.point_board.lines))
                self.assertEqual(len(next(line for line in answer.point_board.lines if line.position == 1000).samples), 2)
                self.assertEqual(set(calls), {f'rank={p}' for p in ranks}
                                 | {f'start={(p-1)//100*100+1}' for p in ranks})
                for key, times in calls.items():
                    self.assertEqual(len(times), 1)
                    self.assertLessEqual(times[0], 12 if key.startswith('start=') else 8)
                if len(ranks) == 8:
                    for rank in (1, 2):
                        self.assertLessEqual(calls[f'rank={rank}'][0], 6)

    def test_current_only_pt_and_short_replies_keep_the_original_budget(self):
        import time
        from ournotes_bot.domain.query_policy import CURRENT_CONTENT_DEADLINE

        times = []
        def fetch(url, limit, timeout):
            if '/points/ranking?' in url:
                times.append(timeout)
            return self.fetch(url, limit, timeout)

        self.repo.public_queries.fetch = fetch
        for query in ('T100', '90-110'):
            with self.subTest(query=query):
                self.repo.public_queries.cache.clear()
                times.clear()
                resolve_command('/查榜线 PT ' + query, self.repo)
                self.assertTrue(times)
                self.assertGreater(min(times), 10)
        self.repo.public_queries.cache.clear()
        times.clear()
        token = CURRENT_CONTENT_DEADLINE.set(time.monotonic() + 1.5)
        try:
            answer = resolve_command('/查榜线 PT', self.repo).cutoff
        finally:
            CURRENT_CONTENT_DEADLINE.reset(token)
        self.assertEqual(answer.point_board.lines[0].score, 19999)
        self.assertTrue(0 < max(times) <= .75)

    def test_pt_single_window_can_still_read_history_if_the_page_times_out(self):
        from threading import Event

        self.point_history({1: [(-60000, 19000), (-120000, 18000)]})
        serve = self.repo.public_queries.fetch
        history_started = Event()

        def delayed(url, limit, timeout):
            if '/points/ranking?' in url:
                self.assertTrue(history_started.wait(1))
                raise TimeoutError()
            history_started.set()
            return serve(url, limit, timeout)

        self.repo.public_queries.fetch = delayed
        for query in ('单档 T1', '多档 T1 T2'):
            with self.subTest(query=query):
                self.repo.public_queries.cache.clear()
                history_started.clear()
                answer = resolve_command('/查榜线 PT ' + query, self.repo).cutoff
                self.assertEqual(answer.status, 'partial')
                self.assertIsNone(answer.point_board.lines[0].score)
                self.assertEqual(len(answer.point_board.lines[0].samples), 2)

    def test_pt_single_keeps_newer_page_when_older_transfer_fails_only(self):
        import time

        self.point_history({})
        self.missing.add(1)
        calls = []

        def fetch(url, limit, timeout):
            if '/timeline?' not in url:
                return self.fetch(url, limit, timeout)
            calls.append(url)
            if 'before=' in url:
                if failure == 'timeout':
                    time.sleep(timeout)
                    raise TimeoutError()
                return failure, b'{}', {}
            samples = [dict(atMs=NOW-offset, score=score) for offset, score in ((30000, 2000), (60000, 0))]
            return 200, json.dumps(dict(samples=samples, nextBefore=NOW-60000)).encode(), {}

        self.repo.public_queries.fetch = fetch
        for failure in (503, 200, 'timeout'):
            with self.subTest(failure=failure):
                calls.clear()
                self.source.deadline = lambda: time.monotonic() + .8
                self.repo.public_queries.cache.clear()
                answer = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff
                self.assertEqual(len(calls), 2)
                if failure != 200:
                    self.assertEqual(answer.status, 'partial')
                    self.assertEqual(answer.point_board.lines[0].samples, ((NOW-60000, 0), (NOW-30000, 2000)))
                else:
                    self.assertEqual(answer.status, 'data_unavailable')

    def test_pt_empty_experiment_samples_do_not_suppress_public_history(self):
        self.point_history({1: [(-60000, 18000), (-120000, 15000)]})
        from ournotes_bot.domain.point_lines import RecordedPoints
        self.repo.point_experiment = SimpleNamespace(history=lambda *_: {1: RecordedPoints({NOW-30000: None}, {})})
        answer = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff
        self.assertEqual(answer.point_board.lines[0].score, 19999)
        samples = dict(answer.point_board.lines[0].samples)
        self.assertEqual(samples.get(NOW-60000), 18000)
        self.assertEqual(samples.get(NOW-120000), 15000)

    def test_pt_fourth_window_still_gets_a_turn_after_three_stalled_transfers(self):
        import time

        def fetch(url, limit, timeout):
            if '/points/ranking?' in url:
                if 'start=9901' not in url:
                    time.sleep(timeout)
                    raise TimeoutError()
                if timeout < .075:
                    raise TimeoutError()
            return self.fetch(url, limit, timeout)

        self.source.deadline = lambda: time.monotonic() + 1.2
        self.repo.public_queries.fetch = fetch
        answer = resolve_command('/查榜线 PT', self.repo).cutoff
        self.assertEqual(answer.status, 'partial')
        self.assertEqual(answer.point_board.lines[-1].score, 10000)

    def test_expired_pt_history_cache_cannot_starve_other_ranks(self):
        self._check_expired_history(61_000)

    def test_pt_history_cache_expiring_while_fetching_current_pages(self):
        self._check_expired_history(59_000)

    def _check_expired_history(self, initial_age):
        import time
        from threading import Lock
        from ournotes_bot.query.ranking_positions import PT_POSITIONS

        self.point_history({p: [(-90000, 100), (-120000, 0)] for p in PT_POSITIONS})
        client = self.repo.public_queries
        self.now -= 61000
        for p in PT_POSITIONS:
            list(client.event_point_timeline(self.current, p, self.source.deadline()))
        self.now += initial_age
        serve = client.fetch
        blocked, lock = set(), Lock()

        def fetch(url, limit, timeout):
            if '/points/ranking?' in url:
                self.now = NOW
                return 503, b'{}', {}
            with lock:
                stall = len(blocked) < 2
                if stall:
                    blocked.add(int(url.partition('rank=')[2]))
            if stall:
                time.sleep(timeout)
                raise TimeoutError()
            return serve(url, limit, timeout)

        self.source.deadline = lambda: time.monotonic() + 1.2
        client.fetch = fetch
        answer = resolve_command('/查榜线 PT', self.repo).cutoff
        self.assertEqual(answer.status, 'partial')
        self.assertEqual({l.position for l in answer.point_board.lines if l.samples}, set(PT_POSITIONS) - blocked)

    def test_expiring_last_rank_must_not_jump_ahead_of_the_first_history(self):
        self.point_history({1: [(-3600000, 17999)], 10000: 429})
        self.missing.add(9901)
        client = self.repo.public_queries
        serve = client.fetch
        self.now = NOW - 60_050
        client.fetch = lambda *_: (200, b'{"samples":[], "nextBefore":null}', {})
        list(client.event_point_timeline(self.current, 10000, self.source.deadline()))
        self.now = NOW - 100

        def fetch(url, limit, timeout):
            if '/points/ranking?' in url:
                self.now = NOW
            return serve(url, limit, timeout)

        client.fetch = fetch
        result = resolve_command('/查榜线 PT 时速表', self.repo).watch
        self.assertEqual(result.status, 'partial')
        self.assertIn('+2,000', result.text)

    def test_pt_rate_limit_stops_queued_pages_and_optional_history(self):
        def limited(url, limit, timeout):
            self.calls.append(url)
            return 429, b'{}', {'retry-after': '30'}

        self.repo.public_queries.fetch = limited
        answer = resolve_command('/查榜线 PT', self.repo).cutoff
        self.assertEqual(answer.status, 'rate_limited')
        self.assertLessEqual(len(self.calls), 3)
        self.assertTrue(all('/points/ranking' in url for url in self.calls))

    def test_expired_pt_windows_keep_history_without_reviving_current_scores(self):
        from urllib.parse import parse_qs, urlsplit

        self.now += 920_000

        def expired(url, limit, timeout):
            if '/points/timeline' in url:
                rank = int(parse_qs(urlsplit(url).query)['rank'][0])
                samples = [dict(atMs=NOW+t, score=10000-rank) for t in (1000, 0)]
                return 200, json.dumps(dict(samples=samples, nextBefore=None)).encode(), {}
            status, body, headers = self.fetch(url, limit, timeout)
            page = dict(json.loads(body), observedAtMs=NOW, fetchedAtMs=NOW)
            return status, json.dumps(page).encode(), headers

        self.repo.public_queries.fetch = expired
        answer = resolve_command('/查榜线', self.repo).cutoff
        self.assertEqual(answer.status, 'partial')
        self.assertTrue(answer.boards)
        self.assertIsNotNone(answer.point_board)
        self.assertEqual(len(answer.point_board.lines), 8)
        for line in answer.point_board.lines:
            self.assertEqual((line.score, line.observed, line.forecast), (None, None, None))
            self.assertEqual(len(line.samples), 2)

    def test_one_historical_point_without_current_pt_does_not_send_a_blank_chart(self):
        self.missing.add(9901)
        self.repo.public_queries.event_point_timeline = Mock(return_value=((NOW-1000, 103),))
        answer = resolve_command('/查榜线 PT 单档 T10000', self.repo).cutoff
        self.assertIsNone(answer.point_board)
        self.assertEqual(answer.status, 'data_unavailable')

    def test_waiter_can_retry_after_the_first_pt_read_spends_its_own_deadline(self):
        from concurrent.futures import ThreadPoolExecutor, wait
        from threading import Event
        from unittest.mock import patch
        from ournotes_bot.domain.public_queries import PublicQueryError

        client = self.repo.public_queries
        clock = [10.0]
        started, waiting = Event(), Event()

        def fetch(url, limit, timeout):
            if not started.is_set():
                started.set()
                self.assertTrue(waiting.wait(2))
                clock[0] += 1
                raise TimeoutError()
            return self.fetch(url, limit, timeout)

        def joined(*args, **kwargs):
            waiting.set()
            return wait(*args, **kwargs)

        client.fetch = fetch
        with patch('ournotes_bot.sources.haneoka.public_queries.wait', joined), \
                patch('time.monotonic', lambda: clock[0]), ThreadPoolExecutor(1) as pool:
            first = pool.submit(client.event_point_page, self.current, 1, 11)
            self.assertTrue(started.wait(2))
            page = client.event_point_page(self.current, 1, 22)
            with self.assertRaises(PublicQueryError):
                first.result()
        self.assertEqual(page[0].value, 19999)

    def test_missing_pt_window_preserves_song_and_does_not_issue_predictions(self):
        self.missing.add(4901)
        answer = resolve_command('/查榜线', self.repo).cutoff
        self.assertEqual(answer.status, 'partial')
        self.assertTrue(answer.boards)
        self.assertIsNone(answer.point_board.lines[-2].score)
        self.assertIsNone(answer.point_board.lines[-2].forecast)
        self.assertEqual(answer.point_board.lines[-1].score, 10000)
        self.assertNotIn('503', answer.text)

    def point_history(self, samples):
        from dataclasses import replace
        from urllib.parse import parse_qs, urlsplit

        self.current = replace(self.current, start_ms=NOW-7200000, end_ms=NOW+7200000)

        def serve(url, limit, timeout):
            if '/points/timeline?' not in url:
                return self.fetch(url, limit, timeout)
            rank = int(parse_qs(urlsplit(url).query)['rank'][0])
            rows = samples.get(rank, ())
            if rows == 429:
                return 429, b'{}', {'retry-after': '30'}
            data = [dict(atMs=NOW+offset, score=value) for offset, value in rows]
            return 200, json.dumps(dict(samples=data, nextBefore=None)).encode(), {}

        self.repo.public_queries.fetch = serve

    def test_point_changes_preserve_each_ranks_own_intervals(self):
        self.missing.add(901)
        self.point_history({100: [(-600000, 17900), (-1200000, 15900)],
                            1000: [(-598000, 16400), (-1198000, 15400)]})
        answer = resolve_command('/查榜线 PT 分速表', self.repo).watch
        self.assertEqual(answer.status, 'success')
        block, = answer.sections[0].measurement.blocks
        self.assertEqual([r[1:3] for r in block.rows], [('+2,000', '—'), ('—', '+1,000'), ('+2,000', '—')])
        self.assertEqual(len({r[0] for r in block.rows}), 3)

    def test_pt_history_keeps_earlier_results_when_next_event_is_limited(self):
        from dataclasses import replace

        previous = replace(self.current, event_id='9', start_ms=NOW-86400000,
                           end_ms=NOW-7200000, point_ranking_status='archived')
        self.source.player_observations = SimpleNamespace(events=lambda *a: (previous,))
        self.source.clock = self.clock

        def serve(url, limit, timeout):
            if '/events/9/' in url:
                return 429, b'{}', {'retry-after': '30'}
            return self.fetch(url, limit, timeout)

        self.repo.public_queries.fetch = serve
        for action, score in (('人数 历史', '10,000'), ('查岗 8000000001 历史', '19,999')):
            with self.subTest(action=action):
                answer = resolve_command('/查榜线 PT '+action, self.repo).watch
                self.assertEqual(answer.status, 'partial', answer.text)
                self.assertIn(score, answer.text)

    def test_partial_pt_limit_distinguishes_missing_day_from_invalid_day(self):
        from dataclasses import replace

        self.missing.update((1, 901, 4901, 9901))
        self.point_history({1: [(-86400000, 1000)], 10000: 429})
        self.current = replace(self.current, start_ms=NOW-2*86400000)
        for day, status in ((3, 'rate_limited'), (4, 'invalid_arguments')):
            answer = resolve_command(f'/查榜线 PT 分速表 第{day}天', self.repo).watch
            self.assertEqual(answer.status, status, answer.text)

    def test_pt_page_limit_allows_cached_history_without_new_transfers(self):
        self.point_history({1: [(-3600000, 17999)]})
        client = self.repo.public_queries
        list(client.event_point_timeline(self.current, 1, self.source.deadline()))
        calls = []

        def serve(url, limit, timeout):
            calls.append(url)
            if 'start=9901' in url:
                return 429, b'{}', {'retry-after': '30'}
            return self.fetch(url, limit, timeout)

        client.fetch = serve
        answer = resolve_command('/查榜线 PT 时速表', self.repo).watch
        self.assertEqual(answer.status, 'partial', answer.text)
        self.assertIn('+2,000', answer.text)
        self.assertFalse(any('/timeline?' in url for url in calls))

    def test_optional_pt_rate_limit_keeps_measured_rates(self):
        self.missing.add(9901)
        self.point_history({1: [(-3600000, 17999)], 10000: 429})
        result = resolve_command('/查榜线 PT 时速表', self.repo).watch
        self.assertIn('+2,000', result.text)
        self.assertNotIn('查询条件', result.text)

    def test_pt_rate_limit_cannot_overtake_the_first_history_admission(self):
        import threading
        import time
        from unittest.mock import patch
        from ournotes_bot.sources.haneoka import event_points

        self.missing.add(9901)
        self.point_history({1: [(-3600000, 17999)], 10000: 429})
        client = self.repo.public_queries
        timeline, serve = event_points.timeline_page, client.fetch
        second = threading.Event()

        def delayed(client, event, position, *args, **kwargs):
            if position == 1:
                # Another worker can wake first after the current pages finish.
                time.sleep(.12)
            return timeline(client, event, position, *args, **kwargs)

        def measure(url, limit, timeout):
            if url.endswith('timeline?rank=1'):
                self.assertTrue(second.wait(1), 'T2 must be able to start while T1 is in flight')
            if url.endswith('timeline?rank=2'):
                second.set()
            return serve(url, limit, timeout)

        client.fetch = measure
        with patch.object(event_points, 'timeline_page', delayed):
            result = resolve_command('/查榜线 PT 时速表', self.repo).watch
        self.assertEqual(result.status, 'partial')
        self.assertIn('+2,000', result.text)

    def test_rate_limit_without_a_measurable_interval_reports_the_source(self):
        self.repo.public_queries.fetch = lambda *a: (429, b'{}', {'retry-after': '30'})
        for mode in ('时速表', '分速表'):
            result = resolve_command('/查榜线 PT '+mode, self.repo).watch
            self.assertEqual(result.status, 'rate_limited')

    def test_future_pt_cannot_displace_the_other_ranks_hour(self):
        self.missing.add(9901)
        self.point_history({1: [(-3600000, 17999)], 10000: [(3600000, 19000), (0, 10000), (-3600000, 8200)]})
        answer = resolve_command('/查榜线 PT 时速表', self.repo).watch
        self.assertIn('+2,000', answer.text)
        self.assertIn('+1,800', answer.text)
        board = resolve_command('/查榜线 PT', self.repo).cutoff.point_board
        self.assertEqual(board.lines[-1].samples, ((NOW-3600000, 8200), (NOW, 10000)))
        self.assertIsNone(board.lines[-1].score)

    def test_history_only_pt_text_preserves_time_and_zero_when_drawing_fails(self):
        from unittest.mock import patch
        from ournotes_bot.application.replies import prepare_reply

        self.missing.update((1, 901, 4901, 9901))
        self.point_history({1: [(-900000, 15100), (-1200000, 9000)],
                            10000: [(-960000, 0), (-1200000, 0)]})
        with patch('ournotes_bot.application.replies.html_sheet.enabled', return_value=True), \
             patch('ournotes_bot.application.replies._capture_ranking', side_effect=ValueError):
            reply = prepare_reply('/查榜线 PT', self.repo, None)
        self.assertIsNone(reply.image)
        self.assertRegex(reply.text, 'T1　—.*历史.*14:46:40.*15,100 PT')
        self.assertRegex(reply.text, 'T10000　—.*历史.*14:45:40.*0 PT')
        self.assertNotIn('预计终榜', reply.text)

    def test_pt_history_leaves_room_for_a_foreground_query_across_batches(self):
        import time
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, Lock
        from ournotes_bot.domain.query_policy import CURRENT_CONTENT_DEADLINE

        client = self.repo.public_queries
        release, busy, foreground = Event(), Event(), Event()
        history = []
        lock = Lock()

        def serve(url, limit, timeout):
            if '/points/timeline?' in url:
                with lock:
                    history.append(url)
                    if len(history) == 2:
                        busy.set()
                release.wait(3)
            if '/arena/' in url:
                foreground.set()
                data = dict(cutoffs=[dict(atMs=NOW, scores=['180', '90', '80', '70'])])
                return 200, json.dumps(data).encode(), {}
            return self.fetch(url, limit, timeout)

        def batch(positions):
            token = CURRENT_CONTENT_DEADLINE.set(time.monotonic()+6)
            try:
                return client.event_point_timelines(self.current, positions, self.source.deadline())
            finally:
                CURRENT_CONTENT_DEADLINE.reset(token)

        client.fetch = serve
        with ThreadPoolExecutor(3) as pool:
            first = pool.submit(batch, (1, 2, 3))
            other = pool.submit(batch, (1000, 5000, 10000))
            try:
                self.assertTrue(busy.wait(2))
                arena = pool.submit(client.arena_timeline, 'jp', 2, 1)
                self.assertTrue(foreground.wait(1))
                self.assertEqual(arena.result()[1][NOW], 180)
            finally:
                release.set()
            for task in first, other:
                self.assertEqual(list(task.result().values()), [(), (), ()])

    def test_single_pt_uses_remaining_reply_time_and_preserves_current(self):
        import time
        from ournotes_bot.domain.query_policy import CURRENT_CONTENT_DEADLINE

        def fetch(url, limit, timeout):
            times.append(timeout)
            if '/points/timeline?' in url:
                raise TimeoutError()
            return self.fetch(url, limit, timeout)

        self.repo.public_queries.fetch = fetch
        for seconds, calls, upper in ((6, 2, 4), (1.5, 1, .75)):
            times = []
            self.repo.public_queries.cache.clear()
            token = CURRENT_CONTENT_DEADLINE.set(time.monotonic()+seconds)
            try:
                answer = resolve_command('/查榜线 PT 单档 T10000', self.repo).cutoff
            finally:
                CURRENT_CONTENT_DEADLINE.reset(token)
            self.assertEqual(answer.point_board.lines[0].score, 10000)
            self.assertEqual(len(times), calls)
            self.assertLessEqual(max(times), upper)

    def test_point_changes_do_not_cross_missing_values_or_long_gaps(self):
        self.missing.add(901)
        self.point_history({1000: [(-1000, 700), (-901001, 500), (-950000, None),
                                   (-1000000, 300), (-1050000, 300)]})
        answer = resolve_command('/查榜线 PT 分速表', self.repo).watch
        block, = answer.sections[0].measurement.blocks
        self.assertEqual([row[2] for row in block.rows], ['0'])

    def _store_pt_pages(self, root, observations):
        from dataclasses import replace
        from ournotes_bot.sources.point_experiment import PointExperiment

        self.current = replace(self.current, start_ms=NOW-3*60*60_000)
        store = self.repo.point_experiment = PointExperiment(Path(root)/'pt.db', clock=self.clock)
        self.assertTrue(store.bind(self.current))
        for offset, first, score, missing in observations:
            stamp = NOW+round(offset*60_000)
            page = [SimpleNamespace(profile=str(8000000000+p+(10000 if p == 1 and missing else 0)),
                                    position=p, rank=p, value=score if p == 1 else 10000-p,
                                    observed_ms=stamp)
                    for p in range(first, first+100)]
            store.record(self.current, {}, [(first, page)])
        return store

    def test_private_history_entrypoint_no_legacy_mix(self):
        from ournotes_bot.sources.haneoka.pt_history import PtHistoryReader
        from ournotes_bot.domain.public_queries import PublicQueryError
        end_row = [0, 1, 1, '19999']

        def fetch(q, deadline):
            self.assertEqual(q['uids'], ['8000000001'])
            self.assertEqual(q['region'], 'jp')
            return {k:q[k] for k in ('version','region','eventId','startAtMs','endAtMs','throughMs')} | dict(
                finalAtMs=q['endAtMs']+300000,fromMs=q['fromMs'],watermark=2,nextCursor=None,frames=[
                    dict(seq=1,observedAtMs=NOW-5000,status='complete',rowCount=100,identityCount=100,rows=[[0,1,1,'19000']]),
                    dict(seq=2,observedAtMs=NOW,status='complete',rowCount=100,identityCount=100,rows=[end_row])])
        self.repo.pt_history=PtHistoryReader('https://example.invalid','a'*32,{'jp'},fetch=fetch)
        self.repo.point_experiment=Mock()
        answer=resolve_command('/查榜线 PT 稼动 T1 1小时',self.repo).watch
        self.assertEqual(answer.status,'success',answer.text)
        self.assertEqual(answer.sections[0].measurement.dots,((NOW,999),))
        self.repo.point_experiment.frames.assert_not_called()
        self.assertFalse(any('/timeline' in p for p in self.calls))
        for end_row in ([0, 1, 1, '19800'], [0, 2, 1, '19999'], [0, 2, 2, '19800']):
            with self.subTest(end_row=end_row):
                answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
                self.assertEqual(answer.status, 'no_history', answer.text)
                self.repo.point_experiment.frames.assert_not_called()
        self.repo.pt_history._fetch=Mock(side_effect=PublicQueryError('rate_limited','来源限流，请稍后重试。'))
        answer=resolve_command('/查榜线 PT 稼动 T1 1小时',self.repo).watch
        self.assertEqual(answer.status,'rate_limited')
        self.repo.point_experiment.frames.assert_not_called()

    def test_private_history_truncated_chunk_stops_without_retry_or_legacy(self):
        from http.client import HTTPResponse
        from io import BytesIO
        from unittest.mock import patch
        from ournotes_bot.sources.haneoka.pt_history import PtHistoryReader

        sock = Mock()
        sock.makefile.return_value = BytesIO(
            b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n')
        response = HTTPResponse(sock)
        response.begin()
        self.repo.pt_history = PtHistoryReader('https://example.invalid', 'a'*32, {'jp'})
        self.repo.point_experiment = Mock()
        with patch('ournotes_bot.sources.haneoka.pt_history.build_opener') as opener:
            opener.return_value.open.return_value = response
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.status, 'no_history', answer.text)
            opener.return_value.open.assert_called_once()
        self.repo.point_experiment.frames.assert_not_called()

    def test_pt_race_requires_history_beyond_current_uids(self):
        from ournotes_bot.sources.haneoka.pt_history import PtHistoryReader

        with tempfile.TemporaryDirectory() as root:
            self._store_pt_pages(root, [(-110, 1, 18000, True), (-80, 1, 18500, True), (-45, 1, 19000, True)])
            fetch = Mock()
            self.repo.pt_history = PtHistoryReader('https://example.invalid', 'a'*32, {'jp'}, fetch=fetch)
            for window, count in (('12/29 13:00-14:00', 10), ('-a', 11), ('全部', 11)):
                with self.subTest(window=window):
                    answer = resolve_command('/查榜线 PT 竞速 ' + window, self.repo).watch
                    self.assertEqual(answer.status, 'success', answer.text)
                    self.assertEqual(len(answer.sections[0].measurement.blocks[0].rows), count)
                    fetch.assert_not_called()

    def test_private_history_unsupported_commands_keep_basic_legacy(self):
        from ournotes_bot.sources.haneoka.pt_history import PtHistoryReader
        self.repo.pt_history = PtHistoryReader('https://example.invalid','a'*32,{'jp'},fetch=Mock())
        answer = resolve_command('/查榜线 PT 查岗 T1', self.repo).watch
        self.assertEqual(answer.status, 'success', answer.text)
        self.repo.pt_history._fetch.assert_not_called()
        resolve_command('/查榜线 PT 稼动 T101 1小时', self.repo)
        self.repo.pt_history._fetch.assert_not_called()

    def test_missing_target_in_observed_page_breaks_pt_rest(self):
        offsets = (-30, -25, -20, -15, -12.5, -10, -5)
        with tempfile.TemporaryDirectory() as root:
            self._store_pt_pages(root, [(o, 1, 19999, o == -12.5) for o in offsets])
            answer = resolve_command('/查榜线 PT 查睡觉 T1 25分', self.repo).watch
            self.assertEqual(answer.status, 'success', answer.text)
            data = answer.sections[0].measurement
            self.assertEqual(dict(data.metrics)['未变时段'], '0')
            self.assertEqual(len(data.paths), 2)
            self.assertEqual(data.rows, ())

    def test_missing_target_in_observed_page_breaks_pt_activity(self):
        with tempfile.TemporaryDirectory() as root:
            self._store_pt_pages(root, [(-10, 1, 19000, False), (-5, 1, 19500, True)])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.status, 'success', answer.text)
            data = answer.sections[0].measurement
            self.assertEqual(dict(data.metrics)['变化次数'], '暂无')
            self.assertEqual(dict(data.metrics)['PT 净变化'], '暂无')
            self.assertEqual(data.rows, ())
            self.assertEqual(data.dots, ())

    def test_pt_conflicting_same_timestamp_is_not_a_measured_pair(self):
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [(-10, 1, 19000, False), (-10, 1, 18500, False),
                                               (-10, 1, 19000, False), (-5, 1, 19500, False)])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.status, 'success', answer.text)
            data = answer.sections[0].measurement
            self.assertEqual(dict(data.metrics)['变化次数'], '1')
            self.assertEqual(dict(data.metrics)['PT 净变化'], '+499')
            self.assertEqual(data.dots, ((NOW, 499),))
            # Conflicts stay isolated even if the first observation is replayed.
            self.assertNotIn(b'8000000001', store.path.read_bytes())

    def test_pt_unrelated_page_does_not_break_valid_target_samples(self):
        with tempfile.TemporaryDirectory() as root:
            self._store_pt_pages(root, [(-5, 1, 19000, False), (-2.5, 101, None, False)])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.status, 'success', answer.text)
            self.assertEqual(answer.sections[0].measurement.dots, ((NOW, 999),))

    def test_pt_old_page_rotation_after_promotion_does_not_break_activity(self):
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [(-5, 1, 19000, False), (-10/3, 101, None, False)])
            old_page = [SimpleNamespace(profile=str(8000000001 if p == 101 else 8000000000+p),
                                        position=p, rank=p, value=10000-p, observed_ms=NOW-1400000)
                        for p in range(101, 201)]
            store.record(self.current, {}, [(101, old_page)])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.status, 'success', answer.text)
            self.assertIn((NOW, 999), answer.sections[0].measurement.dots)

    def test_pt_conflicting_current_sample_does_not_resurrect_archived_score(self):
        with tempfile.TemporaryDirectory() as root:
            self._store_pt_pages(root, [(-5, 1, 19000, False), (0, 1, 19999, False),
                                        (0, 1, 19800, False)])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.status, 'no_history', answer.text)

    def test_pt_dated_rest_ignores_later_correction(self):
        with tempfile.TemporaryDirectory() as root:
            self._store_pt_pages(root, [(o, 1, 20000, False) for o in range(-110, -79, 5)])
            for command in ('查睡觉 T1 25分', '稼动 T1', 'T1vsT2', '竞速'):
                with self.subTest(command=command):
                    answer = resolve_command('/查榜线 PT '+command+' 12/29 13:00-14:00', self.repo).watch
                    self.assertEqual(answer.status, 'success', answer.text)
                    self.assertEqual(answer.sections[0].observed, NOW-80*60_000)
                    if command.startswith('查睡觉'):
                        self.assertEqual(dict(answer.sections[0].measurement.metrics)['未变时段'], '1')

    def test_pt_legacy_store_and_identical_page_replay(self):
        import sqlite3
        from contextlib import closing
        from dataclasses import replace
        from ournotes_bot.domain.player_watch import Entry

        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [(-5, 1, 19000, False), (-5, 1, 19000, False)])
            uid = '8000000001'
            target = {uid: Entry(1, 1, 19999, '玩家1')}
            with closing(sqlite3.connect(store.path)) as db, db:
                self.assertEqual(db.execute('SELECT count(*) FROM players').fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT count(*) FROM player_conflicts').fetchone()[0], 0)
                # Emulate the previously shipped schema; old rows and salt survive.
                db.execute('DROP TABLE player_conflicts')
                original = db.execute('SELECT * FROM players').fetchall()
                salt = db.execute('SELECT * FROM salt').fetchall()
            old = store.frames(self.current, target, NOW)
            self.assertEqual(old[0].rows[uid].score, 19000)
            self.assertFalse(old[0].unreliable)
            self.assertTrue(store.bind(self.current))
            with closing(sqlite3.connect(store.path)) as db:
                self.assertEqual(db.execute('SELECT * FROM players').fetchall(), original)
                self.assertEqual(db.execute('SELECT * FROM salt').fetchall(), salt)
            for foreign in (replace(self.current, server='tw'), replace(self.current, event_id='11'),
                            replace(self.current, start_ms=self.current.start_ms-1)):
                self.assertFalse(store.bind(foreign))
                self.assertEqual(store.frames(foreign, target, NOW), [])
            self.assertEqual(store.frames(self.current, target, NOW, start=NOW-1000), [])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.sections[0].measurement.dots, ((NOW, 999),))

    def test_pt_other_page_can_identify_player_at_same_observation(self):
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [(-5, 1, 19000, True)])
            stamp = NOW-5*60_000
            page = [SimpleNamespace(profile='8000000001' if p == 101 else str(8000000000+p),
                                    position=p, rank=p, value=19000 if p == 101 else 10000-p,
                                    observed_ms=stamp)
                    for p in range(101, 201)]
            store.record(self.current, {}, [(101, page)])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.sections[0].measurement.dots, ((NOW, 999),))

    def test_pt_signed_endpoint_correction_remains_a_discontinuity(self):
        with tempfile.TemporaryDirectory() as root:
            self._store_pt_pages(root, [(-10, 1, 20000, False), (-5, 1, 19995, False),
                                        (0, 1, 19999, False)])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.status, 'success', answer.text)
            self.assertEqual(answer.sections[0].measurement.dots, ((NOW, 4),))

    def test_pt_single_local_sample_does_not_hide_public_hourly_history(self):
        self.point_history({1: [(-300000, 19800), (-3600000, 17999)]})
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [])
            store.record(self.current, {1: (NOW-300_000, 19800)})
            answer = resolve_command('/查榜线 PT 时速表', self.repo).watch
            self.assertEqual(answer.status, 'success', answer.text)
            self.assertIn('+2,000', answer.text)

    def test_pt_hourly_without_any_interval_is_not_success(self):
        answer = resolve_command('/查榜线 PT 时速表', self.repo).watch
        self.assertEqual(answer.status, 'no_history', answer.text)

    def test_pt_hourly_real_zero_is_a_measurement(self):
        self.point_history({1: [(-3600000, 19999)]})
        answer = resolve_command('/查榜线 PT 时速表', self.repo).watch
        self.assertEqual(answer.status, 'success', answer.text)
        self.assertEqual(answer.sections[0].measurement.blocks[0].rows[0][0], '0')

    def test_pt_local_and_public_disagree_at_same_timestamp(self):
        self.point_history({1: [(-300000, 19700), (-3600000, 17999)]})
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [])
            store.record(self.current, {1: (NOW-300_000, 19800)})
            board = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff.point_board
            self.assertIsNone(dict(board.lines[0].samples)[NOW-300_000])
            answer = resolve_command('/查榜线 PT 时速表', self.repo).watch
            self.assertEqual(answer.status, 'no_history', answer.text)

            dated = resolve_command('/查榜线 PT 时速表 12/29 14:01-15:02', self.repo).watch
            self.assertEqual(dated.status, 'no_history', dated.text)

    def test_pt_custom_hourly_checks_continuity_per_position(self):
        hour = 3_600_000
        self.point_history({
            1: [(-hour, 18000), (-2*hour, 19000)],
            2: [(-2*hour, 10000)],
            3: [(-hour, 19997), (-2*hour, 19997)],
            10: [(-hour, 18990), (-2*hour, 17990)],
        })
        answer = resolve_command('/查榜线 PT 时速表 2小时', self.repo).watch
        self.assertEqual(answer.status, 'success', answer.text)
        self.assertEqual(answer.sections[0].measurement.blocks[0].rows[0], ('—', '—', '0', '+1,000'))

    def test_local_pt_ties_require_matching_known_slots_at_the_same_instant(self):
        def fetch(*args):
            status, body, headers = self.fetch(*args)
            data = json.loads(body)
            data['rows'][1].update(rank=1, point=19999)
            return status, json.dumps(data).encode(), headers

        self.repo.public_queries.fetch = fetch
        for swap in (False, True):
            with self.subTest(swap=swap), tempfile.TemporaryDirectory() as root:
                store = self._store_pt_pages(root, [(-5, 1, 19000, False)])
                page = self.repo.public_queries.event_point_page(self.current, 1, self.source.deadline())
                rows = [SimpleNamespace(profile=row.profile, position=row.position, rank=row.rank,
                                        value=row.value, observed_ms=NOW) for row in page]
                if swap:
                    rows[0].profile, rows[1].profile = rows[1].profile, rows[0].profile
                store.record(self.current, {}, [(1, rows)])
                for command in ('稼动 T1 1小时', '竞速 -a'):
                    answer = resolve_command('/查榜线 PT ' + command, self.repo).watch
                    self.assertEqual(answer.status, 'no_history' if swap else 'success', answer.text)

    def test_current_pt_slot_conflict_is_not_a_flat_interval(self):
        for occupant in ('aligned', 'missing', 'different'):
            with self.subTest(occupant=occupant), tempfile.TemporaryDirectory() as root:
                store = self._store_pt_pages(root, [])
                page = self.repo.public_queries.event_point_page(self.current, 1, self.source.deadline())
                for offset in range(-30, 1, 5):
                    rows = [SimpleNamespace(profile=row.profile, position=row.position, rank=row.rank,
                                            value=row.value, observed_ms=NOW+offset*60_000) for row in page]
                    if offset == 0 and occupant != 'aligned':
                        rows[0].profile = '8000010001' if occupant == 'different' else None
                    store.record(self.current, {}, [(1, rows)])
                for command in ('查睡觉 T1 25分', '竞速 -a', '稼动 T1 1小时'):
                    answer = resolve_command('/查榜线 PT ' + command, self.repo).watch
                    expected = 'no_history' if occupant == 'different' else 'success'
                    self.assertEqual(answer.status, expected, answer.text)

    def test_pt_mixed_timestamp_page_is_never_stored_as_one_frame(self):
        from ournotes_bot.domain.player_watch import Entry

        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [])
            uid = '8000000001'
            page = [SimpleNamespace(profile=uid, position=1, rank=1, value=19000, observed_ms=NOW-300_000),
                    SimpleNamespace(profile='8000000002', position=2, rank=2, value=10000, observed_ms=NOW-299_000)]
            store.record(self.current, {}, [(1, page)])
            self.assertEqual(store.frames(self.current, {uid: Entry(1, 1, 19999, None)}, NOW), [])

    def test_pt_historical_race_disputed_endpoint_not_used(self):
        from dataclasses import replace
        from ournotes_bot.domain.player_watch import Entry, Frame

        uid = '8000000001'
        self.current = replace(self.current, start_ms=NOW-3*60*60_000)
        frames = [Frame(NOW-110*60_000, {uid: Entry(1, 1, 19000, None)}, False),
                  Frame(NOW-80*60_000, {uid: Entry(1, 1, 19900, None)}, False, unreliable=True)]
        self.repo.point_experiment = SimpleNamespace(frames=lambda *a, **k: frames)
        answer = resolve_command('/查榜线 PT 竞速 12/29 13:00-14:00', self.repo).watch
        self.assertEqual(answer.status, 'no_history', answer.text)

    def test_pt_local_public_timeline_after_current_window_not_used(self):
        self.point_history({1: [(0, 19999), (-3600000, 17999)]})
        client = self.repo.public_queries
        serve = client.fetch

        def older_window(url, limit, timeout):
            status, body, headers = serve(url, limit, timeout)
            if '/points/ranking?' in url:
                page = json.loads(body)
                page.update(observedAtMs=NOW-300_000, fetchedAtMs=NOW-300_000)
                body = json.dumps(page).encode()
            return status, body, headers

        client.fetch = older_window
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [])
            store.record(self.current, {1: (NOW-300000, 19999)})
            board = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff.point_board
            self.assertEqual(board.lines[0].observed, NOW-300000)
            self.assertNotIn(NOW, dict(board.lines[0].samples))

    def test_pt_hourly_archive_allows_jitter_but_requires_a_full_continuous_day(self):
        from dataclasses import replace
        from ournotes_bot.domain.point_forecasting import HOUR, forecasts

        # One observation in each clock hour, alternating 45 and 75 minute gaps.
        samples = [(-i*HOUR + (i % 2)*900_000, 19999-300*i) for i in range(1, 25)]
        self.point_history({
            1: samples,
            2: samples[:11] + samples[12:],
            3: samples[:11] + [(-12*HOUR, None)] + samples[12:],
            10: samples[:11] + [(-12*HOUR, 1)] + samples[12:],
            100: samples[:-1] + [(-24*HOUR+1, 12799)],
            1000: [(t, 19000) for t, _ in samples],
        })
        self.current = replace(self.current, start_ms=NOW-48*HOUR)
        answer = resolve_command('/查榜线 PT 多档 T1 T2 T3 T10 T100 T1000', self.repo).cutoff
        lines = answer.point_board.lines
        self.assertEqual([line.forecast for line in lines], [20599, None, None, None, None, None])
        self.assertIn('预计终榜约 20,599 PT', answer.text)
        self.assertEqual(list(forecasts(lines[0].samples, self.current.start_ms, self.current.end_ms)), [])

    def test_pt_short_experiment_does_not_disable_public_hourly_forecasts(self):
        from dataclasses import replace
        from ournotes_bot.domain.point_forecasting import HOUR
        from ournotes_bot.sources.point_experiment import PointExperiment

        self.point_history({1: [(-i*HOUR + (i % 2)*900_000, 19999-300*i) for i in range(1, 25)]})
        self.current = replace(self.current, start_ms=NOW-48*HOUR)
        with tempfile.TemporaryDirectory() as root:
            store = self.repo.point_experiment = PointExperiment(Path(root)/'pt.db', clock=self.clock)
            self.assertTrue(store.bind(self.current))
            store.record(self.current, {1: (NOW-300_000, 19950)})
            line, = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff.point_board.lines
            self.assertEqual((line.gain, line.forecast), (7200, 20599))

    def test_pt_two_recent_local_points_do_not_hide_hourly_history(self):
        self.point_history({1: [(-1800000, 19000), (-3600000, 18000)]})
        fetch = self.repo.public_queries.fetch = Mock(wraps=self.repo.public_queries.fetch)
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [])
            store.record(self.current, {1: (NOW-300_000, 19850)})
            store.record(self.current, {1: (NOW, 19999)})
            board = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff.point_board
            self.assertEqual(board.lines[0].speed, 1999)
            self.assertIn((NOW-1_800_000, 19000), board.lines[0].samples)
            self.assertEqual(sum('/points/timeline?' in call.args[0] for call in fetch.call_args_list), 1)

    def test_pt_local_hour_does_not_hide_day_history_when_day_is_available(self):
        from dataclasses import replace
        from ournotes_bot.sources.point_experiment import PointExperiment

        hour = 3_600_000
        self.point_history({1: [(-i*hour, 19999-300*i) for i in range(3, 25)]})
        self.current = replace(self.current, start_ms=NOW-48*hour)
        fetch = self.repo.public_queries.fetch = Mock(wraps=self.repo.public_queries.fetch)
        with tempfile.TemporaryDirectory() as root:
            store = self.repo.point_experiment = PointExperiment(Path(root)/'pt.db', clock=self.clock)
            self.assertTrue(store.bind(self.current))
            for i in (2, 1, 0):
                store.record(self.current, {1: (NOW-i*hour, 19999-300*i)})
            line = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff.point_board.lines[0]
            self.assertEqual(line.speed, 300)
            self.assertEqual(line.gain, 7200)
            self.assertEqual(sum('/points/timeline?' in call.args[0] for call in fetch.call_args_list), 1)

    def test_pt_local_missing_value_can_be_confirmed_by_public_history(self):
        self.point_history({1: [(-1800000, 19000), (-3600000, 18000)]})
        fetch = self.repo.public_queries.fetch = Mock(wraps=self.repo.public_queries.fetch)
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [])
            for offset, score in ((-3600000, 18000), (-1800000, None), (0, 19999)):
                store.record(self.current, {1: (NOW+offset, score)})
            line = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff.point_board.lines[0]
            self.assertEqual(sum('/points/timeline?' in call.args[0] for call in fetch.call_args_list), 1)
            self.assertEqual(dict(line.samples)[NOW-1800000], 19000)
            self.assertEqual(line.speed, 1999)

    def test_pt_continuous_local_hour_can_avoid_extra_public_read(self):
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [])
            for offset in (-3_600_000, -1_800_000, 0):
                store.record(self.current, {1: (NOW+offset, 19999)})
            line = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff.point_board.lines[0]
            self.assertEqual(line.speed, 0)
            self.assertFalse(any(path.endswith('/timeline') for path in self.calls))

    def test_pt_historical_race_finishes_at_last_top_page_not_deep_page(self):
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [(-110, 1, 19000, False), (-80, 1, 19500, False)])

            def deep(offset, present):
                stamp = NOW+offset*60_000
                return [SimpleNamespace(profile='8000000001' if p == 101 and present else str(8000000000+p),
                                        position=p, rank=p, value=9000-p, observed_ms=stamp)
                        for p in range(101, 201)]

            # A historical sighting makes page 101 relevant, but its later
            # lone poll is not a new top-ten board.
            store.record(self.current, {}, [(101, deep(-100, True)), (101, deep(-70, False))])
            answer = resolve_command('/查榜线 PT 竞速 12/29 13:00-14:00', self.repo).watch
            self.assertEqual(answer.status, 'success', answer.text)
            self.assertEqual(answer.sections[0].observed, NOW-80*60_000)
            # Even with a valid deep page, a disputed latest top page must not
            # be silently replaced by the previous valid top observation.
            first = [SimpleNamespace(profile=str(8000000000+p), position=p, rank=p,
                                     value=19400 if p == 1 else 10000-p, observed_ms=NOW-80*60_000)
                     for p in range(1, 101)]
            store.record(self.current, {}, [(1, first)])
            self.repo.public_queries.cache.clear()
            answer = resolve_command('/查榜线 PT 竞速 12/29 13:00-14:00', self.repo).watch
            self.assertEqual(answer.status, 'no_history', answer.text)

    def test_pt_disputed_fixed_rank_cannot_be_revived_by_public_timeline(self):
        self.point_history({1: [(-1800000, 19000), (-3600000, 18000)]})
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [(-60, 1, 18000, False), (-30, 1, 19000, False),
                                               (-30, 1, 19500, False)])
            for offset, score in ((-3600000, 18000), (-1800000, 19000), (0, 19999)):
                store.record(self.current, {1: (NOW+offset, score)})
            line = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff.point_board.lines[0]
            self.assertIsNone(dict(line.samples)[NOW-1800000])
            self.assertIsNone(line.speed)

    def test_pt_trial_only_same_time_dispute_is_not_a_score(self):
        self.point_history({10000: [(-1800000, 9000), (-3600000, 8000)]})
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [])
            for offset, score in ((-3600000, 8000), (-1800000, 9000), (-1800000, 9500), (0, 10000)):
                store.record(self.current, {10000: (NOW+offset, score)})
            line = resolve_command('/查榜线 PT 单档 T10000', self.repo).cutoff.point_board.lines[0]
            self.assertIsNone(dict(line.samples)[NOW-1800000])
            self.assertIsNone(line.speed)

    def test_pt_only_disputed_fixed_position_is_masked_and_zero_is_retained(self):
        self.point_history({1: [(-1800000, 19000), (-3600000, 18000)],
                            2: [(-1800000, 0), (-3600000, 0)]})
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_pages(root, [])

            def page(offset, score, second):
                return [SimpleNamespace(profile=str(8000000000+p), position=p, rank=p,
                                        value=score if p == 1 else second if p == 2 else 0,
                                        observed_ms=NOW+offset) for p in range(1, 101)]

            store.record(self.current, {1: (NOW-3600000, 18000), 2: (NOW-3600000, 0)},
                         [(1, page(-3600000, 18000, 0))])
            store.record(self.current, {1: (NOW-1800000, 19000), 2: (NOW-1800000, 0)},
                         [(1, page(-1800000, 19000, 0))])
            store.record(self.current, {1: (NOW-1800000, 19500), 2: (NOW-1800000, None)},
                         [(1, page(-1800000, 19500, None))])
            lines = resolve_command('/查榜线 PT 多档 T1 T2', self.repo).cutoff.point_board.lines
            self.assertIsNone(dict(lines[0].samples)[NOW-1800000])
            self.assertIsNone(lines[0].speed)
            self.assertEqual(dict(lines[1].samples)[NOW-1800000], 0)
            self.assertEqual(lines[1].speed, 19998)

    def test_pt_short_event_with_known_start_needs_no_impossible_hour(self):
        from dataclasses import replace
        from ournotes_bot.sources.point_experiment import PointExperiment

        self.current = replace(self.current, start_ms=NOW-20*60_000)
        fetch = self.repo.public_queries.fetch = Mock(wraps=self.repo.public_queries.fetch)
        with tempfile.TemporaryDirectory() as root:
            store = self.repo.point_experiment = PointExperiment(Path(root)/'pt.db', clock=self.clock)
            self.assertTrue(store.bind(self.current))
            for offset, score in ((-19, 18000), (-10, 19000), (0, 19999)):
                store.record(self.current, {1: (NOW+offset*60_000, score)})
            line = resolve_command('/查榜线 PT 单档 T1', self.repo).cutoff.point_board.lines[0]
            self.assertIsNone(line.speed)
            self.assertEqual(len(line.samples), 3)
            self.assertFalse(any('/points/timeline?' in call.args[0] for call in fetch.call_args_list))

    def test_pt_dispute_keeps_original_forecast_and_breaks_new_fit(self):
        import sqlite3
        from contextlib import closing
        from dataclasses import replace
        from ournotes_bot.sources.point_experiment import PointExperiment

        hour = 3_600_000
        self.current = replace(self.current, start_ms=NOW-48*hour)
        with tempfile.TemporaryDirectory() as root:
            store = self.repo.point_experiment = PointExperiment(Path(root)/'pt.db', clock=self.clock)
            self.assertTrue(store.bind(self.current))
            for i in range(25, 0, -1):
                store.record(self.current, {1: (NOW-i*hour, 19999-300*i)})
            raw = lambda db: db.execute('SELECT * FROM trials WHERE position=1 AND observed=?',
                                         (NOW-hour,)).fetchone()
            with closing(sqlite3.connect(store.path)) as db:
                original = raw(db)
                self.assertIsNotNone(original[4])
            store.record(self.current, {1: (NOW-hour, 19700)})
            store.record(self.current, {1: (NOW, 19999)})
            history = store.history(self.current, {1: NOW})[1]
            self.assertIsNone(history.samples[NOW-hour])
            self.assertIn(NOW-hour, history.decisions)
            self.assertNotIn(NOW, history.decisions)
            with closing(sqlite3.connect(store.path)) as db:
                self.assertEqual(raw(db), original)

    def test_pt_watch_scope_and_sleep_threshold_use_event_units(self):
        from dataclasses import replace
        from ournotes_bot.domain.player_watch import Entry, Frame
        from ournotes_bot.rendering.player_watch import build_watch

        minute = 60_000
        uid = '8000000001'
        self.current = replace(self.current, start_ms=NOW-3*1440*minute)
        # A confirmed plateau older than 24h distinguishes an entire event
        # from a one-day window. No missing time is counted.
        frames = [Frame(NOW-(1500-i)*minute, {uid: Entry(1, 1, 19000, '玩家1')}, False)
                  for i in range(0, 31, 5)]
        frames += [Frame(NOW-i*minute, {uid: Entry(1, 1, 19999, '玩家1')}, False)
                   for i in (10, 5)]
        store = self.repo.point_experiment = SimpleNamespace(frames=Mock(side_effect=
            lambda event, rows, end, *, start, include_all, top_endpoint, current_at:
                [f for f in frames if start <= f.stamp <= end]))
        answer = resolve_command('/查榜线 PT 查睡觉 T1 25分', self.repo).watch
        self.assertEqual(answer.status, 'success', answer.text)
        self.assertEqual(store.frames.call_args.kwargs['start'], self.current.start_ms)
        self.assertEqual(answer.filter_label, 'PT 持平超过 25 分钟')
        row = answer.sections[0]
        self.assertEqual(row.measurement.metrics[0][1], '1')
        sheet = build_watch(answer, catalogs=({}, {}), assets={}, load=None, thumbnails={})
        self.assertEqual(sheet.model['sections'][0]['metrics'][0], ('PT 持平超过 25 分钟', '1 段'))
        answer = resolve_command('/查榜线 PT 稼动 T1 3小时 最近2次', self.repo).watch
        self.assertEqual(answer.filter_label, '近 3 小时　最近 2 次')
        self.assertEqual(store.frames.call_args.kwargs['start'], NOW-180*minute)

        answer = resolve_command('/查榜线 PT 查岗 T1', self.repo).watch
        block = answer.sections[0].measurement.blocks[0]
        self.assertEqual(block.title, '观测变化')
        self.assertEqual(block.columns, ('时段', '涨分次数', '平均间隔', '平均变化 PT'))
        self.assertEqual(block.rows[0], ('近 1 小时', '0', '—', '—'))
        self.assertEqual(block.rows[-1], ('本期', '0', '—', '—'))
        self.assertNotRegex(answer.text, 'AP|赛季|·|•')

    def _store_pt_observations(self, root, observations, *, minutes=180):
        from dataclasses import replace
        from ournotes_bot.sources.point_experiment import PointExperiment

        minute = 60_000
        self.current = replace(self.current, start_ms=NOW-minutes*minute)
        store = self.repo.point_experiment = PointExperiment(Path(root)/'pt.db', clock=self.clock)
        self.assertTrue(store.bind(self.current))
        for offset, scores in observations:
            page = [SimpleNamespace(profile=str(8000000000+p), position=p, rank=p,
                                    value=score, observed_ms=NOW+offset*minute)
                    for p, score in enumerate(scores, 1)]
            store.record(self.current, {}, [(1, page)])
        store.frames = Mock(wraps=store.frames)
        return store

    def test_whole_event_rest_beyond_private_window_preserves_zero_and_strict_threshold(self):
        from ournotes_bot.sources.haneoka.pt_history import PtHistoryReader

        fetch = Mock()
        self.repo.pt_history = PtHistoryReader('https://example.invalid', 'a'*32, {'jp'}, fetch=fetch)
        with tempfile.TemporaryDirectory() as root:
            # A 30-minute zero plateau before the 72-hour private window counts.
            # The recent plateau lasts exactly 25 minutes and does not count.
            observations = [(offset, (0,)) for offset in range(-4500, -4469, 5)]
            observations += [(offset, (19999,)) for offset in range(-25, 0, 5)]
            store = self._store_pt_observations(root, observations, minutes=4*1440)
            answer = resolve_command('/查榜线 PT 查睡觉 T1 25分', self.repo).watch
            fetch.assert_not_called()
            self.assertEqual(answer.status, 'success', answer.text)
            self.assertEqual(store.frames.call_args.kwargs['start'], self.current.start_ms)
            self.assertEqual(answer.sections[0].measurement.rows, (('12/26', '12:01:40–12:31:40', '0:30:00'),))

    def test_dated_pt_window_isolated_from_later_correction(self):
        from ournotes_bot.rendering.player_watch import build_watch

        # JP local 13:11:40–13:41:40: confirmed plateau. At 15:01:40
        # the current T1 is corrected from 20,000 to 19,999 PT.
        with tempfile.TemporaryDirectory() as root:
            store = self._store_pt_observations(root, [
                (offset, (20000, 19000+i)) for i, offset in enumerate(range(-110, -79, 5))])
            past = NOW-80*60_000
            for command in ('查睡觉 T1 25分', '稼动 T1', 'T1vsT2', '竞速'):
                with self.subTest(command=command):
                    answer = resolve_command('/查榜线 PT '+command+' 12/29 13:00-14:00', self.repo).watch
                    self.assertEqual(answer.status, 'success', answer.text)
                    self.assertEqual(answer.sections[0].observed, past)
                    self.assertEqual(store.frames.call_args.kwargs['include_all'], command == '竞速')
                    if command != '竞速':
                        self.assertEqual(answer.sections[0].entry.score, 20000)
                    if command.startswith('查睡觉'):
                        self.assertEqual(answer.sections[0].measurement.metrics[0][1], '1')
                        model = build_watch(answer, catalogs=({}, {}), assets={}, load=None, thumbnails={}).model
                        self.assertEqual(model['sections'][0]['metrics'][0], ('PT 持平超过 25 分钟', '1 段'))

    def test_current_pt_correction_and_same_timestamp_confirmation(self):
        # The correction within the requested window discards the older
        # 20,000 sample. The identical archived/live endpoint is counted once.
        with tempfile.TemporaryDirectory() as root:
            self._store_pt_observations(root, [
                (-10, (20000,)), (-5, (19995,)), (0, (19999,))])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.status, 'success', answer.text)
            self.assertEqual(answer.sections[0].observed, NOW)
            self.assertEqual(dict(answer.sections[0].measurement.metrics)['变化次数'], '1')
            self.assertEqual(dict(answer.sections[0].measurement.metrics)['PT 净变化'], '+4')
        # A disagreement at the same timestamp is still a discontinuity.
        with tempfile.TemporaryDirectory() as root:
            self._store_pt_observations(root, [
                (-10, (19990,)), (-5, (19995,)), (0, (19998,))])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.status, 'no_history', answer.text)

    def test_current_pt_window_appends_unarchived_latest_sample(self):
        with tempfile.TemporaryDirectory() as root:
            self._store_pt_observations(root, [(-5, (19995,))])
            answer = resolve_command('/查榜线 PT 稼动 T1 1小时', self.repo).watch
            self.assertEqual(answer.status, 'success', answer.text)
            self.assertEqual(answer.sections[0].observed, NOW)
            self.assertEqual(dict(answer.sections[0].measurement.metrics)['PT 净变化'], '+4')

    def test_sampling_rotates_and_tracks_identity_instead_of_position(self):
        from ournotes_bot.application.point_sampling import PointSampler
        from ournotes_bot.sources.point_experiment import PointExperiment

        with tempfile.TemporaryDirectory() as temp:
            store = self.repo.point_experiment = PointExperiment(Path(temp)/'pt.db', clock=self.clock)
            sampler = PointSampler(self.repo, store)
            for i in range(4):
                self.now = NOW+i*100000
                self.swap = i == 3
                self.assertEqual(sampler.sample_points()['written'], 8 if i in (0, 3) else 0)
            self.assertEqual(len(self.calls), 16)
            self.assertNotIn(b'8000000001', store.path.read_bytes())
            self.assertNotIn('玩家1'.encode(), store.path.read_bytes())
            for action in ('PT 查岗 T1 记录', 'PT 查岗 8000000002 记录'):
                result = resolve_command('/查榜线 '+action, self.repo).watch
                self.assertEqual(result.sections[0].profile, '8000000002')
                self.assertEqual(result.sections[0].records[0].delta, 301)
            for action in ('查睡眠 T1', '稼动 T2', 'PT 分速表', 'T1vsT2', '竞速', 'PT 人数',
                           'PT 单档 T10 历史', 'PT id10 查岗 T10'):
                result = resolve_command('/查榜线 '+action, self.repo).watch
                self.assertEqual(result.status, 'success', (action, result.text))
                self.assertIn('PT', result.text)
                self.assertNotRegex(result.text, '赛季|AP|·|•')
            # Only five minutes of actual observations: no valid hourly rate.
            answer = resolve_command('/查榜线 PT 时速表', self.repo).watch
            self.assertEqual(answer.status, 'no_history', answer.text)


if __name__=='__main__':unittest.main()
