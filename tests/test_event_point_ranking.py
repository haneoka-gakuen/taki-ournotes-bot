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

if __name__=='__main__':unittest.main()
