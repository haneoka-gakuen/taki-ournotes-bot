"""Implicit list selection follows confirmed sends, not the arrival of ACK retries."""
import asyncio
import unittest
from unittest.mock import patch

import test_chat_list_continuation as lists
from ournotes_bot.application.backend_protocol import PROTOCOL, ProtocolError, digest


class ChatListOrderingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.case = lists.ChatListContinuationTests()
        self.case.addCleanup = self.addCleanup
        self.case.addAsyncCleanup = self.addAsyncCleanup
        await self.case.asyncSetUp()
        self.backend = self.case.backend
        chart = patch('ournotes_bot.rendering.chart_layout.render', return_value=(b'chart',))
        chart.start()
        self.addCleanup(chart.stop)

    async def prepare(self, chat, seq):
        if chat:
            return await self.case.illustrated(seq)
        plan, attempts = await self.case.prepare_native('/查曲 Ave Mujica', seq=seq)
        self.assertFalse(attempts)
        self.assertEqual(plan['parts'][0]['kind'], 'image')
        return plan

    async def test_unresolved_quote_cannot_choose_a_recent_row_or_detail(self):
        original = await self.prepare(True, 1)
        self.case.acknowledge(original)
        self.assertEqual((await self.case.select(2)).context.selected.entity_id, 100002)
        detail = self.case.request('select2', 2)
        self.case.current_user = 'u2'
        for seq, preview in enumerate((dict(quote_hint='image'), dict(quote_hint='unknown'),
                                       dict(quoted_text='合成的另一条消息')), 3):
            with self.subTest(preview=preview):
                request = dict(self.case.request('select' + str(seq), seq), **preview)
                with patch.object(self.case, 'request', return_value=request):
                    reply = await self.case.select(seq, number='一')
                    self.assertIn('请重新发送完整查询', reply.text)
                    self.assertFalse(reply.image)
        self.assertIsNone(await self.case.select(6, quote={'request_id': 'missing'}, number='一'))
        self.assertEqual((await self.case.select(7, quote=detail, number='一')).context.selected.entity_id, 100002)
        self.assertEqual((await self.case.select(8, quote=original, number='一')).context.selected.entity_id, 100001)
        self.assertEqual((await self.case.select(9, number='三')).context.selected.entity_id, 100003)

    async def test_image_preview_does_not_authorize_a_direct_selection(self):
        original = await self.case.direct(1)
        request = dict(self.case.request('select2', 2), quote_hint='image')
        with patch.object(self.case, 'request', return_value=request):
            reply = await self.case.select(2, number='一')
            self.assertIn('请重新发送完整查询', reply.text)
            self.assertFalse(reply.image)
        verified = dict(self.case.request('select3', 3), quote_hint='image')
        with patch.object(self.case, 'request', return_value=verified):
            chosen = await self.case.select(3, quote=original, number='一')
        self.assertEqual(chosen.context.selected.entity_id, 100004)

    async def no_results(self, seq):
        plan, attempts = await self.case.prepare_native('/查曲 不存在的合成曲目', seq=seq)
        self.assertFalse(attempts)
        self.assertEqual(plan['parts'][0]['kind'], 'text')
        return plan

    async def test_prior_no_results_does_not_compete_with_a_new_chat_list(self):
        old = await self.no_results(1)
        self.case.acknowledge(old)
        self.case.acknowledge(await self.prepare(True, 2))
        self.case.current_user = 'u2'
        self.assertEqual((await self.case.select(3)).context.selected.entity_id, 100002)
        self.assertFalse((await self.case.select(4, quote=old)).image)

    async def test_delayed_no_results_ack_does_not_obstruct_a_new_direct_list(self):
        old = await self.no_results(1)
        self.case.event(old, 'intent')
        await self.case.direct(2, 'MyGO')
        self.case.event(old, 'ack')
        self.assertEqual((await self.case.select(3)).context.selected.entity_id, 100002)

    async def test_conflicting_no_results_order_requires_an_explicit_quote(self):
        old = await self.no_results(1)
        latest = await self.case.direct(2, 'MyGO')
        self.case.acknowledge(old)
        self.assertIsNone(await self.case.select(3))
        self.assertEqual((await self.case.select(4, quote=latest)).context.selected.entity_id, 100002)

    async def test_newer_no_results_does_not_redirect_to_an_older_chat_list(self):
        self.case.acknowledge(await self.prepare(True, 1))
        self.case.acknowledge(await self.no_results(2))
        self.assertIsNone(await self.case.select(3))

    async def delayed(self, first_chat):
        first = await self.prepare(first_chat, 1)
        self.case.event(first, 'intent')
        second = await self.prepare(not first_chat, 2)
        self.case.acknowledge(second)
        self.case.event(first, 'ack')
        self.assertTrue(self.case.event(first, 'ack')['duplicate'])
        first_id, second_id = (100002, 100005) if first_chat else (100005, 100002)
        self.assertEqual((await self.case.select(quote=first)).context.selected.entity_id, first_id)
        self.assertEqual((await self.case.select(4)).context.selected.entity_id, second_id)

    async def test_late_direct_ack_cannot_replace_the_chat_list(self):
        await self.delayed(False)

    async def test_late_chat_ack_cannot_replace_the_direct_list(self):
        await self.delayed(True)

    def receipt(self, plan, *, result='success', allow=True, epoch='e1', kind='ack'):
        payload = dict(protocol=PROTOCOL, gateway_epoch=epoch, request_id=plan['request_id'],
                       event=kind, attempt_id='a1', part_id=plan['parts'][0]['id'], plan_version=1)
        if kind == 'ack':
            payload.update(result=result, allow_context=allow,
                           message_id='accepted-'+plan['request_id'][:8] if result == 'success' else None)
        return self.backend.apply_event(plan['delivery_id'], payload)

    async def test_speaker_change_and_repeated_intent_keep_the_first_grant_order(self):
        old = await self.prepare(False, 1)
        self.case.event(old, 'intent')
        self.case.current_user = 'u2'
        latest = await self.prepare(True, 2)
        self.case.acknowledge(latest)
        self.assertEqual(self.case.event(old, 'intent')['permission'], 'existing')
        self.case.event(old, 'ack')
        self.case.current_user = 'u3'
        self.assertEqual((await self.case.select()).context.selected.entity_id, 100002)

    async def test_other_group_has_an_independent_list(self):
        request = self.case.request

        def other(msg, seq):
            value = request(msg, seq)
            value.update(conversation_id='g2', request_id=digest(['fixture', 'app', 'qq', 'group', 'g2', 'u1', msg]))
            return value

        with patch.object(self.case, 'request', side_effect=other):
            old = await self.prepare(False, 1)
        self.case.event(old, 'intent')
        latest = await self.prepare(True, 2)
        self.case.acknowledge(latest)
        self.case.event(old, 'ack')
        with patch.object(self.case, 'request', side_effect=other):
            self.assertEqual((await self.case.select()).context.selected.entity_id, 100005)
            self.assertIsNone(await self.case.select(4, quote=latest))
        self.assertEqual((await self.case.select()).context.selected.entity_id, 100002)

    async def test_conflicting_source_and_send_order_requires_a_quote(self):
        first = await self.prepare(False, 1)
        second = await self.prepare(True, 2)
        self.case.event(second, 'intent')
        self.case.acknowledge(first)
        self.case.event(second, 'ack')
        self.assertIsNone(await self.case.select())
        self.assertEqual((await self.case.select(4, quote=first)).context.selected.entity_id, 100005)
        self.assertEqual((await self.case.select(5, quote=second)).context.selected.entity_id, 100002)
        self.assertIsNone(await self.case.select(6))

    async def test_equal_source_sequence_between_speakers_does_not_break_the_tie_by_ack(self):
        old = await self.prepare(False, 1)
        self.case.acknowledge(old)
        self.case.current_user = 'u2'
        latest = await self.prepare(True, 1)
        self.case.acknowledge(latest)
        self.assertIsNone(await self.case.select())

    async def test_failed_chat_does_not_supersede_a_pending_direct_list(self):
        old = await self.prepare(False, 1)
        self.case.event(old, 'intent')
        latest = await self.prepare(True, 2)
        self.case.event(latest, 'intent')
        self.receipt(latest, result='failure')
        self.case.event(old, 'ack')
        self.assertEqual((await self.case.select()).context.selected.entity_id, 100005)

    async def test_uncertain_send_cannot_publish_or_override_the_confirmed_list(self):
        old = await self.prepare(True, 1)
        self.case.acknowledge(old)
        newer = await self.prepare(False, 2)
        self.case.event(newer, 'intent')
        self.receipt(newer, result='uncertain')
        with self.assertRaisesRegex(ProtocolError, 'receipt_conflict'):
            self.case.event(newer, 'ack')
        self.assertEqual((await self.case.select()).context.selected.entity_id, 100002)

    async def test_older_receipt_does_not_reappear_after_newer_list_revocation(self):
        old = await self.prepare(False, 1)
        self.case.event(old, 'intent')
        latest = await self.prepare(True, 2)
        self.case.acknowledge(latest)
        self.assertTrue(self.receipt(latest, allow=False)['duplicate'])
        self.case.event(old, 'ack')
        self.assertIsNone(await self.case.select())
        self.assertEqual((await self.case.select(4, quote=old)).context.selected.entity_id, 100005)

    async def denied_direct_ack(self, *, chat_pending):
        chat = await self.prepare(True, 1)
        self.case.event(chat, 'intent')
        if not chat_pending:
            self.case.event(chat, 'ack')
        direct = await self.prepare(False, 2)
        self.case.event(direct, 'intent')
        # The direct image reached the group, but permission was withdrawn
        # before the very first success receipt. Neither list should be implicit.
        self.receipt(direct, allow=False)
        if chat_pending:
            self.case.event(chat, 'ack')
        implicit = await self.case.select(3)
        self.assertEqual((await self.case.select(4, quote=chat)).context.selected.entity_id, 100002)
        self.assertIsNone(await self.case.select(5, quote=direct))
        self.assertIsNone(implicit)

    async def test_first_denied_direct_ack_retires_the_confirmed_chat_list(self):
        await self.denied_direct_ack(chat_pending=False)

    async def test_first_denied_direct_ack_retires_the_pending_chat_list(self):
        await self.denied_direct_ack(chat_pending=True)

    async def test_older_receipt_does_not_reappear_after_newer_caption_fallback(self):
        old = await self.prepare(False, 1)
        self.case.event(old, 'intent')
        latest = await self.prepare(True, 2)
        fallback = self.case.event(latest, 'upload_failed')
        self.case.acknowledge(fallback)
        self.case.event(old, 'ack')
        self.assertIsNone(await self.case.select())

    async def test_expiry_of_newer_display_does_not_republish_an_older_receipt(self):
        old = await self.prepare(False, 1)
        self.case.event(old, 'intent')
        with patch.object(self.backend.contexts, 'ttl', 30):
            latest = await self.prepare(True, 2)
            self.case.acknowledge(latest)
        state = self.backend.conversations
        cutoff = state.snapshots[latest['delivery_id']].expires
        self.assertLess(cutoff, state.snapshots[old['delivery_id']].expires)
        with patch.object(state, 'clock', return_value=cutoff):
            self.case.event(old, 'ack')
        self.assertIsNone(await self.case.select())
        self.assertEqual((await self.case.select(4, quote=old)).context.selected.entity_id, 100005)

    async def three_lists(self, *, first_pending):
        first = await self.prepare(False, 1)
        self.case.event(first, 'intent')
        middle = await self.prepare(True, 2)
        self.case.event(middle, 'intent')
        if not first_pending:
            self.case.event(first, 'ack')
        latest = await self.case.direct(3, 'MyGO')
        self.case.event(middle, 'ack')
        if first_pending:
            self.case.event(first, 'ack')
        self.case.current_user = 'u2'
        self.assertEqual((await self.case.select(4)).context.selected.entity_id, 100002)
        self.assertTrue(self.receipt(latest, allow=False)['duplicate'])
        self.assertIsNone(await self.case.select(5))
        self.assertEqual((await self.case.select(6, quote=first)).context.selected.entity_id, 100005)

    async def test_late_middle_chat_ack_supersedes_only_the_older_direct_list(self):
        await self.three_lists(first_pending=False)

    async def test_late_middle_chat_ack_still_retires_an_older_pending_list(self):
        await self.three_lists(first_pending=True)

    async def test_read_only_errors_do_not_replace_chat_rows_or_obstruct_a_new_list(self):
        self.case.acknowledge(await self.prepare(True, 1))
        self.assertIn('已展示的序号', (await self.case.select(2, number='九')).text)
        self.assertFalse((await self.case.select(3, body='/查 详情')).image)
        self.assertEqual((await self.case.select(4)).context.selected.entity_id, 100002)
        self.assertIn('页码超出范围', (await self.case.select(5, body='/查 下一页')).text)
        self.assertEqual((await self.case.select(6, number='一')).context.selected.entity_id, 100001)
        self.assertFalse((await self.case.select(7, number='九')).image)
        await self.case.direct(8)
        self.assertEqual((await self.case.select(9)).context.selected.entity_id, 100005)
        quoted_error = await self.case.select(10, quote=self.case.request('select5', 5))
        self.assertFalse(quoted_error and quoted_error.image)

    async def test_late_detail_receipt_cannot_revive_the_superseded_topic(self):
        original = await self.prepare(True, 1)
        self.case.acknowledge(original)
        detail, _ = await self.case.prepare_native('/查 第二个', seq=2)
        self.case.event(detail, 'intent')
        latest = await self.prepare(False, 3)
        self.case.acknowledge(latest)
        self.case.event(detail, 'ack')
        self.assertEqual((await self.case.select(4, quote=detail, number='一')).context.selected.entity_id, 100002)
        self.assertEqual((await self.case.select(5, number='三')).context.selected.entity_id, 100006)

    async def test_gateway_rollover_restarts_source_sequence_and_retires_old_sends(self):
        original = await self.prepare(True, 7)
        self.case.acknowledge(original)
        delayed = await self.prepare(False, 8)
        self.case.event(delayed, 'intent')
        await self.backend.register('e2')

        async def submit(seq, body):
            request = self.case.request('new-epoch-'+str(seq), seq)
            request.update(gateway_epoch='e2', body=body)
            await self.backend.submit(request)
            for _ in range(1500):
                plan = self.backend.lookup(request['request_id'], 'e2')
                if plan['status'] in ('prepared', 'aborted'):
                    return plan
                await asyncio.sleep(.005)
            self.fail('direct plan did not settle')

        latest = await submit(1, '/查曲 Ave Mujica')
        self.receipt(latest, kind='intent', epoch='e2')
        self.receipt(latest, epoch='e2')
        late = self.case.event(delayed, 'ack')
        self.assertFalse(late['send_allowed'])
        self.assertEqual(late['parts'][0]['status'], 'success')
        choice = await submit(2, '/查 第二个')
        self.assertTrue(choice['send_allowed'])
        self.assertEqual(self.backend.works[choice['delivery_id']].prepared[0].context.selected.entity_id, 100005)

    async def test_old_detail_quote_cannot_take_over_a_new_direct_list(self):
        self.case.acknowledge(await self.prepare(True, 1))
        self.assertEqual((await self.case.select(2)).context.selected.entity_id, 100002)
        detail = self.case.request('select2', 2)
        self.case.acknowledge(await self.prepare(False, 3))
        self.assertEqual((await self.case.select(4, quote=detail, number='一')).context.selected.entity_id, 100002)
        self.assertEqual((await self.case.select(5, number='三')).context.selected.entity_id, 100006)

    async def test_quoting_a_remaining_detail_cannot_rebuild_an_evicted_list(self):
        original = await self.prepare(True, 1)
        self.case.acknowledge(original)
        await self.case.select(2)
        detail = self.case.request('select2', 2)
        state = self.backend.conversations
        state.snapshots.pop(original['delivery_id'])
        state.recent.clear()
        state.sweep()
        self.assertEqual((await self.case.select(3, quote=detail, number='一')).context.selected.entity_id, 100002)
        self.assertIsNone(await self.case.select(4))

    async def test_late_restricted_receipt_cannot_change_public_or_private_choices(self):
        request = self.case.request('restricted', 1)
        request['policy']['haneoka_unpublished'] = True
        with patch.object(self.case, 'request', return_value=request):
            old = await self.prepare(False, 1)
        self.case.event(old, 'intent')
        self.case.acknowledge(await self.prepare(True, 2))
        self.case.event(old, 'ack')
        self.assertIsNone(await self.case.select(3, haneoka_unpublished=True))
        self.assertIsNone(await self.case.select(4, quote=old))
        self.assertEqual((await self.case.select(5)).context.selected.entity_id, 100002)
