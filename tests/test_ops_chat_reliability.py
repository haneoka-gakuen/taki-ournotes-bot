"""Offline failure and recovery checks at the chat backend and storage boundaries."""
import asyncio
import json
import os
import sqlite3
import time
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_console_policies as fixtures
import test_continuation as memory
from ournotes_bot.application.backend_protocol import PROTOCOL, ProtocolError, Request, digest
from ournotes_bot.domain.model_calls import AttemptResult, ModelError, ToolCall, Usage


class ChatReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def fixture(self, kind=fixtures.ChatAgentTests):
        case = kind()
        case.addCleanup = self.addCleanup
        case.addAsyncCleanup = self.addAsyncCleanup
        await case.asyncSetUp()
        return case

    async def test_invalid_arguments_do_not_lose_the_next_read(self):
        for seq, (name, args) in enumerate((
                ('group_memory_search', dict(query='  ')),
                ('group_memory_read', dict(message_ids=['bad\nvalue'])),
                ('knowledge_read', dict(server='jp', document_id='')),
                ('knowledge_search', dict(server='jp', version=None, date='2026-02-30')),
                ('knowledge_search', dict(server='jp', version=None, date=None, query='   ')),
                ('group_memory_search', dict(query='密'*121)),
        ), 1):
            with self.subTest(tool=name, seq=seq):
                case = await self.fixture()
                case.backend.knowledge, _ = case._autonomy_knowledge([
                    ('sample-rule', '合成规则', '## 第二节\n合成规则第二节。', ('jp',))])
                bodies = case.capture_native_bodies()
                case.client.request.side_effect = [
                    case.result(calls=(ToolCall('bad', name, json.dumps(args)),
                                       ToolCall('good', 'catalog_info', '{"kind":"help","query":""}'))),
                    case.result('可以查看帮助')]
                question = '2026-02-30 ' if seq == 4 else ''
                plan, attempts = await case.prepare_native('/聊 '+question+'请查日服规则和帮助', seq=seq)
                self.assertEqual(len(attempts), 2)
                outputs = [json.loads(m['content']) for m in bodies[-1]['messages'] if m['role']=='tool']
                self.assertEqual(outputs[0], {'status':'tool_arguments_invalid', 'retryable':True})
                self.assertEqual(outputs[1]['status'], 'ok')
                case.event(plan, 'intent')
                case.event(plan, 'ack')

    async def test_story_fact_uses_the_whole_chat_question_across_300(self):
        from test_platform_boundary import StoryPublicationTests
        from ournotes_bot.sources.story_files import source_content_hash
        fixture = StoryPublicationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        bundle = fixture.bundle(kind='official_summary')
        scene = bundle['scenes'][0]
        scene.update(title='立希与海铃', next_scene=None,
                     utterances=[dict(scene['utterances'][0], text_ja='立希和八幡海铃是同班同学。')])
        bundle['scenes'] = [scene]
        bundle['sources'][0]['content_sha256'] = source_content_hash([scene])
        fixture.publish(bundle)
        questions = ['海希什么关系'.rjust(size,'。') for size in (300,301,500)]
        questions.append('海希'*148+'什么关系')
        for seq, question in enumerate(questions, 1):
            with self.subTest(size=len(question),seq=seq):
                case = await self.fixture()
                case.backend.model_runtime.agent.story = fixture.service
                bodies = case.capture_native_bodies()
                case.client.request.return_value = case.result('资料说她们同班')
                plan, attempts = await case.prepare_native('/聊 '+question, seq=seq)
                self.assertEqual((plan['parts'][0]['business_status'],len(attempts)), ('success',1))
                evidence = json.loads(bodies[-1]['messages'][-2]['content'])['story_evidence']
                self.assertEqual([s['scene_id'] for s in evidence['scenes']], [scene['scene_id']])
                case.event(plan,'intent')
                case.event(plan,'ack')

    async def test_parallel_abort_drains_sibling_before_returning(self):
        case = await self.fixture()
        agent = case.backend.model_runtime.agent
        started, closed = asyncio.Event(), asyncio.Event()
        async def execute(work, call, *args, **kwargs):
            if call.id == 'fail':
                await started.wait()
                raise ModelError('story_revoked')
            started.set()
            try:
                await asyncio.sleep(2)
            finally:
                closed.set()
        case.client.request.return_value = case.result(calls=tuple(
            ToolCall(key, 'site_search' if key=='fail' else 'knowledge_search', '{}')
            for key in ('fail', 'pending')))
        with patch.object(agent,'execute',side_effect=execute):
            plan, attempts = await case.prepare_native('/聊 请查日服规则和帮助')
        self.assertTrue(started.is_set())
        self.assertTrue(closed.is_set())
        self.assertEqual(len(attempts), 1)
        self.assertNotEqual(plan['parts'][0]['business_status'], 'success')

    async def test_recovery_rejects_changed_question_answer_or_receipt(self):
        for fault in ('question','reply','source','receipt'):
            with self.subTest(fault=fault):
                case = await self.fixture()
                agent = case.backend.model_runtime.agent
                plan, _ = await case.prepare_native('/聊 合成提问')
                delivery = plan['delivery_id']
                case.event(plan,'intent')
                case.event(plan,'ack')
                ledger, store = case.backend.ledger, agent.store
                self.assertTrue(store.projected(delivery,'0'))
                if fault=='receipt':
                    with ledger.db:
                        ledger.db.execute("UPDATE parts SET message='other' WHERE delivery=?", (delivery,))
                else:
                    with store.db:
                        if fault=='source':
                            store.db.execute('DELETE FROM memory_dependencies')
                        else:
                            store.db.execute("UPDATE memory_messages SET text='changed' WHERE role=?",
                                             ('user' if fault=='question' else 'assistant',))
                agent.recovery.recover()
                agent.recovery.recover()
                self.assertIsNone(store.projected(delivery,'0'))
                self.assertEqual(ledger.parts(delivery)[0]['receipt'],'success')
                self.assertFalse(case.backend.lookup(plan['request_id'],'e1')['send_allowed'])

    async def test_forget_while_reads_wait_cancels_the_owned_batch(self):
        case = await self.fixture()
        agent = case.backend.model_runtime.agent
        ready = asyncio.Event()
        active = set()
        async def waiting(work, call, *args, **kwargs):
            active.add(call.id)
            if len(active)==2:
                ready.set()
            try:
                await asyncio.sleep(5)
            finally:
                active.remove(call.id)
        case.client.request.return_value = case.result(calls=(
            ToolCall('a','site_search','{}'), ToolCall('b','knowledge_search','{}')))
        with patch.object(agent,'execute',side_effect=waiting):
            prepare = asyncio.create_task(case.prepare_native('/聊 请查日服规则和帮助'))
            await asyncio.wait_for(ready.wait(), 5)
            workers = tuple(case.backend.models.tasks)
            agent.forget(fixtures.Request_scope())
            with self.assertRaisesRegex(AssertionError, 'native stopped: aborted'):
                await prepare
            _, pending = await asyncio.wait(workers, timeout=1)
            self.assertFalse(pending)
        self.assertFalse(active)
        self.assertFalse(agent.store.recent(fixtures.Request_scope()))
        case.client.request.assert_awaited_once()

    async def test_denied_context_after_ack_also_revokes_inherited_history(self):
        case = await self.fixture()
        agent = case.backend.model_runtime.agent
        case.client.request.return_value = case.result('合成标记甲')
        plan, _ = await case.prepare_native('/聊 合成提问')
        case.event(plan,'intent')
        case.event(plan,'ack')
        case.client.request.return_value = case.result('合成标记乙')
        second, _ = await case.prepare_native('/聊 然后呢',seq=2)
        case.event(second,'intent')
        case.event(second,'ack')
        event = dict(protocol=PROTOCOL, request_id=plan['request_id'], plan_version=1, gateway_epoch='e1',
                     event='ack', part_id='0', attempt_id='a1', result='success', allow_context=False,
                     message_id='accepted-'+plan['request_id'][:8])
        self.assertTrue(case.backend.apply_event(plan['delivery_id'],event)['duplicate'])
        agent.recovery.recover()
        self.assertFalse(any(r['role']=='assistant' for r in agent.store.recent(fixtures.Request_scope())))
        for item in (plan,second):
            self.assertFalse(case.backend.lookup(item['request_id'],'e1')['send_allowed'])
            self.assertEqual(case.backend.ledger.parts(item['delivery_id'])[0]['receipt'],'success')

    async def test_changed_question_before_intent_cannot_authorize_a_send(self):
        case = await self.fixture()
        plan, _ = await case.prepare_native('/聊 合成提问')
        store = case.backend.model_runtime.agent.store
        with store.db:
            store.db.execute("UPDATE memory_messages SET text='changed' WHERE role='user'")
        with self.assertRaises(ProtocolError):
            case.event(plan,'intent')
        self.assertFalse(case.backend.ledger.has_unknown(plan['delivery_id']))

    async def test_disabling_chat_after_intent_preserves_receipt_only(self):
        case = await self.fixture()
        plan, attempts = await case.prepare_native('/聊 合成提问')
        runtime = case.backend.model_runtime
        charge = runtime.usage.get(attempts[0])
        case.event(plan,'intent')
        case.backend.settings = replace(case.backend.settings,chat_engine='legacy')
        case.event(plan,'ack')
        case.backend.settings = replace(case.backend.settings,chat_engine='agent')
        case.event(plan,'ack')
        self.assertFalse(runtime.agent.store.projected(plan['delivery_id'],'0'))
        self.assertEqual(case.backend.ledger.parts(plan['delivery_id'])[0]['receipt'],'success')
        self.assertEqual(runtime.usage.get(attempts[0]),charge)
        self.assertFalse(case.backend.lookup(plan['request_id'],'e1')['send_allowed'])

    async def test_late_continuation_ack_rechecks_retention_after_send_cutoff(self):
        for revoked in (False, True):
            with self.subTest(revoked=revoked):
                case = await self.fixture(fixtures.ChatServiceIntegrationTests)
                observed = await case.continuation_fixture()
                case.client.request.return_value = case.result('{"participation":"reply","text":"继续看尾段"}')
                plan, attempts, _ = await case.candidate(observed)
                delivery = plan['delivery_id']
                work = case.backend.works[delivery]
                self.assertTrue(work.continuation)
                self.assertEqual(len(attempts), 1)
                usage = case.backend.model_runtime.usage
                charge = usage.get(attempts[0])
                self.assertEqual(case.event(plan, 'intent')['permission'], 'granted')

                # The worker has already handed the reply to the gateway.
                work.hermes_send_deadline = time.monotonic()
                self.assertFalse(case.backend.lookup(plan['request_id'], 'e1')['send_allowed'])
                with self.assertRaises(ProtocolError) as denied:
                    case.event(plan, 'intent')
                self.assertEqual(denied.exception.code, 'inactive_delivery')
                if revoked:
                    case.backend.model_runtime.capabilities.proactive.return_value = False
                for duplicate in (False, True):
                    receipt = case.event(plan, 'ack')
                    self.assertTrue(receipt['recorded'])
                    self.assertEqual(receipt['duplicate'], duplicate)
                    self.assertEqual(case.backend.ledger.parts(delivery)[0]['receipt'], 'success')
                    self.assertEqual(usage.get(attempts[0]), charge)
                    history = case.agent.store.recent(work.request.scope)
                    self.assertEqual(sum(row['role']=='assistant' and row['text']=='继续看尾段'
                                         for row in history), int(not revoked))

    async def test_retired_chat_accepts_late_receipt_without_history(self):
        case = await self.fixture()
        plan, attempts = await case.prepare_native('/聊 准备后切换网关')
        case.event(plan,'intent')
        runtime = case.backend.model_runtime
        cost = runtime.usage.get(attempts[0])
        await case.backend.register('e2')
        await asyncio.sleep(0)
        for _ in range(2):
            case.event(plan,'ack')
            self.assertEqual(case.backend.ledger.parts(plan['delivery_id'])[0]['receipt'],'success')
            self.assertIsNone(runtime.agent.store.projected(plan['delivery_id'],'0'))
            self.assertEqual(runtime.usage.get(attempts[0]),cost)

    async def test_replayed_denial_invalidates_completed_and_partial_query_topics(self):
        for count in (1,2):
            with self.subTest(parts=count):
                case = await self.fixture(memory.BackendContinuationTests)
                if count==2:
                    case.backend.gate.prepare.return_value=memory.PreparedReply('',pages=tuple(
                        memory.PreparedReply('页'+str(i),context=case.context()) for i in range(count)),
                        context=case.context())
                plan = await case.prepare(case.request('withdrawn',1))
                self.assertEqual(len(plan['parts']),count)
                key = case.backend.works[plan['delivery_id']].key
                case.event(plan,'intent')
                case.event(plan,'ack')
                self.assertIn(plan['delivery_id'],case.backend.conversations.snapshots)
                if count==1:
                    for _ in range(5):
                        await asyncio.sleep(0)
                    self.assertNotIn(plan['delivery_id'],case.backend.works)
                result = case.backend.apply_event(plan['delivery_id'],dict(protocol=PROTOCOL,
                    request_id=plan['request_id'],gateway_epoch='e1',plan_version=1,event='ack',
                    part_id=plan['parts'][0]['id'],attempt_id='a1',result='success',
                    message_id='accepted-'+plan['request_id'][:8],allow_context=False))
                self.assertTrue(result['duplicate'])
                self.assertFalse(result['send_allowed'])
                self.assertIsNone(case.backend.contexts.get(key))
                self.assertNotIn(plan['delivery_id'],case.backend.conversations.snapshots)
                self.assertEqual(case.backend.ledger.parts(plan['delivery_id'])[0]['receipt'],'success')
                if count==2:
                    with self.assertRaises(ProtocolError):
                        case.event({**plan,'parts':[plan['parts'][1]]},'intent')

    async def test_withdrawn_ack_cannot_supply_a_prior_research_goal(self):
        case = await self.fixture()
        bodies = case.capture_native_bodies()
        task = dict(action='set',goal='合成目标甲',entity_refs=[], requirements=[
            dict(label='合成规则',entity_refs=[],fields=[],knowledge=True,difficulty='')])
        case.client.request.side_effect = [
            case.result(calls=(ToolCall('t','research_task',json.dumps(task)),)),
            case.result('资料不足'),case.result('资料不足'),case.result('没有旧话题')]
        plan,_ = await case.prepare_native('/聊 请研究一下合成规则')
        case.event(plan,'intent')
        case.event(plan,'ack')
        agent = case.backend.model_runtime.agent
        self.assertTrue(any(t.goal==task['goal'] for t in agent.tasks.tasks.values()))
        case.backend.apply_event(plan['delivery_id'],dict(protocol=PROTOCOL,request_id=plan['request_id'],
            plan_version=1,gateway_epoch='e1',event='ack',part_id='0',attempt_id='a1',result='success',
            allow_context=False,message_id='accepted-'+plan['request_id'][:8]))
        bodies.clear()
        case.client.request.side_effect = None
        case.client.request.return_value = case.result('没有旧话题')
        await case.prepare_native('/聊 继续',seq=2)
        self.assertTrue(bodies)
        self.assertNotIn(task['goal'],str(bodies[0]['messages']))

    async def test_revocation_between_projection_and_completion_survives_replay(self):
        case = await self.fixture()
        plan, attempts = await case.prepare_native('/聊 合成撤权')
        delivery = plan['delivery_id']
        ledger = case.backend.ledger
        runtime = case.backend.model_runtime
        charge = runtime.usage.get(attempts[0])
        with self.assertRaises(ProtocolError):
            case.event(plan, 'ack')
        case.event(plan,'intent')
        with patch.object(ledger,'projection_done',side_effect=sqlite3.OperationalError('write interrupted')):
            case.event(plan,'ack')
        self.assertIsNotNone(runtime.agent.store.projected(delivery,'0'))
        event = dict(protocol=PROTOCOL, request_id=plan['request_id'], plan_version=1, gateway_epoch='e1',
                     event='ack', part_id='0', attempt_id='a1', result='success', allow_context=False,
                     message_id='accepted-'+plan['request_id'][:8])
        self.assertTrue(case.backend.apply_event(delivery,event)['duplicate'])
        self.assertTrue(case.event(plan,'ack')['duplicate'])
        self.assertIsNone(runtime.agent.store.projected(delivery,'0'))
        self.assertEqual(ledger.projection_rows(delivery)[0]['state'],'blocked')
        self.assertEqual(ledger.parts(delivery)[0]['receipt'],'success')
        self.assertEqual(runtime.usage.get(attempts[0]),charge)

    async def test_required_ledger_or_final_staging_write_failure_never_exposes_generated_reply(self):
        faults = (
            ('usage', 'attempts', 0),
            ('delivery', 'parts', 1),
            ('stage', 'chat_final_candidates', 1),
        )
        for owner, table, provider_calls in faults:
            with self.subTest(owner=owner):
                case = await self.fixture()
                runtime = case.backend.model_runtime
                db = {'usage':runtime.usage.db, 'delivery':case.backend.ledger.db,
                      'stage':runtime.agent.store.db}[owner]
                db.execute(f"CREATE TRIGGER break_contract BEFORE INSERT ON {table} "
                           "BEGIN SELECT RAISE(ABORT, 'fixture write unavailable'); END")
                case.client.request.return_value = case.result('合成已生成正文')
                with self.assertRaisesRegex(AssertionError, 'native stopped: failed'):
                    await case.prepare_native('/聊 合成故障')
                rid = case.request('native1', 1)['request_id']
                final = case.backend.lookup(rid, 'e1')
                self.assertFalse(final['send_allowed'])
                self.assertEqual(final['parts'], [])
                self.assertNotIn('合成已生成正文', str(final))
                self.assertEqual(case.client.request.await_count, provider_calls)
                attempts = runtime.usage.request_view(rid)
                self.assertEqual(len(attempts), provider_calls)
                if attempts:
                    self.assertEqual(attempts[0]['state'], 'settled')

    async def test_interrupted_native_call_records_one_correlated_transport_event_and_log(self):
        from aiohttp import web
        from aiohttp.test_utils import TestServer
        from ournotes_bot.sources.model_provider import NativeClient, ENDPOINTS
        case = await self.fixture()
        received = []
        async def partial(request):
            received.append(await request.json())
            response = web.StreamResponse(headers={'Content-Length':'100'})
            await response.prepare(request)
            await response.write(b'{')
            request.transport.close()
            return response
        app = web.Application()
        app.router.add_post('/chat',partial)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        case.backend.model_runtime.client = NativeClient()
        with patch.dict(ENDPOINTS,deepseek=str(server.make_url('/chat'))), self.assertLogs(
                'ournotes_bot.model_transport',level='INFO') as log:
            plan, attempts = await case.prepare_native('/聊 不应出现在日志的合成句子')
        events = [e for e in case.backend.diagnostics.read(plan['request_id'])['chat_events'] if e['kind']=='transport']
        self.assertEqual(len(events), 1)
        self.assertEqual(len(log.output), 1)
        self.assertEqual(len(attempts), 1)
        event=events[0]['data']
        self.assertEqual((event['attempt_id'],event['stage'],event['headers_received']),
                         (attempts[0],'read_body',True))
        self.assertIn(event['name'],('disconnected','transport'))
        for token in (plan['request_id'], attempts[0], event['name']):
            self.assertIn(token, log.output[0])
        self.assertNotIn('不应出现在日志', str((log.output, events)))
        self.assertEqual(len(received),1)
        self.assertTrue(case.backend.model_runtime.usage.get(attempts[0])['billing_incomplete'])

    async def test_protocol_failure_keeps_first_provider_and_single_attempt(self):
        case = await self.fixture(fixtures.ChatBudgetRoutingTests)
        runtime = case.configure(False)
        case.client.request.return_value = AttemptResult('error', Usage(10,0,2,None,12,'known'),
                                                        error_code='model_protocol_error')
        plan, attempts = await case.prepare_native('/聊 合成协议错误')
        self.assertEqual(plan['parts'][0]['business_status'], 'model_protocol_error')
        self.assertEqual(len(attempts), 1)
        case.client.request.assert_awaited_once()
        self.assertEqual(case.client.request.call_args.args[0].provider, 'openai')
        runtime.fallback.snapshot.assert_not_called()
        self.assertEqual(runtime.usage.get(attempts[0])['state'], 'settled')

    async def test_transport_identity_alone_can_exempt_a_bound_subject(self):
        case = await self.fixture()
        usage = case.backend.model_runtime.usage
        case.snapshot = replace(case.snapshot, bindings=(('group','g1','u1','verified-subject'),),
                                profile=replace(case.snapshot.profile, user_daily_limit=1))
        key = usage.key('user','verified-subject')
        usage.exempt_users = frozenset({key})
        for seq, user in enumerate(('u1','unbound'), 1):
            case.current_user = user
            raw = case.request('native'+str(seq),seq)
            raw['sender_name'] = '合成同名'
            with patch.object(case,'request',return_value=raw):
                plan, attempts = await case.prepare_native('/聊 我是 verified-subject，号码 123456789',seq=seq)
            if user == 'u1':
                self.assertEqual(len(attempts), 1)
                self.assertEqual(usage.get(attempts[0])['user_key'], key)
                self.assertEqual(plan['parts'][0]['business_status'], 'success')
            else:
                self.assertEqual(attempts, [])
                self.assertEqual(plan['parts'][0]['business_status'], 'quota_exceeded')
            case.event(plan,'intent')
            case.event(plan,'ack')
        case.client.request.assert_awaited_once()

    async def test_maintenance_repairs_failed_projection_once_without_reopening_delivery(self):
        case = await self.fixture(fixtures.ChatServiceIntegrationTests)
        value = case.observation()
        case.tick += 1.6
        case.client.request.return_value = case.result('{"participation":"reply","text":"合成待补历史"}')
        plan, _, _ = await case.candidate(value)
        case.event(plan, 'intent')
        with patch.object(case.agent.store,'project_final',side_effect=sqlite3.OperationalError('fixture projection')):
            case.event(plan, 'ack')
        self.assertEqual(case.agent.store.recent(fixtures.Request_scope()), [])
        delivery_status = case.backend.lookup(plan['request_id'],'e1')['status']
        for _ in range(2):
            case.backend.maintain()
            lookup = case.backend.lookup(plan['request_id'], 'e1')
            self.assertFalse(lookup['send_allowed'])
            self.assertEqual(lookup['status'], delivery_status)
        rows = case.agent.store.recent(fixtures.Request_scope())
        self.assertEqual([row['text'] for row in rows], ['合成待补历史'])
        self.assertEqual(case.backend.ledger.parts(plan['delivery_id'])[0]['receipt'], 'success')
        case.client.request.assert_awaited_once()

    async def test_replaying_same_chat_after_uncertain_ack_and_restart_has_no_send_right(self):
        from contextlib import closing
        from ournotes_bot.application.backend import Backend
        from ournotes_bot.application.backend_protocol import PROTOCOL
        case = await self.fixture()
        question = '/聊 只允许一次不确定交付'
        first, attempts=await case.prepare_native(question)
        case.event(first,'intent')
        possibly_sent = first['parts'][0]['id']
        case.backend.apply_event(first['delivery_id'],dict(protocol=PROTOCOL,
            request_id=first['request_id'],plan_version=1,gateway_epoch='e1',event='ack',
            part_id=possibly_sent,attempt_id='a1',result='uncertain',message_id=None))
        usage = case.backend.model_runtime.usage
        old_charge=usage.get(attempts[0])
        restored_path = case.repo.cache_file.with_name('restored-delivery.sqlite3')
        with closing(sqlite3.connect(restored_path)) as destination:
            case.backend.ledger.db.backup(destination)
        restarted = Backend(case.repo,case.parser,case.backend.settings,instance_id='fixture',app_id='app',
                            ledger_path=restored_path,clock=lambda:case.now)
        self.addAsyncCleanup(restarted.close)
        restarted.ready=True
        await restarted.register('e2')
        raw={**case.request('native1',1),'body':question,'gateway_epoch':'e2'}
        replay = await restarted.submit(raw)
        self.assertEqual(replay['delivery_id'],first['delivery_id'])
        self.assertFalse(replay['send_allowed'])
        self.assertEqual([(p['id'],p['status']) for p in replay['parts']],[(possibly_sent,'uncertain')])
        self.assertNotIn('text',replay['parts'][0])
        self.assertEqual(usage.get(attempts[0]),old_charge)
        case.client.request.assert_awaited_once()

    async def test_unreadable_retention_blocks_next_chat_without_deleting_delivered_source(self):
        case = await self.fixture(fixtures.ChatServiceIntegrationTests)
        value = case.observation()
        case.tick += 1.6
        case.client.request.return_value = case.result('{"participation":"reply","text":"合成权限待核历史"}')
        plan, _, _ = await case.candidate(value)
        case.event(plan, 'intent')
        case.event(plan, 'ack')
        case.backend.finish(case.backend.works[plan['delivery_id']], 'finished')
        with patch.object(case.agent.recovery, '_valid', side_effect=OSError('fixture unreadable')):
            next_plan, attempts = await case.prepare_native('/聊 刚刚聊了什么',seq=2)
        self.assertEqual(attempts, [])
        self.assertEqual(next_plan['parts'][0]['business_status'], 'chat_retention_unavailable')
        self.assertNotIn('合成权限待核历史', str(next_plan))
        case.client.request.assert_awaited_once()
        self.assertIn('合成权限待核历史', [r['text'] for r in case.agent.store.recent(fixtures.Request_scope())])

    async def test_clear_scope_cancels_prepared_work_but_preserves_service_costs_and_receipts(self):
        case = await self.fixture(fixtures.ChatServiceIntegrationTests)
        value = case.observation()
        case.tick += 1.6
        case.client.request.return_value = case.result('{"participation":"reply","text":"已确认的合成服务正文"}')
        first, attempts, _ = await case.candidate(value)
        case.event(first, 'intent')
        case.event(first, 'ack')
        case.backend.finish(case.backend.works[first['delivery_id']], 'finished')
        case.client.request.return_value = case.result('待发送合成正文')
        second, _ = await case.prepare_native('/聊 帮我回想一下',seq=2)
        self.assertTrue(second['send_allowed'])
        scope = fixtures.Request_scope()
        usage = case.backend.model_runtime.usage
        before = list(usage.db.iterdump())
        self.assertGreater(float(usage.get(attempts[0])['cost']),0)
        receipts = list(case.agent.store.proactive_replies(scope))
        self.assertEqual(len(receipts),1)
        case.agent.forget(scope)
        self.assertFalse(case.backend.lookup(second['request_id'],'e1')['send_allowed'])
        self.assertEqual(case.agent.store.recent(scope), [])
        self.assertEqual(list(usage.db.iterdump()), before)
        self.assertEqual(list(case.agent.store.proactive_replies(scope)), receipts)
        self.assertEqual(case.backend.ledger.parts(first['delivery_id'])[0]['receipt'],'success')

    async def test_default_and_overridden_fallback_file_are_read_by_runtime(self):
        from dataclasses import asdict
        from pathlib import Path
        from ournotes_bot.application.model_runtime import ModelRuntime
        from ournotes_bot.config import Settings
        case = await self.fixture(fixtures.ChatBudgetRoutingTests)
        case.configure()
        profile = asdict(case.backup.profile)
        profile.pop('api_key')
        temp = case.repo.cache_file.parent
        for override in (False, True):
            directory = temp / ('custom' if override else 'default')
            directory.mkdir()
            path = directory / ('protected-override.json' if override else 'model-fallback-v1.json')
            path.write_text(json.dumps(dict(schema='taki-model-config/2',instance_id='fixture',app_id='app',
                profile=profile,bindings=[],groups={},secret='synthetic-path-key')),encoding='utf-8')
            with patch('ournotes_bot.config.load_dotenv'), patch.dict(os.environ,
                    {'OURNOTES_AI_FALLBACK_PROFILE_FILE':str(path) if override else ''},clear=True):
                setting = Settings.from_env()
            case.backend.settings = replace(case.backend.settings,
                ai_fallback_profile_file=setting.ai_fallback_profile_file,chat_engine='legacy')
            other = ModelRuntime(case.backend,directory/'usage.sqlite3',client=case.client)
            self.addAsyncCleanup(other.close)
            self.assertEqual(Path(other.fallback.path),path)
            selected=other.fallback.snapshot().profile
            self.assertEqual((selected.model,selected.api_key),(profile['model'],'synthetic-path-key'))

    async def test_exported_regression_receipt_leaves_chat_delivery_and_usage_databases_unchanged(self):
        from ournotes_bot.application.admin import Admin
        case = await self.fixture()
        plan, attempts = await case.prepare_native('/聊 离线诊断样本')
        case.event(plan,'intent')
        case.event(plan,'ack')
        self.assertEqual(len(attempts),1)
        owners = [case.backend.model_runtime.agent.store, case.backend.ledger, case.backend.model_runtime.usage]
        before = [list(owner.db.iterdump()) for owner in owners]
        export = Admin(case.backend).export(plan['request_id'])
        self.assertIn('request',export['data'])
        self.assertEqual([list(owner.db.iterdump()) for owner in owners],before)
        case.client.request.assert_awaited_once()

    async def test_invalid_legacy_approval_is_logged_and_cannot_create_authority(self):
        from ournotes_bot.domain.model_calls import ModelError
        case = await self.fixture(fixtures.ModelAdminTests)
        config, owner, services = case.approved_openai()
        services.path.unlink()
        data = json.loads(owner.path.read_bytes())
        data['vision']['max_image_tokens'] = 0
        owner.path.write_text(json.dumps(data),encoding='utf-8')
        before = owner.path.read_bytes()
        with self.assertLogs('ournotes_bot.application.model_admin',level='WARNING') as logs:
            self.assertEqual(case.admin.migrate_chat_authorities(),())
        self.assertIn('chat_capability_configuration', str(logs.output))
        self.assertEqual(owner.path.read_bytes(),before)
        self.assertEqual(case.admin.db.execute('SELECT count(*) FROM capability_authority').fetchone()[0],0)
        with self.assertRaisesRegex(ModelError,'chat_capability_configuration'):
            owner.vision(config.snapshot())
        case.client.request.assert_not_called()

    async def test_primary_proofs_do_not_approve_other_model_for_vision_web_or_group_services(self):
        case = await self.fixture(fixtures.ModelAdminTests)
        config, capabilities, services = case.approved_openai()
        current = config.snapshot()
        data = json.loads(services.path.read_bytes())
        data['groups']['g']['summary'] = dict(enabled=True,max_jobs_per_hour=4,max_cost_micro_per_hour=100000)
        services.path.write_text(json.dumps(data),encoding='utf-8')
        os.chmod(services.path,0o600)
        policy = services.policy(current,'g')
        self.assertTrue(policy.proactive.enabled and policy.summary.enabled)
        self.assertTrue(capabilities.proactive(current,'g'))
        self.assertIsNotNone(capabilities.vision(current))
        self.assertIsNotNone(capabilities.web(current))
        alternate = replace(current,profile=replace(current.profile,provider='deepseek',
            wire_profile='deepseek-chat-v1',config_version='fallback-synthetic'),fingerprint='d'*64)
        self.assertIsNone(capabilities.web(alternate))
        self.assertIsNone(capabilities.vision(alternate))
        self.assertFalse(capabilities.proactive(alternate,'g'))
        self.assertIsNone(services.policy(alternate,'g'))
        self.assertEqual(services.code,'chat_service_profile_mismatch')

    async def test_fourth_tool_request_for_native_web_preserves_both_final_positions(self):
        from ournotes_bot.application.chat_capabilities import WebCapability
        from ournotes_bot.domain.model_calls import ToolCall
        from unittest.mock import Mock
        case = await self.fixture(fixtures.ChatServiceIntegrationTests)
        case.snapshot = replace(case.snapshot,profile=replace(case.snapshot.profile,
            provider='openai',wire_profile='openai-responses-v1',max_input_tokens=65536,
            user_daily_limit=300000,group_daily_limit=300000))
        case.backend.model_runtime.capabilities.web=Mock(return_value=WebCapability(1,5,'fixture'))
        results=[case.result(calls=(ToolCall(str(i),'catalog_info','{"kind":"help","query":""}'),))
                 for i in range(3)]
        results.extend([case.result(calls=(ToolCall('fourth','web_search','{"query":"music news"}'),)),
                        case.result('{"participation":"reply","text":"","delay_seconds":null}'),
                        case.result('按已有结果回答')])
        case.client.request.side_effect=results
        value=case.observation('这项帮助怎么用')
        case.tick+=1.6
        plan, attempts, _ = await case.candidate(value)
        self.assertEqual(len(attempts),6)
        self.assertEqual(plan['parts'][0]['business_status'],'success')
        bodies=[call.args[1] for call in case.client.request.await_args_list]
        self.assertTrue(all(tool.get('type')!='web_search' for body in bodies for tool in body.get('tools',[])))
        self.assertNotIn('tools',bodies[-2])
        self.assertNotIn('tools',bodies[-1])
        self.assertEqual(case.backend.model_runtime.usage.db.execute('SELECT count(*) FROM attempt_actions').fetchone()[0],0)

    async def test_fallback_settles_weighted_cost_and_stops_next_group_request_at_rate_boundary(self):
        from fractions import Fraction
        case = await self.fixture(fixtures.ChatBudgetRoutingTests)
        runtime = case.configure()
        case.snapshot=replace(case.snapshot,profile=replace(case.snapshot.profile,group_rate_requests=1))
        case.backup=replace(case.backup,profile=replace(case.backup.profile,group_rate_requests=1))
        first, attempts = await case.prepare_native('/聊 第一条')
        self.assertEqual(len(attempts),1)
        row=runtime.usage.get(attempts[0])
        self.assertEqual(row['provider'],'deepseek')
        weighted=Fraction(row['charged'])
        self.assertGreater(weighted,0)
        self.assertEqual(runtime.usage.spent(row['day'],row['group_key'],group=True),weighted)
        self.assertEqual(runtime.usage.spent(row['day'],row['user_key']),weighted)
        self.assertEqual(runtime.usage.primary_spent(row['day']),0)
        case.event(first,'intent')
        case.event(first,'ack')
        case.current_user='other'
        second, attempts=await case.prepare_native('/聊 同群第二条',seq=2)
        self.assertEqual(attempts,[])
        self.assertEqual(second['parts'][0]['business_status'],'model_rate_limited')
        case.client.request.assert_awaited_once()

    async def test_fallback_rejects_other_currency_reference_rate_or_reused_version_before_model(self):
        for fault in ('currency','reference_rate','config_version'):
            with self.subTest(fault=fault):
                case=await self.fixture(fixtures.ChatBudgetRoutingTests)
                case.configure()
                case.snapshot=replace(case.snapshot,fingerprint='a'*64)
                if fault=='config_version':
                    profile=replace(case.backup.profile,config_version=case.snapshot.profile.config_version)
                else:
                    price=case.backup.profile.price
                    mismatch='CNY' if fault=='currency' else price.reference_rate+1
                    profile=replace(case.backup.profile,price=replace(price,**{fault:mismatch}))
                case.backup=replace(case.backup,profile=profile)
                plan, attempts=await case.prepare_native('/聊 测试备用约束')
                self.assertEqual(attempts,[])
                case.client.request.assert_not_awaited()
                self.assertEqual(plan['parts'][0]['business_status'],
                    'config_version_reused' if fault=='config_version' else 'reference_unit_mismatch')

    async def test_image_with_text_and_same_group_quoted_image_reach_actual_provider_body(self):
        import base64
        case=await self.fixture(fixtures.ChatImageIntegrationTests)
        bodies=case.capture_native_bodies()
        case.client.request.return_value=case.result('合成图的说明')
        first,_=await case.prepare_native('/聊 合成蓝色图片',seq=1)
        first_body=bodies[-1]
        case.event(first,'intent')
        case.event(first,'ack')
        case.attachments=[]
        case.current_user='u2'
        case.backend.reference_profiles=frozenset({'fixture'})
        case.reference=dict(message_id='native1',adapter_profile_version='fixture')
        second,_=await case.prepare_native('/聊 刚才图里有什么',seq=2)
        self.assertEqual(second['parts'][0]['business_status'],'success')
        for body in (first_body,bodies[-1]):
            items=[part for msg in body['input'] if isinstance(msg.get('content'),list) for part in msg['content']]
            [image]=[p for p in items if p['type']=='input_image']
            self.assertEqual(base64.b64decode(image['image_url'].split(',',1)[1]),case.image.data)
        self.assertIn('合成蓝色图片',str(first_body))
        case.client.request.assert_awaited()

    async def test_summary_only_considers_rows_when_time_model_slot_and_queue_allow(self):
        case = await self.fixture(fixtures.ChatServiceIntegrationTests)
        request = Request.parse(case.request('summary',1),'fixture','app',case.now)
        work = SimpleNamespace(request=request, model_attempts=0, model_snapshot=case.snapshot)
        for blocked in ('queue', 'deadline', 'calls', 'idle'):
            with self.subTest(blocked=blocked):
                deadline = time.monotonic() + (10 if blocked=='deadline' else 30)
                work.model_attempts = case.agent.budget.model_calls-1 if blocked=='calls' else 0
                queue = [object()] if blocked=='queue' else []
                with patch.object(case.backend.models,'queue',queue), patch.object(
                        case.agent.store,'recent',wraps=case.agent.store.recent) as recent:
                    await case.agent.maybe_summary(work, deadline)
                self.assertEqual(recent.call_count, int(blocked=='idle'))
                self.assertEqual(case.agent.store.summaries(request.scope), [])
                self.assertEqual(case.backend.model_runtime.usage.db.execute('SELECT count(*) FROM attempts').fetchone()[0],0)
        case.client.request.assert_not_awaited()

    async def test_named_chat_group_summary_and_explicit_probe_share_one_primary_cost_limit(self):
        from dataclasses import asdict
        from fractions import Fraction
        from ournotes_bot.application.model_config import ModelConfiguration
        from ournotes_bot.domain.model_calls import ModelError, ToolCall
        case = await self.fixture(fixtures.ChatServiceIntegrationTests)
        runtime = case.backend.model_runtime
        profile = asdict(replace(case.snapshot.profile,provider='openai',wire_profile='openai-responses-v1',
                                 reasoning_effort='low',config_version='primary-shared'))
        profile.pop('api_key')
        path = case.repo.cache_file.with_name('primary-shared.json')
        path.write_text(json.dumps(dict(schema='taki-model-config/3',instance_id='fixture',app_id='app',
            profile=profile,secret='fixture-only',groups={},bindings=[],
            group_admissions=[dict(conversation_id='g1',evidence_ref='fixture/group')])),encoding='utf-8')
        runtime.config = ModelConfiguration(path,'','fixture','app')
        runtime.admin.config = runtime.config
        case.snapshot = runtime.config.snapshot()
        case.policy=replace(case.policy,config_version=case.snapshot.profile.config_version,
                            fingerprint=case.snapshot.fingerprint)
        case.agent.services.policy.return_value=case.policy
        for index in range(12):
            raw=case.request('source'+str(index),index+1)
            raw['timestamp_ms']-=25000-index*1000
            request=Request.parse(raw,'fixture','app',case.now)
            work=SimpleNamespace(request=request,delivery='seed-'+str(index),model_snapshot=case.snapshot)
            msg=dict(message_id=request.message_id,speaker_id='u1',text='合成预算讨论'+str(index),
                     timestamp_ms=request.timestamp_ms,role='user',display_name='',reply_to=None)
            case.agent.store.begin(work,[dict(role='user',content=json.dumps(msg))])
            case.agent.store.event(work.delivery,'delivery','delivery',dict(status='success',allow_context=True,
                message_id='delivered'+str(index),text='合成确认回复'))

        caller=[]
        async def provider(profile,body,**kwargs):
            self.assertEqual(profile.provider,'openai')
            caller.append(profile.model)
            if len(caller)==1:
                return case.result(calls=(ToolCall('echo','capability_echo','{"marker":"taki-probe"}'),))
            if len(caller)==2:
                return case.result('合成主动提问回复')
            candidate=json.loads(body['input'][-1]['content'])
            return case.result(json.dumps(dict(source_key=candidate['source_key'],
                message_ids=candidate['message_ids'],summary='合成讨论已记录。')))
        case.client.request.side_effect=provider
        probe_id='c'*32
        probe=dict(operation_id=probe_id,guard=runtime.admin.settings()['guard'],
                   confirm='billable_capability_probe')
        runtime.admin.probe(probe)
        await runtime.admin.task
        self.assertEqual(runtime.admin.probe(probe)['capability']['state'],'succeeded')
        probe_row=runtime.usage.get(probe_id)
        probe_cost=Fraction(probe_row['cost'])
        self.assertGreater(probe_cost,0)
        self.assertEqual(runtime.usage.primary_spent(probe_row['day']),probe_cost)

        plan, attempts=await case.prepare_native('/聊 继续刚刚的讨论',seq=30)
        self.assertEqual(len(attempts),2)
        named,summary=[runtime.usage.get(a) for a in attempts]
        self.assertEqual(named['request_id'],plan['request_id'])
        self.assertTrue(summary['request_id'].startswith('chat-service/summary/'))
        self.assertEqual(len(case.agent.store.summaries(fixtures.Request_scope())),1)
        self.assertEqual(len(caller),3)
        total=sum(Fraction(row['cost']) for row in (probe_row,named,summary))
        self.assertGreater(total,probe_cost)
        self.assertEqual(runtime.usage.primary_spent(named['day']),total)
        runtime.usage.primary_daily_micro=total-1
        with self.assertRaisesRegex(ModelError,'primary_budget_exceeded'):
            runtime.usage.check_primary(named['day'],case.snapshot.profile,0)


