"""ACK-bound list selections across direct commands and one illustrated chat reply."""
from dataclasses import replace
import sqlite3
import unittest
from unittest.mock import patch

import test_chat_query_images as images
from test_continuation import Fixture
from ournotes_bot.application.backend_protocol import PROTOCOL, ProtocolError, digest
from ournotes_bot.application.replies import PreparedReply
from ournotes_bot.domain.model_calls import ToolCall
from ournotes_bot.query.continuation import CHANGED, QueryContext
from ournotes_bot.rendering.readable_pages import ImagePart


class ChatListContinuationTests(Fixture, unittest.IsolatedAsyncioTestCase):
    Helpers = images.ChatQueryImages.Helpers
    event = images.ChatQueryImages.event
    result = images.ChatQueryImages.result
    prepare_native = images.ChatQueryImages.prepare_native
    call = images.ChatQueryImages.call
    acknowledge = images.ChatQueryImages.acknowledge

    async def asyncSetUp(self):
        await images.ChatQueryImages.asyncSetUp(self)
        self.repo.songs = [
            replace(self.repo.songs[0], id=100000+i, title=f'合成曲{i}', titles=(f'合成曲{i}',),
                    band='MyGO!!!!!' if i <= 3 else 'Ave Mujica', localized={})
            for i in range(1, 7)
        ]
        self.private = False

    def request(self, msg, seq):
        request = images.ChatQueryImages.request(self, msg, seq)
        if self.private:
            request.update(kind='c2c', conversation_id=self.current_user)
            request['request_id'] = digest(['fixture', 'app', 'qq', 'c2c', self.current_user, self.current_user, msg])
        return request

    async def direct(self, seq=1, band='Ave Mujica'):
        plan, attempts = await self.prepare_native('/查曲 ' + band, seq=seq)
        self.assertFalse(attempts)
        self.assertEqual(plan['parts'][0]['kind'], 'image')
        self.acknowledge(plan)
        return plan

    async def illustrated(self, seq=2, band='MyGO', calls=None):
        calls = calls or (self.call(query=band, show_image=True),)
        self.client.request.side_effect = [self.result(calls=calls), self.result('这些是你要找的歌。')]
        plan, attempts = await self.prepare_native('/查 ' + band + '的歌有哪些', seq=seq)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(len(plan['parts']), 1)
        return plan

    async def select(self, seq=3, *, quote=None, number='二', body=None, **policy):
        request = self.request('select' + str(seq), seq)
        request['body'] = body or '/查 第' + number + '个'
        if quote:
            request.update(trigger='quoted_reply', reference={
                'message_id': 'accepted-' + quote['request_id'][:8], 'adapter_profile_version': 'fixture',
            })
        request['policy'].update(policy)
        attempts = self.client.request.await_count
        plan = await self.Helpers.prepare(self, request)
        self.assertNotIn('pending_model_permission', plan)
        self.assertEqual(self.client.request.await_count, attempts)
        if plan['status'] == 'aborted':
            self.assertFalse(plan['send_allowed'])
            self.assertEqual(plan['parts'], [])
            return None
        part, = self.backend.works[plan['delivery_id']].prepared
        self.acknowledge(plan)
        return part

    async def test_confirmed_chat_list_replaces_implicit_selection_but_keeps_explicit_quotes(self):
        older = await self.direct()
        latest = await self.illustrated()
        self.assertEqual(latest['parts'][0]['kind'], 'image')
        self.acknowledge(latest)
        self.assertEqual((await self.select()).context.selected.entity_id, 100002)
        self.assertEqual((await self.select(4, quote=older)).context.selected.entity_id, 100005)
        self.assertEqual((await self.select(5, quote=latest)).context.selected.entity_id, 100002)

    async def test_successive_song_selections_keep_the_list_but_quotes_only_see_the_detail(self):
        latest = await self.illustrated(1)
        self.acknowledge(latest)
        second = await self.select(2)
        quoted_detail = self.request('select2', 2)
        self.assertEqual(second.context.selected.entity_id, 100002)
        self.current_user = 'u2'
        self.assertEqual((await self.select(3, number='一')).context.selected.entity_id, 100001)
        self.assertEqual((await self.select(4, body='/查 详情')).context.selected.entity_id, 100001)
        self.assertEqual((await self.select(5, quote=quoted_detail, number='一')).context.selected.entity_id, 100002)
        self.assertEqual((await self.select(6, number='三')).context.selected.entity_id, 100003)
        hidden = await self.select(7, quote=quoted_detail, number='三')
        self.assertIn('已展示的序号', hidden.text)
        self.assertFalse(hidden.image)

    async def test_successive_member_card_selections_use_the_original_numbers(self):
        self.repo.cards = [replace(self.repo.cards[0], id=n, title=f'卡{n}', localized={}) for n in (51, 52, 53)]
        call = self.call('member_card_search', query='高松灯', show_image=True)
        self.client.request.side_effect = [self.result(calls=(call,)), self.result('这是合成卡组。')]
        with patch.object(self.repo, 'card_with_detail', side_effect=lambda card: card):
            latest, _ = await self.prepare_native('/问 高松灯有哪些成员卡', seq=1)
            self.acknowledge(latest)
            self.assertEqual((await self.select(2)).context.selected.entity_id, 52)
            self.assertEqual((await self.select(3, number='一')).context.selected.entity_id, 51)

    async def test_direct_reselection_and_distinct_direct_topics_remain_unchanged(self):
        original = await self.direct(band='MyGO')
        self.assertEqual((await self.select(2)).context.selected.entity_id, 100002)
        self.assertEqual((await self.select(3, number='一')).context.selected.entity_id, 100001)
        await self.direct(4)
        self.assertIsNone(await self.select(5))
        self.assertEqual((await self.select(6, quote=original)).context.selected.entity_id, 100002)

    async def test_reversed_lists_and_new_direct_query(self):
        await self.direct(band='MyGO')
        latest = await self.illustrated(band='Ave Mujica')
        self.acknowledge(latest)
        self.current_user = 'u2'
        self.assertEqual((await self.select(number='三')).context.selected.entity_id, 100006)
        await self.direct(4, 'MyGO')
        self.assertEqual((await self.select(5)).context.selected.entity_id, 100002)

    async def test_private_chat_with_no_previous_list_is_isolated_from_the_group(self):
        self.private = True
        self.snapshot = replace(self.snapshot, bindings=(('c2c', 'u1', 'u1', 'fixture-player'),))
        plan = await self.illustrated(1)
        self.acknowledge(plan)
        self.private = False
        self.assertIsNone(await self.select(2, quote=plan))
        self.assertIsNone(await self.select())
        self.private = True
        self.assertEqual((await self.select(4)).context.selected.entity_id, 100002)

    async def test_pending_or_unknown_image_does_not_grant_row_selection(self):
        await self.direct()
        pending = await self.illustrated()
        self.assertEqual((await self.select()).context.selected.entity_id, 100005)
        self.assertIsNone(await self.select(4, quote=pending))
        self.event(pending, 'intent')
        self.event(pending, 'aborted')
        self.assertEqual((await self.select(5)).context.selected.entity_id, 100005)

    async def test_upload_failure_confirms_only_the_caption(self):
        await self.direct()
        self.current_user = 'u2'
        latest = await self.illustrated()
        fallback = self.event(latest, 'upload_failed')
        self.assertEqual(fallback['parts'][0]['kind'], 'text')
        self.acknowledge(fallback)
        self.assertIsNone(await self.select())
        snapshot = self.backend.conversations.snapshots[latest['delivery_id']]
        self.assertFalse(snapshot.pages[0].visible_indices)
        self.assertFalse(snapshot.pages[0].image)
        quoted = await self.select(4, quote=fallback)
        self.assertFalse(quoted.image)
        self.assertNotIsInstance(quoted.context, QueryContext)
        page = await self.select(5, quote=fallback, body='/查 下一页')
        self.assertFalse(page.image)

    async def test_revocation_does_not_revive_an_older_list(self):
        await self.direct()
        self.current_user = 'u2'
        latest = await self.illustrated()
        self.acknowledge(latest)
        self.backend.apply_event(latest['delivery_id'], dict(
            protocol=PROTOCOL, request_id=latest['request_id'], plan_version=1, gateway_epoch='e1',
            event='ack', part_id='0', attempt_id='a1', result='success',
            message_id='accepted-' + latest['request_id'][:8], allow_context=False))
        self.assertIsNone(await self.select())
        self.assertIsNone(await self.select(4, quote=latest))

    async def dependent_list(self):
        parent = self.event(await self.illustrated(1, band='Ave Mujica'), 'upload_failed')
        self.acknowledge(parent)
        child = await self.illustrated()
        self.acknowledge(child)
        denial = dict(protocol=PROTOCOL, request_id=parent['request_id'], plan_version=1,
                      gateway_epoch='e1', event='ack', part_id='0:f', attempt_id='a1',
                      result='success', message_id='accepted-' + parent['request_id'][:8],
                      allow_context=False)
        return parent['delivery_id'], denial, child

    async def test_revoking_parent_discards_dependent_image_and_detail(self):
        delivery, denial, child = await self.dependent_list()
        self.assertEqual((await self.select(3, quote=child)).context.selected.entity_id, 100002)
        self.backend.apply_event(delivery, denial)
        self.assertIsNone(await self.select(4, quote=child))
        self.assertIsNone(await self.select(5))

    async def test_failed_parent_purge_stops_prepared_and_new_selections(self):
        delivery, denial, child = await self.dependent_list()
        request = self.request('selection', 3)
        request['body'] = '/查 第二个'
        plan = await self.Helpers.prepare(self, request)
        self.assertTrue(plan['send_allowed'])
        store = self.backend.model_runtime.agent.store
        with patch.object(store, 'revoke_projection', side_effect=sqlite3.OperationalError):
            self.backend.apply_event(delivery, denial)
            row = self.backend.ledger.by_delivery(plan['delivery_id'])
            self.assertFalse(self.backend.live(row, 'e1'))
            self.event(plan, 'aborted')
            self.assertIsNone(await self.select(4, quote=child))
        self.assertIsNone(await self.select(5))
        self.assertIsNone(await self.select(6, quote=child))
        await self.direct(7)

    async def test_recovered_revocation_stops_chat_quoting_a_derived_detail_at_intent(self):
        delivery, denial, child = await self.dependent_list()

        async def quoted(parent, seq, text):
            request = self.request('native' + str(seq), seq)
            request.update(trigger='quoted_reply', reference={
                'message_id': 'accepted-' + parent['request_id'][:8], 'adapter_profile_version': 'fixture',
            })
            with patch.object(self, 'request', return_value=request):
                plan, _ = await self.prepare_native(text, seq=seq)
            return plan

        detail = await quoted(child, 3, '/查 第二个')
        self.acknowledge(detail)
        self.client.request.side_effect = [self.result('这里是引用中的第二首。')]
        chat = await quoted(detail, 4, '/聊 所以呢')
        work = self.backend.works[chat['delivery_id']]
        self.assertTrue(work.quote_turn_only and chat['send_allowed'])
        self.assertFalse(work.memory_sources)
        self.assertTrue(any('delivered_display' in row['content'] for row in work.participating_history))
        # The queued reference can outlive both indices while the snapshot remains.
        self.backend.conversations.anchors.clear()
        self.backend.conversations.recent.clear()
        with patch.object(self.backend.model_runtime.agent.store, 'revoke_projection',
                          side_effect=sqlite3.OperationalError):
            self.backend.apply_event(delivery, denial)
        # No lookup or maintenance pass between the failed purge and the intent.
        with self.assertRaisesRegex(ProtocolError, 'inactive_delivery'):
            self.event(chat, 'intent')
        self.assertIsNone(self.backend.ledger.parts(chat['delivery_id'])[0]['attempt'])

    async def test_model_permission_and_catalog_version_rechecked_for_chat_choices(self):
        await self.direct()
        latest = await self.illustrated()
        self.acknowledge(latest)
        self.assertEqual((await self.select(3)).context.selected.entity_id, 100002)
        blocked = await self.select(4, number='一', natural_query='off')
        self.assertIn('不允许', blocked.text)
        self.assertFalse(blocked.image)
        quoted = await self.select(5, quote=latest, natural_query='off')
        self.assertIn('不允许', quoted.text)
        self.repo.metadata = {**self.repo.metadata, 'data_version': 'later'}
        changed = await self.select(6, quote=latest)
        self.assertIn(CHANGED, changed.text)
        self.assertFalse(changed.image)

    async def test_new_catalog_invalidates_implicit_reselection_after_a_detail(self):
        self.acknowledge(await self.illustrated(1))
        self.assertEqual((await self.select(2)).context.selected.entity_id, 100002)
        self.repo.metadata = {**self.repo.metadata, 'data_version': 'later'}
        changed = await self.select(3, number='一')
        self.assertIn(CHANGED, changed.text)
        self.assertFalse(changed.image)

    async def test_only_one_draw_and_only_the_rendered_rows_are_selectable(self):
        calls = (self.call(query='MyGO', show_image=True), self.call(query='MyGO', show_image=True))

        def cropped(text, result, repository, locale, candidate):
            return PreparedReply(text, image=b'fixture', context=candidate, visible_indices=(2, 3))

        with patch('ournotes_bot.application.chat_agent.render_prepared', side_effect=cropped) as draw:
            latest = await self.illustrated(1, calls=calls)
        draw.assert_called_once()
        self.acknowledge(latest)
        self.assertEqual((await self.select(2)).context.selected.entity_id, 100002)
        self.assertEqual((await self.select(3, number='三')).context.selected.entity_id, 100003)
        hidden = await self.select(4, number='一')
        self.assertIn('已展示的序号', hidden.text)
        self.assertFalse(hidden.image)
        quoted = await self.select(5, quote=latest, number='一')
        self.assertIn('已展示的序号', quoted.text)
        self.assertFalse(quoted.image)

    async def test_multiple_pages_do_not_publish_selectable_rows(self):
        await self.direct()
        pages = tuple(PreparedReply('page', image=b'fixture', visible_indices=(n,)) for n in (1, 2))
        with patch('ournotes_bot.application.chat_agent.render_prepared', return_value=PreparedReply('', pages=pages)):
            latest = await self.illustrated()
        self.assertEqual(latest['parts'][0]['kind'], 'text')
        self.acknowledge(latest)
        self.assertIsNone(await self.select())

    async def test_same_group_member_can_select_confirmed_rows_or_quote_an_older_list(self):
        older = await self.direct()
        self.current_user = 'u2'
        latest = await self.illustrated()
        self.acknowledge(latest)
        self.current_user = 'u1'
        self.assertEqual((await self.select(number='三')).context.selected.entity_id, 100003)
        self.assertEqual((await self.select(5, quote=older)).context.selected.entity_id, 100005)
        self.assertEqual((await self.select(6, quote=latest)).context.selected.entity_id, 100002)

    async def test_catalog_permission_change_cannot_reveal_old_or_mismatched_rows(self):
        request = self.request('authorized', 1)
        request['policy']['haneoka_unpublished'] = True
        request['body'] = '/查曲 Ave Mujica'
        with patch.object(self, 'request', return_value=request):
            await self.direct()
        latest = await self.illustrated()
        self.acknowledge(latest)
        self.assertIsNone(await self.select(haneoka_unpublished=True))
        self.assertIsNone(await self.select(4, quote=latest, haneoka_unpublished=True))
        self.assertEqual((await self.select(5)).context.selected.entity_id, 100002)

    async def test_evicted_image_does_not_revive_older_rows(self):
        await self.direct()
        latest = await self.illustrated()
        self.acknowledge(latest)
        self.backend.conversations.snapshots.pop(latest['delivery_id'])
        self.backend.conversations.sweep()
        self.assertIsNone(await self.select())
        self.assertIsNone(await self.select(4, quote=latest))

    async def test_ordinary_chat_keeps_an_existing_direct_list(self):
        await self.direct()
        self.client.request.return_value = self.result('你好。')
        ordinary, _ = await self.prepare_native('/聊 你好', seq=2)
        self.acknowledge(ordinary)
        self.assertEqual((await self.select()).context.selected.entity_id, 100005)

    async def test_quoted_turn_only_does_not_publish_new_rows(self):
        older = await self.direct()
        request = self.request('native2', 2)
        request.update(trigger='quoted_reply', reference={
            'message_id': 'accepted-' + older['request_id'][:8], 'adapter_profile_version': 'fixture',
        })
        with patch.object(self, 'request', return_value=request):
            latest = await self.illustrated()
        self.assertTrue(self.backend.works[latest['delivery_id']].quote_turn_only)
        self.acknowledge(latest)
        self.assertIsNone(await self.select(quote=latest))
        self.assertIsNone(await self.select(4))
        self.assertEqual((await self.select(5, quote=older)).context.selected.entity_id, 100005)

    async def test_chat_list_detail_keeps_the_original_evidence_lease(self):
        doc = images.policies.NativeRuntimeTests.reviewed_fixture(self)
        calls = (self.call(query='MyGO', show_image=True),
                 ToolCall('k', 'knowledge_search', '{"server":"jp","version":null,"date":null,"query":"红色"}'))
        latest = await self.illustrated(1, calls=calls)
        item, = self.backend.works[latest['delivery_id']].prepared
        self.assertTrue(item.evidence)
        self.acknowledge(latest)
        result = await self.select(2, quote=latest)
        self.assertEqual(result.evidence, item.evidence)
        doc.unlink()
        revoked = await self.select(3, quote=latest)
        self.assertEqual(revoked.business_status, 'knowledge_revoked')
        self.assertFalse(revoked.image)

    async def test_member_cards_follow_the_rendered_order(self):
        self.repo.cards = [replace(self.repo.cards[0], id=n, title=f'卡{n}', localized={}) for n in (1, 2, 3)]
        reordered = (self.repo.cards[2], self.repo.cards[0], self.repo.cards[1])
        call = self.call('member_card_search', query='高松灯', show_image=True)
        self.client.request.side_effect = [self.result(calls=(call,)), self.result('这是合成卡组。')]
        with patch.object(self.repo, 'card_with_detail', side_effect=lambda card: card):
            with patch('ournotes_bot.rendering.catalog_layout.render_list',
                       return_value=((ImagePart(b'fixture', 0, 3),), reordered, ((0, 3),))):
                latest, _ = await self.prepare_native('/问 高松灯有哪些成员卡', seq=1)
            self.acknowledge(latest)
            selected = await self.select(2)
        self.assertEqual(selected.context.selected.entity_id, 1)
