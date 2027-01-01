"""One chat reply, one captured query result, no second route or send."""
import json
import threading
from dataclasses import replace
import unittest
from unittest.mock import patch

from PIL import Image

import test_console_policies as policies
from test_continuation import Fixture, CHART_SCORE
from test_event_cutoffs import PublicFixture, EventCutoffRepository
from test_info_queries import activity, catalog
from test_query import CARDS, CHARACTERS, META, SONGS
from ournotes_bot.application import replies
from ournotes_bot.application.backend_protocol import ProtocolError
from ournotes_bot.domain.query_policy import CURRENT_POLICY, CURRENT_PRIVATE_RESOURCE
from ournotes_bot.domain.model_calls import ToolCall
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

    async def test_render_failure_keeps_one_text_and_one_round_of_tools(self):
        with patch('ournotes_bot.application.chat_agent.render_prepared', side_effect=OSError) as draw:
            self.client.request.side_effect = [self.result(calls=(self.call(),)), self.result('这首是迷星叫。')]
            plan, attempts = await self.prepare_native('迷星叫的资料')
            draw.assert_called_once()
        self.assertEqual(len(attempts), 2)
        self.assertEqual([(p['kind'], p['text']) for p in plan['parts']], [('text', '这首是迷星叫')])
        self.acknowledge(plan)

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