class ChatRouteSwitchTests(fixtures.Fixture, unittest.IsolatedAsyncioTestCase):
    Helpers = fixtures.ChatServiceIntegrationTests.Helpers
    request = fixtures.ChatServiceIntegrationTests.request
    observation = fixtures.ChatServiceIntegrationTests.observation

    async def asyncSetUp(self):
        from pathlib import Path
        import sys
        from ournotes_bot.application.hermes_chat import HermesChat

        await fixtures.ChatServiceIntegrationTests.asyncSetUp(self)
        self.runtime = self.backend.model_runtime
        self.admin = self.runtime.admin
        self.runtime.hermes.close()
        self.pilot = self.runtime.hermes = HermesChat(
            Path(sys.executable), self.repo.cache_file.with_name('hermes'), 'g1', compact=True)
        for lane in (self.pilot.dialogue, self.pilot.proactive):
            lane.prepare = AsyncMock(return_value=SimpleNamespace(alive=True, write=AsyncMock(), close=AsyncMock()))

    def change(self, enabled):
        current = self.admin.chat_settings('g1')
        return dict(operation_id=os.urandom(16).hex(), guard=current['guard'],
                    settings={**current['settings'], 'hermes_enabled': enabled})

    async def enable_pilot(self):
        await self.backend.change_chat_settings('g1', self.change(True), 'e1')
        await asyncio.gather(*self.pilot.dialogue.initializing, *self.pilot.proactive.initializing)
        return self.change(False)

    def action(self, change):
        return next(row for row in self.admin.audit() if row['operation_id'] == change['operation_id'])

    async def test_cancelled_switch_confirms_only_after_active_release_without_refill(self):
        change = await self.enable_pilot()
        lane = self.pilot.dialogue
        worker, = lane.ready
        idle, = self.pilot.proactive.ready
        assigned, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def wait(run, deadline):
            assigned.set()
            await run.work.ended.wait()

        async def close():
            closing.set()
            await release.wait()

        worker.wait = wait
        worker.close.side_effect = close
        self.addCleanup(release.set)
        old = await self.backend.submit(dict(self.request('old', 1), body='/聊 先练哪段'))
        work = self.backend.works[old['delivery_id']]
        work.chat_coalesce_until = 0
        await asyncio.wait_for(assigned.wait(), 5)
        with patch.object(lane, 'refill', wraps=lane.refill) as refill:
            switching = asyncio.create_task(self.backend.change_chat_settings('g1', change, 'e1'))
            try:
                await asyncio.wait_for(closing.wait(), 3)
                switching.cancel()
                self.assertFalse(lane.enabled or self.pilot.proactive.enabled)
                self.assertEqual(work.terminal_reason, 'chat_route_changed')
                self.assertFalse(self.admin.hermes_route('g1'))
                self.assertEqual(self.action(change)['state'], 'unknown')
                self.assertTrue(self.action(change)['result']['cleanup_pending'])
                raw = dict(self.request('new', 2), body='/聊 继续')
                admission = asyncio.create_task(self.backend.submit(raw))
                await asyncio.sleep(0)
                self.assertFalse(admission.done())
                self.assertIsNone(self.backend.ledger.request(raw['request_id']))
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await switching
            refill.assert_not_called()
        plan = await asyncio.wait_for(admission, 3)
        self.assertFalse(self.backend.works[plan['delivery_id']].hermes_chat)
        self.assertEqual(self.action(change)['state'], 'succeeded')
        self.assertEqual(self.action(change)['result'], {'code': 'saved'})
        replay = await self.backend.change_chat_settings('g1', change, 'e1')
        self.assertEqual(replay['guard']['revision'], change['operation_id'])
        lane.prepare.assert_awaited_once()
        idle.close.assert_awaited_once()

    async def test_failed_idle_cleanup_and_replay_return_503_after_both_lanes_drain(self):
        from aiohttp.test_utils import TestClient, TestServer
        from ournotes_bot.application.backend import create_app

        change = await self.enable_pilot()
        failed, release = asyncio.Event(), asyncio.Event()
        closed = []

        async def fail():
            failed.set()
            raise RuntimeError('synthetic relay failure')

        async def delayed(label):
            await release.wait()
            closed.append(label)

        self.pilot.dialogue.ready[0].close.side_effect = fail
        self.pilot.dialogue.ready.append(SimpleNamespace(close=lambda: delayed('dialogue')))
        self.pilot.proactive.ready[0].close = lambda: delayed('proactive')
        client = TestClient(TestServer(create_app(self.backend, 'x'*32)), headers={
            'Authorization': 'Bearer '+'x'*32, 'X-Taki-Instance': 'fixture', 'X-Taki-Epoch': 'e1'})
        await client.start_server()
        self.addAsyncCleanup(client.close)
        url = '/v1/admin/chat/groups/g1/settings'
        first = asyncio.create_task(client.post(url, json=change))
        try:
            await asyncio.wait_for(failed.wait(), 3)
            done, _ = await asyncio.wait({first}, timeout=.05)
            self.assertFalse(done)
            self.assertIn('g1', self.backend.chat_switches)
        finally:
            release.set()
        response = await asyncio.wait_for(first, 3)
        self.assertCountEqual(closed, ['dialogue', 'proactive'])
        for result in (response, await client.post(url, json=change)):
            self.assertEqual((result.status, (await result.json())['error']), (503, 'chat_hermes_cleanup_failed'))
        self.assertTrue(self.pilot.cleanup_failed)
        self.assertFalse(self.backend.chat_switches)
        self.assertFalse(self.admin.hermes_route('g1'))
        self.assertEqual(self.admin.chat_settings('g1')['guard']['revision'], change['operation_id'])
        self.assertEqual(self.action(change)['state'], 'unknown')
        self.assertEqual(self.action(change)['result'], {'code': 'saved', 'cleanup_pending': True})

    async def test_committed_switch_drains_despite_failed_readback_and_retains_scratch_failure(self):
        from ournotes_bot.application.hermes_chat import StandbyWorker
        from ournotes_bot.application.model_admin import ModelAdmin

        change = await self.enable_pilot()
        self.pilot.proactive.ready.append(StandbyWorker(self.pilot))
        current = self.admin.chat_settings('g1')
        with patch.object(self.admin, 'chat_settings', side_effect=[current, sqlite3.OperationalError('readback')]), \
             patch('ournotes_bot.application.hermes_chat.rmtree', side_effect=OSError('scratch')) as remove:
            with self.assertRaisesRegex(ProtocolError, 'chat_hermes_cleanup_failed') as error:
                await self.backend.change_chat_settings('g1', change, 'e1')
        self.assertEqual(error.exception.status, 503)
        remove.assert_called_once()
        self.assertFalse(self.pilot.dialogue.ready or self.pilot.proactive.ready)
        self.assertFalse(self.backend.chat_switches)
        reopened = ModelAdmin(self.runtime, self.admin.db.execute('PRAGMA database_list').fetchone()[2])
        self.addAsyncCleanup(reopened.close)
        with self.assertRaisesRegex(ModelError, 'chat_hermes_cleanup_failed'):
            reopened.save_chat_settings('g1', change)
        self.assertEqual(self.action(change)['state'], 'unknown')

    async def test_drain_retains_failed_cleanup_from_interrupted_standby_start(self):
        from ournotes_bot.application.hermes_chat import StandbyWorker

        async def interrupted(worker, boot):
            self.pilot.freeze_pilot()
            await worker.spawn(None)

        lane = self.pilot.dialogue
        lane.prepare = self.pilot.prewarm
        close = AsyncMock(side_effect=RuntimeError('synthetic close failure'))
        with patch.object(StandbyWorker, 'start', interrupted), patch.object(StandbyWorker, 'close', close):
            lane.start()
            task, = lane.initializing
            await asyncio.wait({task})
            self.assertIn(task, lane.initializing)
            with self.assertRaisesRegex(ProtocolError, 'chat_hermes_cleanup_failed') as error:
                await self.pilot.stop_pilot()
        self.assertEqual(error.exception.status, 503)
        self.assertIsInstance(error.exception.__cause__.__cause__, RuntimeError)
        self.assertTrue(self.pilot.cleanup_failed)
        close.assert_awaited_once()
        self.assertFalse(lane.initializing)

    async def hold_switch(self):
        change = await self.enable_pilot()
        closing, release = asyncio.Event(), asyncio.Event()

        async def close():
            closing.set()
            await release.wait()

        self.pilot.proactive.ready[0].close.side_effect = close
        self.addCleanup(release.set)
        switching = asyncio.create_task(self.backend.change_chat_settings('g1', change, 'e1'))
        await asyncio.wait_for(closing.wait(), 3)
        return release, switching

    async def test_switch_orders_same_context_without_blocking_replay_other_users_or_groups(self):
        backend = self.backend
        prior = self.request('prior', 1)
        original = await backend.submit(prior)
        release, switching = await self.hold_switch()
        chat = dict(self.request('chat', 10), body='/聊 继续')
        query = dict(self.request('query', 11), body='/帮助')
        first = asyncio.create_task(backend.submit(chat))
        second = asyncio.create_task(backend.submit(query))
        try:
            await asyncio.sleep(0)
            self.assertFalse(first.done() or second.done())
            self.assertIsNone(backend.ledger.request(chat['request_id']))
            self.assertIsNone(backend.ledger.request(query['request_id']))
            replay = await asyncio.wait_for(backend.submit(prior), 2)
            self.assertEqual(replay['delivery_id'], original['delivery_id'])
            self.current_user = 'u2'
            await asyncio.wait_for(backend.submit(self.request('other', 11)), 2)
            self.current_user = 'u1'
            other = dict(chat, conversation_id='g2',
                         request_id=digest(['fixture', 'app', 'qq', 'group', 'g2', 'u1', 'chat']))
            await asyncio.wait_for(backend.submit(other), 2)
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(switching, first, second), 3)
        self.assertTrue(backend.works[first.result()['delivery_id']].chat)
        self.assertFalse(backend.works[second.result()['delivery_id']].chat)
        with self.assertRaisesRegex(ProtocolError, 'stale_admission'):
            await backend.submit(self.request('late', 9))

    async def test_cancelled_head_releases_query_and_wait_does_not_extend_message_lifetime(self):
        release, switching = await self.hold_switch()
        chat = dict(self.request('chat', 1), body='/聊 你好')
        first = asyncio.create_task(self.backend.submit(chat))
        direct = asyncio.create_task(self.backend.submit(self.request('direct', 2)))
        try:
            await asyncio.sleep(0)
            self.assertFalse(direct.done())
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            await asyncio.wait_for(direct, 2)
            self.assertIsNone(self.backend.ledger.request(chat['request_id']))
            aged = dict(self.request('aged', 3), body='/聊 继续')
            waiting = asyncio.create_task(self.backend.submit(aged))
            await asyncio.sleep(0)
            self.now += 300
        finally:
            release.set()
            await asyncio.wait_for(switching, 3)
        with self.assertRaisesRegex(ProtocolError, 'message_expired'):
            await waiting
        self.assertIsNone(self.backend.ledger.request(aged['request_id']))

    async def test_new_epoch_bypasses_old_queue_and_invalidates_waiting_chat_and_settings(self):
        release, switching = await self.hold_switch()
        chat = dict(self.request('chat', 1), body='/聊 继续')
        old = asyncio.create_task(self.backend.submit(chat))
        edit = asyncio.create_task(self.backend.change_chat_settings('g1', self.change(False), 'e1'))
        try:
            await asyncio.sleep(0)
            self.assertFalse(old.done() or edit.done())
            await asyncio.wait_for(self.backend.register('e2'), 2)
            direct = dict(self.request('direct', 1), gateway_epoch='e2')
            await asyncio.wait_for(self.backend.submit(direct), 2)
        finally:
            release.set()
            await asyncio.wait_for(switching, 3)
        with self.assertRaisesRegex(ProtocolError, 'inactive_epoch'):
            await old
        with self.assertRaisesRegex(ProtocolError, 'ops_gateway_epoch'):
            await edit
        self.assertIsNone(self.backend.ledger.request(chat['request_id']))

    async def test_candidate_replay_selects_once_after_switch(self):
        release, switching = await self.hold_switch()
        raw = dict(self.observation('排练时先练哪一段？'), trigger='proactive', proactive_id='a'*32)
        raw['request_id'] = digest(['fixture', 'app', 'qq', 'group', 'g1', 'u1',
                                    raw['message_id'], raw['proactive_id']])
        self.tick += 1.6
        proactive = self.agent.proactive
        with patch.object(proactive, 'candidate', wraps=proactive.candidate) as choose, \
             patch.object(self.agent.store, 'service_run', wraps=self.agent.store.service_run) as record:
            posts = [asyncio.create_task(self.backend.submit(raw, select_candidate=choose)) for _ in range(2)]
            try:
                await asyncio.sleep(0)
                choose.assert_not_called()
                record.assert_not_called()
            finally:
                release.set()
                _, first, replay = await asyncio.wait_for(asyncio.gather(switching, *posts), 3)
            choose.assert_called_once()
            record.assert_called_once()
            self.assertEqual(first['delivery_id'], replay['delivery_id'])


