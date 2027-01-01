"""One chat reply, one captured query result, no second route or send."""
import json
import threading
from copy import copy
from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import test_console_policies as policies
from test_continuation import Fixture, CHART_SCORE
from test_event_cutoffs import PublicFixture, EventCutoffRepository
from test_info_queries import activity, catalog, gacha
from test_query import CARDS, CHARACTERS, META, SONGS
from ournotes_bot.application import replies
from ournotes_bot.application.backend_protocol import ProtocolError
from ournotes_bot.domain.query_policy import CURRENT_POLICY, CURRENT_PRIVATE_RESOURCE
from ournotes_bot.domain.model_calls import ToolCall
from ournotes_bot.domain.regions import CURRENT_REGION, REGIONS
from ournotes_bot.sources.yatta import build_data


class ChatQueryImages(Fixture, unittest.IsolatedAsyncioTestCase):
    Helpers = policies.ChatAgentTests.Helpers
    request = policies.ChatAgentTests.request
    event = policies.ChatAgentTests.event
    result = policies.ChatAgentTests.result
    prepare_native = policies.ChatAgentTests.prepare_native
    capture_native_bodies = policies.ChatAgentTests.capture_native_bodies

    async def asyncSetUp(self):
        await policies.ChatAgentTests.asyncSetUp(self)
        del self.backend.gate.prepare
        self.repo.songs, self.repo.cards = build_data(CHARACTERS, CARDS, SONGS, META)
        self.repo.activities = [activity(8, '合成活动')]
        self.repo.metadata = catalog().metadata
        public = PublicFixture()
        self.repo.event_cutoffs = EventCutoffRepository(
            self.repo.cache_file.parent / 'cutoff', transport=public, clock=lambda: public.now)
        self.repo.chart_source = 'moenotes'
        for target, value in (('ournotes_bot.application.replies._art_bytes', None),
                              ('ournotes_bot.application.replies.load_chart_score', CHART_SCORE),
                              ('ournotes_bot.rendering.event_cutoff_visuals.load_artwork', {})):
            stub = patch(target, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        cover = patch('ournotes_bot.application.replies.visual_asset',
                      side_effect=lambda url, size: Image.new('RGB', size, 'gray'))
        cover.start()
        self.addCleanup(cover.stop)
        offline = patch('socket.socket.connect', side_effect=AssertionError('unexpected network'))
        offline.start()
        self.addCleanup(offline.stop)

    def call(self, name='song_search', **args):
        return ToolCall('lookup', name, json.dumps(args or {'query':'迷星叫','show_image':True}))

    def acknowledge(self, plan):
        self.event(plan, 'intent')
        self.event(plan, 'ack')

    async def test_tools_illustrate_one_reply_using_the_captured_result(self):
        bodies = self.capture_native_bodies()
        for seq, (question, tool, args) in enumerate((
            ('给我看看迷星叫的歌曲信息', 'song_search', {'query':'迷星叫'}),
            ('/查 高松灯有哪些成员卡', 'member_card_search', {'query':'高松灯'}),
            ('/聊 活动 8 的详情', 'catalog_info', {'kind':'event','query':'8'}),
            ('日服活动榜线T37多少分', 'event_cutoff', {}),
        ), 1):
            with self.subTest(question=question):
                call = self.call(tool, **args, show_image=True)
                self.client.request.side_effect = [self.result(calls=(call, call)), self.result('查到了。')]
                with patch('ournotes_bot.application.chat_agent.render_prepared', wraps=replies.render_prepared) as render:
                    plan, attempts = await self.prepare_native(question, seq=seq)
                self.acknowledge(plan)
                self.assertEqual(len(attempts), 2)
                self.assertFalse(plan['reply_mention'])
                self.assertEqual(len(plan['parts']), 1)
                part = plan['parts'][0]
                self.assertEqual(part['kind'], 'image', part)
                self.assertEqual(part['text'], '查到了')
                render.assert_called_once()
                self.assertEqual(render.call_args.args[1].status, 'success')
                self.assertEqual(self.backend.ledger.projection_rows(plan['delivery_id'])[0]['state'], 'done')
        self.assertIn('show_image', json.dumps(bodies[0]))
        self.assertNotIn('show_image',
                         json.dumps([tool for tool in bodies[0]['tools'] if tool['function']['name']=='site_search']))

    async def test_casual_text_and_queries_without_an_image_choice_stay_text(self):
        with patch('ournotes_bot.application.chat_agent.render_prepared') as draw:
            self.client.request.side_effect = [self.result('好呀。'),
                self.result(calls=(self.call(query='迷星叫'),)), self.result('这首是迷星叫。')]
            for seq, question in enumerate(('今天好累', '查一下迷星叫'), 1):
                plan, attempts = await self.prepare_native(question, seq=seq)
                self.acknowledge(plan)
                self.assertEqual(len(attempts), seq)
                self.assertEqual([p['kind'] for p in plan['parts']], ['text'])
            draw.assert_not_called()

    async def test_invalid_ambiguous_and_cross_region_calls_cannot_draw(self):
        with patch('ournotes_bot.application.chat_agent.render_prepared') as draw:
            for seq, (question, call) in enumerate((
                ('今天好累', self.call(show_image=True)),
                ('那首呢', self.call()),
                ('虚构的曲目', self.call(query='虚构的曲目', show_image=True)),
                ('迷星叫的资料', self.call(query='迷星叫', show_image='yes')),
                ('迷星叫的资料', self.call(query='迷星叫', show_image=True, command='/查卡 1')),
                ('国际服迷星叫的资料', self.call()),
            ), 1):
                self.client.request.side_effect = [self.result(calls=(call,)), self.result('请再说一下曲名。')]
                plan, _ = await self.prepare_native(question, seq=seq)
                self.acknowledge(plan)
                self.assertEqual([p['kind'] for p in plan['parts']], ['text'])
            draw.assert_not_called()

    async def test_bad_lookup_returns_control_to_the_agent_without_drawing(self):
        bodies = self.capture_native_bodies()
        cases = (
            ('哪张四星成员卡适合上场', self.call('member_card_search', rarity=3, show_image=True)),
            ('推荐一张四星留影', self.call('support_card_search', rarity=3, show_image=True)),
            ('前百大概多少分', self.call('event_cutoff', show_image=True)),
            ('HARD 和 EXPERT 差别大吗', self.call('chart_get', query='迷星叫', difficulty='HARD', show_image=True)),
        )
        with patch('ournotes_bot.application.chat_agent.render_prepared') as draw:
            for seq, (question, call) in enumerate(cases, 1):
                with self.subTest(question=question):
                    self.client.request.side_effect = [self.result(calls=(call,)), self.result('能再说具体一点吗？')]
                    plan, attempts = await self.prepare_native('/聊 '+question, seq=seq)
                    self.acknowledge(plan)
                    self.assertEqual(len(attempts), 2, plan['parts'])
                    output = json.loads(next(m['content'] for m in reversed(bodies[-1]['messages']) if m['role']=='tool'))
                    self.assertIn(output['status'], ('invalid_argument','query_difficulty_ambiguous'))
                    self.assertEqual(plan['parts'][0]['text'], '能再说具体一点吗？')
            draw.assert_not_called()

    async def test_render_failure_keeps_one_text_and_one_round_of_tools(self):
        with patch('ournotes_bot.application.chat_agent.render_prepared', side_effect=OSError) as draw:
            self.client.request.side_effect = [self.result(calls=(self.call(),)), self.result('这首是迷星叫。')]
            plan, attempts = await self.prepare_native('迷星叫的资料')
            draw.assert_called_once()
        self.assertEqual(len(attempts), 2)
        self.assertEqual([(p['kind'], p['text']) for p in plan['parts']], [('text', '这首是迷星叫')])
        self.acknowledge(plan)

    async def test_agent_can_explore_both_card_catalogs_without_publishing_an_inferred_list(self):
        bodies = self.capture_native_bodies()
        calls = tuple(ToolCall(str(i), name, json.dumps(dict(show_image=True, **filters)))
                      for i, (name, filters) in enumerate((
                          ('member_card_search', dict(rarity=4)),
                          ('support_card_search', dict(rarity=4)),
                          ('member_card_search', dict(rarity=4, page=2)))))
        self.client.request.side_effect = [self.result(calls=calls), self.result('你更在意哪种技能？')]
        with patch('ournotes_bot.application.chat_agent.render_prepared') as draw:
            plan, attempts = await self.prepare_native('/聊 你觉得on最强的卡是哪一张')
            self.acknowledge(plan)
            draw.assert_not_called()
        self.assertEqual(len(attempts), 2)
        observed = [json.loads(m['content']) for m in bodies[-1]['messages'] if m['role'] == 'tool']
        self.assertEqual([r['scope'] for r in observed], ['exploration'] * 3)
        self.assertEqual([r['selection']['page'] for r in observed], [1, 1, 2])
        self.assertEqual(observed[0]['selection']['ids'], [c.id for c in self.repo.cards if c.rarity == 4])
        self.assertEqual(observed[2]['selection']['shown'], 0)
        self.assertEqual([p['kind'] for p in plan['parts']], ['text'])

    async def test_unspecified_band_stays_unspecified_after_a_level_probe(self):
        bodies = self.capture_native_bodies()
        self.repo.song_metrics.current = Mock(side_effect=AssertionError('not a standalone ranking'))
        self.client.request.side_effect = [self.result(calls=(self.call(
            'song_search', level_operator='eq', level=28, integer_level=True, show_image=True),)),
            self.result('你说的是哪支乐队？')]
        with patch('ournotes_bot.application.chat_agent.render_prepared') as draw:
            plan, attempts = await self.prepare_native('taki 那个乐队哪首28最简单')
            self.acknowledge(plan)
            draw.assert_not_called()
        self.assertEqual(len(attempts), 2)
        evidence = json.loads(next(m['content'] for m in bodies[-1]['messages'] if m['role'] == 'tool'))
        self.assertEqual(evidence['scope'], 'exploration')
        self.assertEqual(plan['parts'][0]['text'], '你说的是哪支乐队？')

    async def test_upload_fallback_projects_the_same_text_once(self):
        self.client.request.side_effect = [self.result(calls=(self.call(),)), self.result('曲名是迷星叫。')]
        plan, _ = await self.prepare_native('迷星叫的资料')
        self.assertEqual(plan['parts'][0]['kind'], 'image')
        fallback = self.event(plan, 'upload_failed')
        self.assertEqual(self.event(plan, 'upload_failed')['parts'], fallback['parts'])
        self.assertEqual([(p['id'], p['kind'], p['text']) for p in fallback['parts']],
                         [('0:f', 'text', '曲名是迷星叫')])
        self.acknowledge(fallback)
        self.assertTrue(self.event(fallback, 'ack')['duplicate'])
        self.assertEqual(self.backend.ledger.projection_rows(plan['delivery_id'])[0]['state'], 'done')
        store = self.backend.model_runtime.agent.store
        self.assertIsNotNone(store.projected(plan['delivery_id'], '0:f'))
        self.assertIsNone(store.final_candidate(plan['delivery_id'], '0:f'))
        self.assertEqual(self.backend.ledger.db.execute('PRAGMA foreign_key_check').fetchall(), [])

    async def test_denied_model_permission_cannot_query_or_draw(self):
        with patch('ournotes_bot.application.chat_agent.render_prepared') as draw:
            plan, attempts = await self.prepare_native('迷星叫的资料', allow=lambda n: False)
            self.assertEqual(len(attempts), 1)
            self.assertEqual([p['kind'] for p in plan['parts']], ['text'])
            self.client.request.assert_not_awaited()
            draw.assert_not_called()

    async def test_late_render_cannot_consume_the_final_text_budget(self):
        agent = self.backend.model_runtime.agent
        agent.named_budget = replace(agent.named_budget, execution_seconds=2, final_seconds=1)
        self.client.request.side_effect = [self.result(calls=(self.call(),)), self.result('这是文字回答。')]
        release = threading.Event()

        def slow(*args):
            release.wait(4)
            return replies.PreparedReply('捕获', image=b'late')

        try:
            with patch('ournotes_bot.application.chat_agent.render_prepared', side_effect=slow) as draw:
                plan, attempts = await self.prepare_native('迷星叫的资料')
            draw.assert_called_once()
            self.assertEqual(len(attempts), 2)
            self.assertEqual([(p['kind'], p['text']) for p in plan['parts']], [('text', '这是文字回答')])
            self.acknowledge(plan)
        finally:
            release.set()

    async def test_chat_uses_public_assets_and_rechecks_version_before_delivery(self):
        request = self.request('native1', 1)
        request['policy']['haneoka_unpublished'] = True
        seen = []

        def draw(*args):
            seen.append((CURRENT_POLICY.get().haneoka_unpublished, CURRENT_PRIVATE_RESOURCE.get()))
            return replies.render_prepared(*args)

        self.client.request.side_effect = [self.result(calls=(self.call(),)), self.result('这首是迷星叫。')]
        with patch.object(self, 'request', return_value=request), \
             patch('ournotes_bot.application.chat_agent.render_prepared', side_effect=draw):
            plan, _ = await self.prepare_native('/问 迷星叫的资料')
        self.assertEqual(seen, [(False, None)])
        self.assertTrue(self.backend.image(plan['delivery_id'], '0', 'e1'))
        self.repo.metadata = {**self.repo.metadata, 'data_version': 'later'}
        self.assertFalse(self.backend.lookup(plan['request_id'], 'e1')['send_allowed'])
        with self.assertRaises(ProtocolError):
            self.backend.image(plan['delivery_id'], '0', 'e1')
        with self.assertRaises(ProtocolError):
            self.event(plan, 'intent')

    async def test_region_cutoff_reaches_the_selected_board_for_chat_and_slash(self):
        # Observe the source, not just the requested tool name or final caption.
        source = self.repo.event_cutoffs
        cases = (
            ('/查 活动榜线T37多少分', 'tw', 2),
            ('/问 韩国服活动榜线T37多少分', 'kr', 2),
            ('/查榜线韓國服T37', 'kr', 0),
            ('/主服务器 韩服', None, 0),
            ('/查 活动榜线T37多少分', 'kr', 2),
            ('/查榜线 T37', 'kr', 0),
            ('/问 韩服活动榜线T37多少分', 'kr', 2),
            ('/ask 港服活动榜线T37多少分', 'tw', 2),
            ('/查 TW 活动榜线T37多少分', 'tw', 2),
            ('/查 JP活动榜线T37多少分', 'jp', 2),
            ('/查 EN活动榜线T37多少分', 'en', 2),
            ('/问 KR活動榜線T37多少分', 'kr', 2),
            ('/问 港澳臺服活動榜線T37多少分', 'tw', 2),
            ('/问 韓服活動榜線T37多少分', 'kr', 2),
            ('/查 活动榜线T37多少分', 'kr', 2),
            ('/主服务器 重置', None, 0),
            ('/查 活动榜线T37多少分', 'tw', 2),
        )
        for seq, (question, server, count) in enumerate(cases, 1):
            raw = self.request('region'+str(seq),seq)
            raw['policy']['group_region'] = 'tw'
            if count:
                raw['trigger'] = 'ask'
            self.client.request.side_effect = [self.result(calls=(self.call('event_cutoff', show_image=False),)),
                                               self.result('已查到。')]
            with self.subTest(question=question), patch.object(self, 'request', return_value=raw), \
                    patch.object(source, 'event', wraps=source.event) as read:
                plan, attempts = await self.prepare_native(question,seq=seq)
                self.acknowledge(plan)
                self.assertEqual(len(attempts), count, plan['parts'][0])
                self.assertEqual([call.args[0] for call in read.call_args_list], [server] if server else [])
                self.assertEqual(plan['parts'][0]['business_status'],'success')

    async def test_new_board_question_in_reply_uses_the_asking_groups_default(self):
        source = self.repo.event_cutoffs
        self.client.request.return_value = self.result('已收到。')
        previous, _ = await self.prepare_native('/聊 今天打歌了')
        self.acknowledge(previous)
        for seq, (question, expected) in enumerate((
                ('/查 活动榜线T37多少分', 'kr'), ('/聊 港服活动榜线T37多少分', 'tw')), 2):
            raw = self.request('board'+str(seq), seq)
            raw.update(trigger='quoted_reply', reference=dict(message_id='native1', adapter_profile_version='fixture'))
            raw['policy'].update(group_region='kr', haneoka_unpublished=True)
            self.client.request.side_effect = [self.result(calls=(self.call('event_cutoff', show_image=False),)),
                                               self.result('查到了。')]
            with patch.object(self, 'request', return_value=raw), patch.object(source, 'event', wraps=source.event) as read:
                plan, _ = await self.prepare_native(question, seq=seq)
                self.assertIsNone(self.backend.works[plan['delivery_id']].request.catalog_grant)
                self.acknowledge(plan)
                self.assertEqual([c.args[0] for c in read.call_args_list], [expected])

    async def test_region_calendar_uses_local_day_and_never_inherits_other_servers_dates(self):
        from datetime import datetime, timezone
        from ournotes_bot.domain.info_catalog import ActivityCalendar, ActivityInfo
        from ournotes_bot.sources.moenotes_events import EventSnapshot, SourceError

        # At 15:30 UTC it is already tomorrow in KR but still today in TW and EN.
        self.now = datetime(2026, 12, 31, 15, 30, tzinfo=timezone.utc).timestamp()
        start, end = int(self.now-3600), int(self.now+3600)
        self.repo.activity_calendars = {
            key: ActivityCalendar((ActivityInfo(1, title, {}, start_at=start, end_at=end),),
                                  'version', 'fixture', 'fetched')
            for key, title in (('jp', '合成日服'), ('intl', '合成港服'))}

        def event(server, deadline):
            return EventSnapshot(server, '2', '合成'+server, 'nowOn', start*1000, end*1000, ())

        cases = (
            ('/查 活动什么时候结束', '港澳台服《合成港服》2027-01-01 00:30:00（UTC+8）结束'),
            ('/查 韩服，活动什么时候结束', '韩服《合成kr》2027-01-01 01:30:00（UTC+9）结束'),
            ('/问 韩国服活动什么时候结束', '韩服《合成kr》2027-01-01 01:30:00（UTC+9）结束'),
            ('/查 我想问韩服，活动什么时候结束', '韩服《合成kr》2027-01-01 01:30:00（UTC+9）结束'),
            ('/问 EN，活动什么时候结束', '英服《合成en》2026-12-31 16:30:00（UTC）结束'),
            ('/问 日服，活动什么时候结束', '日服《合成日服》2027-01-01 01:30:00（UTC+9）结束'),
            ('/主服务器 韩服', '韩服'),
            ('/查 活动什么时候结束', '韩服《合成kr》2027-01-01 01:30:00（UTC+9）结束'),
            ('/查 明天活动就要结束了吗', '韩服《合成kr》2027-01-01 01:30:00（UTC+9）结束'),
            ('/ask 明天港服活动就要结束了吗', '是，港澳台服《合成港服》2027-01-01 00:30:00（UTC+8）结束'),
            ('/问 EN这期活动什么时候结束', '英服《合成en》2026-12-31 16:30:00（UTC）结束'),
            ('/查 JP这期活动什么时候结束', '日服《合成日服》2027-01-01 01:30:00（UTC+9）结束'),
            ('/问 这期活动还剩多久', '韩服《合成kr》还剩1小时，2027-01-01 01:30:00（UTC+9）结束'),
            ('/查 KR, EN 活动什么时候结束', '韩服《合成kr》2027-01-01 01:30:00（UTC+9）结束。\n'
                                        '英服《合成en》2026-12-31 16:30:00（UTC）结束'),
        )
        with patch.object(self.repo.event_cutoffs,'event',side_effect=event) as read, \
                patch.object(self.backend.model_runtime.agent.store, 'clock', lambda:self.now):
            for seq, (question, expected) in enumerate(cases,1):
                raw = self.request('region'+str(seq),seq)
                raw['policy']['group_region'] = 'tw'
                with self.subTest(question=question), patch.object(self, 'request', return_value=raw):
                    plan, attempts = await self.prepare_native(question,seq=seq)
                    self.acknowledge(plan)
                    self.assertEqual(attempts, [])
                    self.assertEqual(plan['parts'][0]['business_status'], 'success')
                    if question.startswith('/主服务器'):
                        self.assertIn(expected, plan['parts'][0]['text'])
                    else:
                        self.assertEqual(plan['parts'][0]['text'], expected)
            self.assertEqual([call.args[0] for call in read.call_args_list], ['kr', 'kr', 'kr', 'en', 'kr', 'kr', 'en', 'kr', 'kr', 'en'])
            read.side_effect = SourceError('not_found')
            plan, attempts = await self.prepare_native('/问 韩服活动什么时候结束', seq=seq+1)
            self.acknowledge(plan)
            self.assertEqual(attempts, [])
            self.assertEqual(read.call_args.args[0], 'kr')
            self.assertEqual(plan['parts'][0]['business_status'], 'source_unavailable')
            self.assertNotIn('合成', plan['parts'][0]['text'])

    async def test_unsupported_country_names_never_borrow_the_group_catalog_or_board(self):
        self.catalog_editions()
        cases = (
            ('/问 美国服活动什么时候结束', 'source_unavailable'),
            ('/查活动 美國服 当前', 'invalid_arguments'),
            ('/查卡池英国服当前', 'invalid_arguments'),
            ('/查榜线法国服T37', 'invalid_arguments'),
        )
        with patch.object(self.repo.event_cutoffs, 'event') as read:
            for seq, (question, status) in enumerate(cases, 1):
                raw = self.request('country'+str(seq), seq)
                raw['policy']['group_region'] = 'tw'
                with self.subTest(question=question), patch.object(self, 'request', return_value=raw):
                    plan, attempts = await self.prepare_native(question, seq=seq)
                    self.acknowledge(plan)
                    self.assertEqual(attempts, [])
                    part, = plan['parts']
                    self.assertEqual(part['kind'], 'text')
                    self.assertEqual(part['business_status'], status)
                    read.assert_not_called()
                    self.repo.for_query_region.assert_not_called()

    async def test_region_calendar_missing_in_each_default_scope_never_borrows_another_region(self):
        from ournotes_bot.domain.info_catalog import ActivityCalendar, ActivityInfo
        from ournotes_bot.sources.moenotes_events import SourceError

        self.repo.activities = []
        self.repo.activity_announcements = Mock()
        self.repo.activity_announcements.next.return_value = (None, '', False)
        other = ActivityInfo(1,'其他服活动',{},start_at=self.now-60,end_at=self.now+3600)
        seq = 0
        with patch.object(self.repo.event_cutoffs, 'event', side_effect=SourceError('not_found')) as read:
            for scope, code in [('system','jp')]+[(scope,code) for scope in ('group','personal') for code in REGIONS]:
                with self.subTest(scope=scope, code=code):
                    if scope == 'personal':
                        seq += 1
                        plan, _ = await self.prepare_native('/主服务器 '+REGIONS[code].label,seq=seq)
                        self.acknowledge(plan)
                    self.repo.activity_calendars = {
                        key: ActivityCalendar(() if code == area else (other,), 'release', 'fixture', 'observed')
                        for key, area in (('jp','jp'),('intl','tw'))}
                    seq += 1
                    raw = self.request('regional'+str(seq),seq)
                    if scope == 'group':
                        raw['policy']['group_region'] = code
                    elif scope == 'personal':
                        raw['policy']['group_region'] = 'jp' if code != 'jp' else 'tw'
                    read.reset_mock()
                    self.repo.activity_announcements.reset_mock()
                    with patch.object(self, 'request', return_value=raw):
                        plan, attempts = await self.prepare_native('/查 活动什么时候结束',seq=seq)
                    self.acknowledge(plan)
                    part = plan['parts'][0]
                    self.assertEqual(attempts, [])
                    self.assertEqual(part['business_status'], 'source_unavailable')
                    self.assertIn(REGIONS[code].label, part['text'])
                    self.assertNotIn('其他服活动', part['text'])
                    if code in ('kr','en'):
                        self.assertEqual([call.args[0] for call in read.call_args_list], [code])
                        self.repo.activity_announcements.next.assert_not_called()
                    else:
                        read.assert_not_called()
                        expected = 'jp' if code == 'jp' else 'intl'
                        self.assertEqual(self.repo.activity_announcements.next.call_args.args[0], expected)

    def catalog_editions(self):
        intl = copy(self.repo)
        for view, server, base in ((self.repo, 'jp', 100), (intl, 'intl', 200)):
            view.metadata = {**self.repo.metadata, 'catalog_server':server, 'data_version':'release-'+server}
            view.gachas = [gacha(i, f'{server}卡池{i}', self.now-60, self.now+3600,
                                 available_relations=frozenset({'detail'})) for i in (base+1, base+2)]
            view.activities = [activity(8, server+'活动', self.now-60, self.now+3600)]
        self.repo.for_query_region = Mock(return_value=intl)
        return intl

    async def test_catalog_info_uses_the_requested_edition_for_evidence_and_image(self):
        from ournotes_bot.query import gacha_query

        intl = self.catalog_editions()
        bodies = self.capture_native_bodies()
        reads, draws = [], []
        execute = gacha_query.execute_gacha

        def lookup(query, view):
            answer = execute(query, view)
            sheet = answer.views[0].gacha_sheet
            reads.append((CURRENT_REGION.get().code, view, sheet.region, sorted(r.id for r in sheet.records)))
            return answer

        def draw(text, result, view, *args):
            draws.append((CURRENT_REGION.get().code, view))
            return replies.render_prepared(text, result, view, *args)

        cases = (
            ('/查 这期卡池有哪些', 'jp', '当前', False),
            ('/查 这期卡池有哪些', 'tw', '当前', True),
            ('/查卡池 当前', 'tw', None, True),
            ('/查卡池韓國服当前', 'kr', None, True),
            ('/问 韩国服卡池 201 详情', 'kr', '201', True),
            ('/问 韩國服这期卡池有哪些', 'kr', '当前', False),
            ('/问 国服这期卡池有哪些', 'tw', '当前', False),
            ('/主服务器 韩服', None, None, False),
            ('/问 这期卡池有哪些', 'kr', '当前', True),
            ('/问 这期卡池有哪些', 'kr', '当前', False),
            ('/问 EN这期卡池有哪些', 'en', 'en 当前', True),
            ('/问 英服这期卡池有哪些', 'en', '当前', False),
            ('/查 港服这期卡池有哪些', 'tw', '当前', False),
            ('/问 KR这期卡池有哪些', 'kr', '当前', False),
            ('/问 日服这期卡池有哪些', 'jp', '当前', True),
            ('/问 卡池 201 详情', 'kr', '201', True),
            ('/问 活动 8 的详情', 'kr', '8', True),
        )
        for seq, (question, code, query, image) in enumerate(cases, 1):
            raw = self.request('catalog'+str(seq), seq)
            if seq > 1:
                raw['policy']['group_region'] = 'tw'
            kind = 'event' if '活动' in question else 'gacha'
            if query:
                raw['trigger'] = 'ask'
                call = self.call('catalog_info', kind=kind, query=query, show_image=image)
                self.client.request.side_effect = [self.result(calls=(call,)), self.result('查到了。')]
            reads.clear()
            draws.clear()
            with self.subTest(question=question, code=code, image=image), patch.object(self, 'request', return_value=raw), \
                    patch.object(gacha_query, 'execute_gacha', side_effect=lookup), \
                    patch('ournotes_bot.application.chat_agent.render_prepared', side_effect=draw):
                plan, attempts = await self.prepare_native(question, seq=seq)
                self.acknowledge(plan)
                self.assertEqual(len(attempts), 2 if query else 0)
                self.assertEqual(plan['parts'][0]['kind'], 'image' if image else 'text')
                self.assertEqual(CURRENT_REGION.get().code, 'jp')
                view = self.repo if code == 'jp' else intl
                ids = [101,102] if code == 'jp' else [201] if query == '201' else [201,202]
                self.assertEqual(reads, [(code, view, code, ids)] if code and kind == 'gacha' else [])
                self.assertEqual(draws, [(code, view)] if image and query else [])
                if query:
                    tool = next(json.loads(m['content']) for m in bodies[-1]['messages'] if m['role'] == 'tool')
                    self.assertEqual(tool['status'], 'ok')
                    text = tool['data'][0]
                    self.assertIn(REGIONS[code].label, text)
                    self.assertIn(view.metadata['catalog_server'] + ('活动' if kind == 'event' else '卡池'), text)
                    if kind == 'gacha' and len(ids) > 1:
                        self.assertIn(REGIONS[code].zone_label, text)
                    self.assertEqual(self.backend.ledger.projection_rows(plan['delivery_id'])[0]['state'], 'done')

    async def test_missing_or_mismatched_catalog_does_not_lend_jp_results(self):
        from ournotes_bot.data import DataError

        intl = self.catalog_editions()
        intl.metadata = {**intl.metadata, 'info_catalog_available':{}}
        bodies = self.capture_native_bodies()
        self.repo.for_query_region.side_effect = [DataError('missing'), self.repo, intl]
        for seq, (query, status) in enumerate((('jp 当前','query_entity_mismatch'), ('当前','source_unavailable'),
                                                ('当前','source_unavailable'), ('当前','data_unavailable')), 1):
            call = self.call('catalog_info', kind='gacha', query=query, show_image=True)
            self.client.request.side_effect = [self.result(calls=(call,)), self.result('还没有这边的资料。')]
            with self.subTest(seq=seq), patch('ournotes_bot.application.chat_agent.render_prepared') as draw:
                plan, _ = await self.prepare_native('/问 EN这期卡池有哪些', seq=seq)
                self.acknowledge(plan)
                draw.assert_not_called()
                self.assertEqual(plan['parts'][0]['kind'], 'text')
                tool = next(json.loads(m['content']) for m in bodies[-1]['messages'] if m['role'] == 'tool')
                self.assertEqual(tool['status'], status)
                self.assertNotIn('jp卡池', str(tool))
        self.assertEqual([call.args[0].code for call in self.repo.for_query_region.call_args_list], ['en']*3)

    async def test_regional_catalog_text_tracks_the_owning_publication(self):
        await self.check_catalog_revocation(image=False)

    async def test_regional_catalog_image_tracks_the_owning_publication(self):
        await self.check_catalog_revocation(image=True)

    async def check_catalog_revocation(self, *, image):
        self.catalog_editions()
        call = self.call('catalog_info', kind='gacha', query='当前', show_image=image)
        self.client.request.side_effect = [self.result(calls=(call,)), self.result('查到了。')]
        plan, _ = await self.prepare_native('/ask 韓服这期卡池有哪些')
        self.assertTrue(self.backend.lookup(plan['request_id'], 'e1')['send_allowed'])
        if image:
            self.assertTrue(self.backend.image(plan['delivery_id'], '0', 'e1'))
        # Haneoka's JP owner records the international release in text_version.
        self.repo.metadata = {**self.repo.metadata, 'text_version':'new-intl'}
        self.assertFalse(self.backend.lookup(plan['request_id'], 'e1')['send_allowed'])
        with self.assertRaises(ProtocolError):
            self.event(plan, 'intent')

    async def test_current_activity_rejects_another_server_and_reports_source_errors(self):
        from ournotes_bot.sources.moenotes_events import EventSnapshot, SourceError

        bodies = self.capture_native_bodies()
        now = int(self.now * 1000)
        tw = EventSnapshot('tw', '3', '合成港服活动', 'nowOn', now-60000, now+60000, ())
        for seq, (alias, server, source, status) in enumerate((
            ('韩服', 'kr', tw, 'data_unavailable'),
            ('EN', 'en', SourceError('not_found'), 'not_found'),
            ('HK', 'tw', tw, 'ok'),
        ), 1):
            call = self.call('catalog_info', kind='event', query='当前', show_image=True)
            self.client.request.side_effect = [self.result(calls=(call,)), self.result('查过了。')]
            with self.subTest(alias=alias), patch.object(self.repo.event_cutoffs, 'event', side_effect=[source]) as read:
                plan, _ = await self.prepare_native(f'/问 {alias}这期活动是什么', seq=seq)
                self.acknowledge(plan)
                self.assertEqual([item.args[0] for item in read.call_args_list], [server])
                tool = next(json.loads(m['content']) for m in bodies[-1]['messages'] if m['role'] == 'tool')
                self.assertEqual(tool['status'], status)
                self.assertEqual('合成港服活动' in str(tool), server == 'tw')
                self.assertEqual(plan['parts'][0]['kind'], 'image' if server == 'tw' else 'text')
