"""Offline receipt, projection and rollback boundaries for illustrated chat."""
import sqlite3
import unittest
from unittest.mock import patch

import test_chat_query_images as images
from ournotes_bot.application.backend_protocol import PROTOCOL, ProtocolError
from ournotes_bot.application.chat_recovery import ChatRecovery


class ChatFallbackRecovery(unittest.IsolatedAsyncioTestCase):
    answer = '蓝雨巷的旧卡片'

    async def asyncSetUp(self):
        self.case = images.ChatQueryImages()
        self.case.addCleanup = self.addCleanup
        self.case.addAsyncCleanup = self.addAsyncCleanup
        await self.case.asyncSetUp()
        self.backend = self.case.backend
        self.ledger = self.backend.ledger
        self.agent = self.backend.model_runtime.agent
        self.store = self.agent.store

    async def prepare(self, mode='fallback', seq=1):
        case = self.case
        replies = [case.result(self.answer)]
        if mode != 'text':
            replies.insert(0, case.result(calls=(case.call(),)))
        case.client.request.side_effect = replies
        plan, _ = await case.prepare_native('给我看看迷星叫的歌曲信息', seq=seq)
        self.assertEqual(plan['parts'][0]['kind'], 'text' if mode == 'text' else 'image')
        if mode == 'fallback':
            plan = case.event(plan, 'upload_failed')
            self.assertEqual(plan['parts'][0]['id'], '0:f')
        return plan

    def ack(self, plan, *, allow, result='success'):
        return self.backend.apply_event(plan['delivery_id'], dict(
            protocol=PROTOCOL, request_id=plan['request_id'], plan_version=1,
            gateway_epoch='e1', event='ack', part_id=plan['parts'][0]['id'],
            attempt_id='a1', result=result, allow_context=allow,
            message_id='accepted-'+plan['request_id'][:8] if result == 'success' else None))

    def receipt(self, plan):
        # The previous release joined on the stored wire part, with no alias for position.
        return dict(self.ledger.db.execute('''SELECT p.*,s.receipt,s.message,s.attempt FROM projections p
            JOIN parts s ON s.delivery=p.delivery AND s.id=p.part WHERE p.delivery=?''',
            (plan['delivery_id'],)).fetchone())

    async def test_failed_first_projection_recovers_once_by_the_persisted_receipt_key(self):
        for seq, mode in enumerate(('fallback', 'image', 'text'), 1):
            with self.subTest(mode=mode):
                plan = await self.prepare(mode, seq)
                delivery, part = plan['delivery_id'], plan['parts'][0]['id']
                usage = self.backend.model_runtime.usage
                original_usage = usage.request_view(plan['request_id'])
                self.case.event(plan, 'intent')
                with patch.object(self.store, 'project_final', side_effect=sqlite3.OperationalError):
                    self.case.event(plan, 'ack')
                receipt = self.receipt(plan)
                self.assertEqual((receipt['part'], receipt['state']), (part, 'pending'))
                self.assertEqual(self.store.final_candidate(delivery, part)['digest'], receipt['digest'])
                self.assertIsNone(self.store.projected(delivery, part))
                with patch.object(self.store, 'project_final', wraps=self.store.project_final) as project:
                    self.assertTrue(self.case.event(plan, 'ack')['duplicate'])
                    self.backend.maintain()
                    project.assert_called_once()
                self.assertEqual(self.receipt(plan), {**receipt, 'state': 'done'})
                self.assertEqual(usage.request_view(plan['request_id']), original_usage)
                self.assertEqual(self.store.projected(delivery, part)['message_id'], receipt['message'])
                self.assertIsNone(self.store.final_candidate(delivery, part))
                self.assertFalse(self.backend.lookup(plan['request_id'], 'e1')['send_allowed'])

    async def test_projection_committed_before_ledger_done_is_not_replayed_or_rebilled(self):
        plan = await self.prepare()
        delivery = plan['delivery_id']
        usage = self.backend.model_runtime.usage
        original_usage = usage.request_view(plan['request_id'])
        self.assertEqual(sum(a['state'] == 'settled' for a in original_usage), 2)
        with patch.object(self.ledger, 'projection_done', side_effect=sqlite3.OperationalError):
            self.case.acknowledge(plan)
        pending = self.receipt(plan)
        projected = self.store.projected(delivery, '0:f')
        self.assertEqual(pending['state'], 'pending')
        self.assertEqual((pending['part'], pending['attempt'], pending['message'], pending['acknowledged']),
                         ('0:f', 'a1', projected['message_id'], projected['created']))
        with patch.object(self.store, 'project_final', side_effect=AssertionError):
            ChatRecovery(self.agent).recover()
            self.assertTrue(self.ack(plan, allow=True)['duplicate'])
        self.assertEqual(self.receipt(plan), {**pending, 'state': 'done'})
        self.assertEqual(self.store.projected(delivery, '0:f'), projected)
        self.assertEqual(usage.request_view(plan['request_id']), original_usage)
        self.assertFalse(self.backend.lookup(plan['request_id'], 'e1')['send_allowed'])

    async def test_delayed_denial_removes_the_fallback_and_its_derived_reply(self):
        original = await self.prepare()
        self.case.acknowledge(original)
        bodies = self.case.capture_native_bodies()
        derived = '由旧卡片联想到的玻璃灯'
        self.case.client.request.side_effect = [self.case.result(derived), self.case.result('请再说一次')]
        follow, _ = await self.case.prepare_native('/聊 你刚才说了什么', seq=2)
        self.assertIn(self.answer, str(bodies[0]['messages']))
        self.case.acknowledge(follow)
        self.assertIsNotNone(self.store.projected(follow['delivery_id'], '0'))
        with patch.object(self.store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            self.assertTrue(self.ack(original, allow=False)['duplicate'])
        ChatRecovery(self.agent).recover()
        self.assertTrue(self.ack(original, allow=True)['duplicate'])
        self.assertTrue(self.ack(follow, allow=True)['duplicate'])
        next_plan, _ = await self.case.prepare_native('/聊 再说一次', seq=3)
        self.assertNotIn(self.answer, str(bodies[1]['messages']))
        self.assertNotIn(derived, str(bodies[1]['messages']))
        self.assertIsNone(self.store.projected(original['delivery_id'], '0:f'))
        self.assertIsNone(self.store.projected(follow['delivery_id'], '0'))
        self.case.acknowledge(next_plan)

    async def test_revoke_before_model_dispatch_cannot_use_a_previous_permission(self):
        plan = await self.prepare()
        self.case.acknowledge(plan)
        calls = self.case.client.request.await_count

        def allow(_):
            self.assertTrue(self.ack(plan, allow=False)['duplicate'])
            return True

        with patch.object(self.store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            follow, attempts = await self.case.prepare_native('/聊 你刚才说了什么', seq=2, allow=allow)
            self.assertEqual(len(attempts), 1)
            self.assertEqual(self.case.client.request.await_count, calls)
            self.assertFalse(follow['send_allowed'])
            charges = self.backend.model_runtime.usage.request_view(follow['request_id'])
            self.assertFalse(any(row['started_at'] is not None for row in charges))

    async def derived(self):
        original = await self.prepare()
        self.case.acknowledge(original)
        self.case.client.request.side_effect = [self.case.result('派生回复')]
        follow, _ = await self.case.prepare_native('/聊 你刚才说了什么', seq=2)
        self.assertIn(self.receipt(original)['message'], self.backend.works[follow['delivery_id']].memory_sources)
        return original, follow

    async def test_prepared_reply_requires_live_sources_before_send_intent(self):
        original, follow = await self.derived()
        with patch.object(self.store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            self.assertTrue(self.ack(original, allow=False)['duplicate'])
            self.assertFalse(self.backend.lookup(follow['request_id'], 'e1')['send_allowed'])
            with self.assertRaisesRegex(ProtocolError, 'inactive_delivery'):
                self.case.event(follow, 'intent')
            self.assertIsNone(self.receipt(follow)['attempt'])
        self.assertFalse(self.backend.lookup(follow['request_id'], 'e1')['send_allowed'])
        self.assertIsNone(self.store.final_candidate(follow['delivery_id'], '0'))

    async def test_already_granted_receipt_remains_durable_but_cannot_restore_context(self):
        original, follow = await self.derived()
        self.case.event(follow, 'intent')
        with patch.object(self.store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            self.ack(original, allow=False)
            self.assertFalse(self.ack(follow, allow=True)['duplicate'])
            self.assertEqual(self.receipt(follow)['receipt'], 'success')
            self.assertEqual(self.receipt(follow)['state'], 'blocked')
        self.assertTrue(self.ack(follow, allow=True)['duplicate'])
        self.assertIsNone(self.store.projected(follow['delivery_id'], '0'))

    async def test_retry_cannot_project_a_pending_reply_with_an_unresolved_denial(self):
        original, follow = await self.derived()
        with patch.object(self.store, 'project_final', side_effect=sqlite3.OperationalError):
            self.case.acknowledge(follow)
        self.assertEqual(self.receipt(follow)['state'], 'pending')
        with patch.object(self.store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            self.ack(original, allow=False)
            self.assertTrue(self.ack(follow, allow=True)['duplicate'])
            self.assertIsNone(self.store.projected(follow['delivery_id'], '0'))
        self.agent.recovery.recover()
        self.assertIsNone(self.store.projected(follow['delivery_id'], '0'))
        self.assertIsNone(self.store.final_candidate(follow['delivery_id'], '0'))

    async def cascade(self, failed_owner, failed_write):
        original = await self.prepare()
        self.case.acknowledge(original)
        follow = await self.prepare(seq=2)
        delivery = follow['delivery_id']
        self.assertIn(self.receipt(original)['message'], self.backend.works[delivery].memory_sources)
        self.case.event(follow, 'intent')
        with patch.object(failed_owner, failed_write, side_effect=sqlite3.OperationalError):
            self.case.event(follow, 'ack')
        receipt = self.receipt(follow)
        self.assertEqual((receipt['state'], receipt['part']), ('pending', '0:f'))
        self.ack(original, allow=False)
        self.agent.recovery.recover()
        self.assertIsNone(self.store.projected(delivery, '0:f'))
        self.assertIsNone(self.store.final_candidate(delivery, '0:f'))
        self.assertTrue(self.ack(follow, allow=True)['duplicate'])
        self.assertEqual(self.receipt(follow), {**receipt, 'state': 'blocked'})

    async def test_known_cascade_over_pending_candidate_is_not_a_gap(self):
        await self.cascade(self.store, 'project_final')

    async def test_known_cascade_over_pending_history_is_not_a_gap(self):
        await self.cascade(self.ledger, 'projection_done')

    async def test_cascade_before_the_first_fallback_intent_never_grants_a_send(self):
        original = await self.prepare()
        self.case.acknowledge(original)
        follow = await self.prepare(seq=2)
        self.assertIsNotNone(self.store.final_candidate(follow['delivery_id'], '0'))
        self.ack(original, allow=False)
        self.assertEqual(self.receipt(follow)['state'], 'blocked')
        with self.assertRaises(ProtocolError):
            self.case.event(follow, 'intent')
        self.assertIsNone(self.receipt(follow)['attempt'])

    async def test_cascade_cannot_resolve_a_preexisting_gap(self):
        original, follow = await self.derived()
        with patch.object(self.store, 'project_final', side_effect=sqlite3.OperationalError):
            self.case.acknowledge(follow)
        self.ledger.projection_done(follow['delivery_id'], '0', 'gap')
        self.ack(original, allow=False)
        self.assertIsNone(self.store.final_candidate(follow['delivery_id'], '0'))
        self.assertEqual(self.receipt(follow)['state'], 'gap')

    async def test_failed_revoke_is_scoped_and_direct_commands_do_not_need_chat_history(self):
        plan = await self.prepare()
        scope = self.backend.works[plan['delivery_id']].request.scope
        self.case.acknowledge(plan)
        with patch.object(self.store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            self.ack(plan, allow=False)
            self.assertFalse(self.agent.recovery.revocations_current(scope))
            self.assertTrue(self.agent.recovery.revocations_current({**scope, 'conversation_id': 'g2'}))
            direct, attempts = await self.case.prepare_native('/查曲 迷星叫', seq=2)
            self.assertFalse(attempts)
            self.assertTrue(direct['send_allowed'])
            self.case.acknowledge(direct)
        self.assertTrue(self.agent.recovery.revocations_current(scope))
        self.assertIsNone(self.store.projected(plan['delivery_id'], '0:f'))

    async def test_uncertain_fallback_cannot_be_replayed_or_converted_to_success(self):
        plan = await self.prepare()
        self.case.event(plan, 'intent')
        self.assertFalse(self.ack(plan, result='uncertain', allow=True)['duplicate'])
        self.assertTrue(self.ack(plan, result='uncertain', allow=True)['duplicate'])
        with self.assertRaisesRegex(ProtocolError, 'receipt_conflict'):
            self.ack(plan, allow=True)
        self.assertEqual(self.receipt(plan)['state'], 'blocked')
        self.assertIsNone(self.store.projected(plan['delivery_id'], '0:f'))
        self.assertIsNone(self.store.final_candidate(plan['delivery_id'], '0:f'))
        self.assertFalse(self.backend.lookup(plan['request_id'], 'e1')['send_allowed'])

    async def test_failed_revoke_still_matches_the_receipt_before_the_next_model_input(self):
        plan = await self.prepare()
        delivery = plan['delivery_id']
        self.case.acknowledge(plan)
        with patch.object(self.store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            self.assertTrue(self.ack(plan, allow=False)['duplicate'])
        receipt = self.receipt(plan)
        self.assertEqual((receipt['part'], receipt['state'], receipt['receipt']), ('0:f', 'blocked', 'success'))
        self.assertEqual(self.store.projected(delivery, receipt['part'])['digest'], receipt['digest'])
        bodies = self.case.capture_native_bodies()
        self.case.client.request.side_effect = [self.case.result('请再说一次')]
        next_plan, _ = await self.case.prepare_native('/聊 你刚才说了什么', seq=2)
        self.assertNotIn(self.answer, str(bodies[0]['messages']))
        self.assertIsNone(self.store.projected(delivery, '0:f'))
        self.assertTrue(self.case.event(plan, 'ack')['duplicate'])
        self.assertEqual(self.receipt(plan)['state'], 'blocked')
        self.case.acknowledge(next_plan)

    async def test_binding_failure_precedes_intent_and_a_retry_never_rebinds_after_grant(self):
        plan = await self.prepare()
        delivery = plan['delivery_id']
        with patch.object(self.store, 'bind_fallbacks', side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.case.event(plan, 'intent')
        self.assertIsNone(self.ledger.parts(delivery)[0]['attempt'])
        with self.assertRaises(ProtocolError):
            self.case.event(plan, 'ack')
        self.assertEqual(self.case.event(plan, 'intent')['permission'], 'granted')
        with patch.object(self.store, 'bind_fallbacks', side_effect=AssertionError):
            self.assertEqual(self.case.event(plan, 'intent')['permission'], 'existing')
            for part in ('0', '0:f:f'):
                with self.assertRaises(ProtocolError):
                    self.ack({**plan, 'parts':[{'id':part}]}, allow=False)
            self.assertEqual(self.receipt(plan)['state'], 'candidate')
            self.case.event(plan, 'ack')
        self.assertEqual(self.receipt(plan)['state'], 'done')

    async def test_split_key_upgrade_preserves_live_proof_and_enforces_late_denial(self):
        plan = await self.prepare()
        delivery = plan['delivery_id']
        self.case.event(plan, 'intent')
        with patch.object(self.store, 'project_final', side_effect=sqlite3.OperationalError):
            self.case.event(plan, 'ack')
        with self.store.db:
            self.store.db.execute("UPDATE chat_final_candidates SET part='0' WHERE delivery=?", (delivery,))
        ChatRecovery(self.agent).recover()
        self.assertEqual(self.receipt(plan)['state'], 'done')
        self.assertIsNotNone(self.store.projected(delivery, '0:f'))
        with patch.object(self.store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            self.assertTrue(self.ack(plan, allow=False)['duplicate'])
        with self.store.db:
            self.store.db.execute("UPDATE chat_projection_history SET part='0' WHERE delivery=?", (delivery,))
        ChatRecovery(self.agent).recover()
        self.assertIsNone(self.store.projected(delivery, '0'))
        self.assertIsNone(self.store.projected(delivery, '0:f'))
        self.assertTrue(self.case.event(plan, 'ack')['duplicate'])
        self.assertEqual(self.receipt(plan)['state'], 'blocked')

    async def test_conflicting_legacy_key_stops_recovery_without_overwriting_evidence(self):
        plan = await self.prepare()
        delivery = plan['delivery_id']
        self.case.acknowledge(plan)
        with self.store.db:
            self.store.db.execute("UPDATE chat_projection_history SET part='0',digest='mismatch' WHERE delivery=?", (delivery,))
        with self.assertRaisesRegex(ValueError, 'chat_fallback_conflict'):
            ChatRecovery(self.agent)
        self.assertEqual(self.store.projected(delivery, '0')['digest'], 'mismatch')
        self.assertIsNone(self.store.projected(delivery, '0:f'))
        self.assertEqual(self.receipt(plan)['state'], 'done')

    async def test_previous_release_gap_and_late_allow_never_recreate_permission(self):
        plan = await self.prepare()
        delivery = plan['delivery_id']
        self.case.event(plan, 'intent')
        with patch.object(self.store, 'project_final', side_effect=sqlite3.OperationalError):
            self.case.event(plan, 'ack')
        # A rollback before repair could already have recorded a missing proof.
        with self.store.db:
            self.store.db.execute("UPDATE chat_final_candidates SET part='0' WHERE delivery=?", (delivery,))
        self.ledger.projection_done(delivery, '0:f', 'gap')
        ChatRecovery(self.agent).recover()
        self.assertTrue(self.case.event(plan, 'ack')['duplicate'])
        self.assertEqual(self.receipt(plan)['state'], 'gap')
        self.assertIsNone(self.store.projected(delivery, '0:f'))
        self.assertIsNotNone(self.store.final_candidate(delivery, '0:f'))

    async def test_retention_does_not_forget_a_denial_before_chat_cleanup(self):
        from types import SimpleNamespace

        plan = await self.prepare()
        self.case.acknowledge(plan)
        with patch.object(self.store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            self.ack(plan, allow=False)
        self.ledger.request_capacity = 1
        later = self.case.now + self.ledger.retention + 1
        request = SimpleNamespace(request_id='next', content_digest='next', gateway_epoch='e1',
                                  context_id='next', ingress_seq=2, timestamp_ms=int(later*1000))
        with self.assertRaisesRegex(ProtocolError, 'ledger_capacity'):
            self.ledger.admit(request, 'runtime', 'second', later)
        self.assertEqual(self.receipt(plan)['state'], 'blocked')
        self.agent.recovery.recover()
        self.assertIsNone(self.store.projected(plan['delivery_id'], '0:f'))
        self.ledger.admit(request, 'runtime', 'second', later)
        self.assertIsNone(self.ledger.request(plan['request_id']))

    async def test_query_only_restart_holds_denial_no_longer_than_chat_history(self):
        from types import SimpleNamespace
        from ournotes_bot.application.delivery_ledger import Ledger
        from ournotes_bot.domain.query_policy import CHAT_RETENTION_SECONDS

        plan = await self.prepare()
        self.case.acknowledge(plan)
        with patch.object(self.store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            self.ack(plan, allow=False)
        path = self.ledger.path
        await self.backend.close()
        ledger = Ledger(path, 'fixture\0app', 'query', self.case.now, request_capacity=1)
        self.addCleanup(ledger.close)
        ledger.register('e2')
        request = SimpleNamespace(request_id='next', content_digest='next', gateway_epoch='e2',
                                  context_id='next', ingress_seq=1, timestamp_ms=int(self.case.now*1000))
        with self.assertRaisesRegex(ProtocolError, 'ledger_capacity'):
            ledger.admit(request, 'query', 'next', self.case.now + ledger.retention + 1)
        ledger.admit(request, 'query', 'next', self.case.now + CHAT_RETENTION_SECONDS + 1)
        self.assertIsNone(ledger.request(plan['request_id']))