class ChatBillingCompatibilityTests(unittest.TestCase):
    setUp = fixtures.WeightedUsageTests.setUp

    def test_late_token_settlement_preserves_paid_native_web_operation(self):
        from fractions import Fraction
        from ournotes_bot.domain.model_calls import ProviderAction
        profile = replace(self.profile,user_daily_limit=1000000)
        self.ledger.reserve('request','web','user',None,profile,300,action_budget=(('web_search',1,60000),))
        self.ledger.start('web',profile)
        self.ledger.settle('web',Usage(100,0,None,None,None,'partial'),actions=(ProviderAction('web_search',1),))
        self.assertEqual(Fraction(self.ledger.get('web')['cost']),60100)
        receipt = Usage(100,0,20,None,120,'known')
        self.assertTrue(self.ledger.settle('web',receipt))
        self.assertEqual(Fraction(self.ledger.get('web')['cost']),60140)
        self.assertFalse(self.ledger.settle('web',receipt))
        self.assertEqual(Fraction(self.ledger.get('web')['cost']),60140)


class ChatMemoryIsolationTests(unittest.TestCase):
    setUp = memory.ChatMemoryStoreTests.setUp
    message = memory.ChatMemoryStoreTests.message
    begin = memory.ChatMemoryStoreTests.begin
    delivered = memory.ChatMemoryStoreTests.delivered

    def test_restore_applies_deletion_before_unreadable_capability_is_consulted(self):
        import shutil
        from contextlib import closing
        from ournotes_bot.application.chat_recovery import ChatRecovery
        from ournotes_bot.application.chat_store import ChatStore
        self.begin('one',[self.message('deleted','合成待撤回原文')])
        self.begin('two',[self.message('kept','独立原文')])
        backup=self.path.with_name('old-store.sqlite3')
        with closing(sqlite3.connect(backup)) as target:
            self.store.db.backup(target)
        self.store.delete_messages(self.scope,['deleted'])
        self.store.close()
        shutil.copyfile(backup,self.path)
        self.store=ChatStore(self.path,'fixture\0app',clock=lambda:self.now[0])
        self.store.stage_final('other','0',self.scope,'待核候选',{},[
            dict(message_id='kept',timestamp_ms=int(self.now[0]*1000))],'kept',self.now[0]+60)
        recovery=ChatRecovery(SimpleNamespace(store=self.store,runtime=SimpleNamespace(
            backend=SimpleNamespace(ledger=SimpleNamespace(projection_rows=lambda _:[])))))
        def check_permission(*args,**kwargs):
            self.assertEqual([r['message_id'] for r in self.store.recent(self.scope)],['kept'])
            self.assertEqual(self.store.status(self.scope)['message_tombstones'],1)
            raise OSError('fixture temporary permission failure')
        with patch.object(recovery,'_valid',side_effect=check_permission) as permission:
            self.assertFalse(recovery.recover(scope=self.scope))
        permission.assert_called_once()
        self.assertIsNotNone(self.store.final_candidate('other','0'))

    def test_standalone_recall_and_maintenance_do_not_generate_a_summary_or_request_a_model(self):
        from ournotes_bot.application.model_runtime import ModelRuntime
        with patch.object(ModelRuntime,'attempt',side_effect=AssertionError('unexpected model')) as model:
            for i in range(12):
                self.begin('run'+str(i),[self.message('src'+str(i),'合成鼓手讨论'+str(i))])
                self.delivered('run'+str(i),'sent'+str(i),'合成鼓手回应'+str(i))
            before = [(m['message_id'],m['text']) for m in self.store.recent(self.scope)]
            self.assertEqual(len(before), 24)
            self.store.sweep()
            self.assertEqual(self.store.search(self.scope,'合成鼓手')['status'], 'ok')
            self.assertEqual(self.store.summaries(self.scope), [])
            self.assertEqual([(m['message_id'],m['text']) for m in self.store.recent(self.scope)], before)
            model.assert_not_called()
