"""A supplemental Haneoka lookup must not replace or discard the requested pools."""
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

import test_chat_query_images as images
from ournotes_bot.application import replies
from ournotes_bot.data import DataError
from ournotes_bot.domain.info_catalog import CardRef
from ournotes_bot.domain.model_calls import ToolCall
from ournotes_bot.domain.regions import REGIONS


class ChatSiteRegionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        case = self.case = images.ChatQueryImages()
        case.addCleanup = self.addCleanup
        case.addAsyncCleanup = self.addAsyncCleanup
        await case.asyncSetUp()
        case.repo.metadata.update(data_source='haneoka', text_version='release-intl')
        case.catalog_editions()
        self.bodies = case.capture_native_bodies()
        self.seq = 0

    def request(self):
        self.seq += 1
        raw = self.case.request('site-region-'+str(self.seq), self.seq)
        raw['policy']['group_region'] = 'tw'
        return raw

    async def set_personal_kr(self):
        with patch.object(self.case, 'request', return_value=self.request()):
            plan, attempts = await self.case.prepare_native('/主服务器 韩服', seq=self.seq)
        self.case.acknowledge(plan)
        self.assertFalse(attempts)
        self.assertIn('韩服', plan['parts'][0]['text'])

    def install_knowledge(self):
        images.policies.NativeRuntimeTests.reviewed_fixture(self.case)
        service = self.case.backend.knowledge
        for method in ('observe', 'retrieve', 'retrieve_scopes', 'prepare_evidence'):
            guard = patch.object(service, method, side_effect=AssertionError('unexpected knowledge read'))
            self.addCleanup(guard.stop)
            self.addCleanup(guard.start().assert_not_called)

    def knowledge_call(self):
        return ToolCall('knowledge', 'knowledge_search', json.dumps(
            dict(server='intl', query='卡池', date=None, version=None)))

    def tool_outputs(self):
        return {row['tool_call_id']: json.loads(row['content'])
                for row in self.bodies[-1]['messages'] if row['role'] == 'tool'}

    async def turn(self, question, server, batches, *, draw=True, missing=False):
        """Each tuple is one model response. Keep the real tool host, render and ACK."""
        case = self.case
        raw = self.request()
        raw['trigger'] = 'ask'
        calls = {
            'catalog': ToolCall('catalog', 'catalog_info', json.dumps(
                dict(kind='gacha', query='当前', show_image=draw))),
            'site': ToolCall('site', 'site_search', json.dumps(
                dict(resource='gachas', server=server, query='当前'))),
            'jp': ToolCall('jp', 'site_search', json.dumps(
                dict(resource='gachas', server='jp', query='当前'))),
            'knowledge': self.knowledge_call(),
            'chapter': ToolCall('chapter', 'knowledge_read', json.dumps(dict(document_id='fixture', server='intl'))),
            'pool': ToolCall('pool', 'catalog_info', json.dumps(dict(kind='gacha', query='201'))),
            'songs': ToolCall('songs', 'site_search', json.dumps(dict(resource='songs', server=server, query=''))),
            'fields': ToolCall('fields', 'read_entity_fields', json.dumps(
                dict(entity_refs=['song:100001'], fields=['notes'], difficulty='EXPERT'))),
            'read': ToolCall('read', 'site_read', json.dumps(dict(handle='item1'))),
        }
        answer = '暂无资料' if missing else '查过了'
        case.repo.for_query_region.reset_mock()
        self.bodies.clear()

        def responses():
            for batch in batches:
                # Follow only handles exposed in the model's preceding tool results.
                if 'pool_read' in batch:
                    pool = self.tool_outputs()['site']['data']['items'][0]
                    calls['pool_read'] = ToolCall('pool_read', 'site_read', json.dumps(dict(handle=pool['handle'])))
                if 'pickup' in batch:
                    links = self.tool_outputs()['pool_read']['data']['fields']['related']
                    card = next(link for link in links if link['relation'] == 'pickup_cards')
                    calls['pickup'] = ToolCall('pickup', 'site_read', json.dumps(dict(handle=card['handle'])))
                yield case.result(calls=tuple(calls[key] for key in batch))
            yield case.result(answer)

        case.client.request.side_effect = responses()
        with patch.object(case, 'request', return_value=raw), \
                patch('ournotes_bot.application.site_lookup.verify_catalog') as verify, \
                patch('ournotes_bot.application.chat_agent.render_prepared', wraps=replies.render_prepared) as render:
            plan, attempts = await case.prepare_native(question, seq=self.seq)
        part, = plan['parts']
        task = case.backend.works[plan['delivery_id']].chat_task
        if part['kind'] == 'image':
            self.assertTrue(case.backend.image(plan['delivery_id'], part['id'], 'e1'))
        case.acknowledge(plan)
        self.assertEqual(part['business_status'], 'success')
        self.assertEqual(len(attempts), len(batches)+1)
        self.assertIn(answer, part['text'])
        projection, = case.backend.ledger.projection_rows(plan['delivery_id'])
        self.assertEqual((projection['part'], projection['state']), (part['id'], 'done'))
        outputs = self.tool_outputs()
        self.assertEqual(set(outputs), {key for batch in batches for key in batch})
        if 'pickup' in outputs:
            self.assertIn('summary', task.readings[outputs['pickup']['data']['entity_ref']])
        if draw and 'catalog' in outputs and not missing:
            self.assertEqual(part['kind'], 'image')
            render.assert_called_once()
            sheet = render.call_args.args[1].info.views[0].gacha_sheet
            self.assertIsNotNone(sheet)
        else:
            self.assertEqual(part['kind'], 'text')
            render.assert_not_called()
            sheet = None
        return outputs, sheet, verify

    async def check_pools(self, question, code, server, batches, *, draw=True):
        outputs, sheet, verify = await self.turn(question, server, batches, draw=draw)
        region = REGIONS[code]
        ids = [101, 102] if region.catalog == 'jp' else [201, 202]
        if 'catalog' in outputs:
            self.assertEqual(outputs['catalog']['status'], 'ok')
            evidence = outputs['catalog']['data'][0]
            self.assertIn(region.label, evidence)
            self.assertIn(region.zone_label, evidence)
            for identity in ids:
                self.assertIn(f'卡池 ID {identity}', evidence)
            if sheet:
                self.assertEqual(sheet.region, code)
                self.assertEqual(sorted(pool.id for pool in sheet.records), ids)
        if 'knowledge' in outputs:
            self.assertIn(outputs['knowledge']['status'], ('query_server_unsupported', 'knowledge_server_unsupported'))
        if 'site' not in outputs:
            verify.assert_not_called()
            return
        site = outputs['site']
        if server != region.catalog:
            self.assertIn(site['status'], ('query_server_mismatch', 'query_server_unsupported'))
            verify.assert_not_called()
            return
        self.assertEqual(site['status'], 'ok')
        verify.assert_called_once()
        projections = {call.args[0].code for call in self.case.repo.for_query_region.call_args_list}
        self.assertEqual(projections, set() if code == 'jp' else {code})
        items = site['data']['items']
        self.assertEqual(sorted(item['id'] for item in items), ids)
        if 'read' in outputs:
            self.assertEqual(outputs['read']['status'], 'ok')
            detail = outputs['read']['data']
            self.assertEqual(detail['handle'], items[0]['handle'])
            self.assertEqual(detail['fields']['id'], items[0]['id'])
        for key in ('site', 'read'):
            if key in outputs:
                evidence = outputs[key]['data']
                self.assertEqual(evidence['server'], region.catalog)
                self.assertEqual(evidence['release'], 'release-'+region.catalog)
                self.assertEqual(evidence.get('region'), code)
                self.assertEqual(evidence.get('timezone'), region.zone_label)

    async def test_explicit_en_keeps_the_image_after_a_supplemental_read(self):
        for server in ('intl', 'jp'):
            with self.subTest(server=server):
                await self.check_pools('/问 EN这期卡池有哪些', 'en', server, (('catalog',), ('site',)))

    async def test_site_first_and_same_turn_calls_follow_group_personal_and_explicit_scope(self):
        for server in ('intl', 'jp'):
            with self.subTest(scope='group', server=server):
                await self.check_pools('/查 这期卡池有哪些', 'tw', server, (('site',), ('catalog',)), draw=False)
        await self.set_personal_kr()
        for prefix, code in (('', 'kr'), ('JP', 'jp'), ('英服', 'en')):
            for server in ('intl', 'jp'):
                with self.subTest(scope=code, server=server):
                    await self.check_pools(f'/问 {prefix}这期卡池有哪些', code, server, (('catalog', 'site'),))

    async def test_single_tools_have_the_same_evidence_without_a_draw(self):
        await self.set_personal_kr()
        for tool in ('catalog', 'site'):
            for prefix, code, server in (('', 'kr', 'intl'), ('日服', 'jp', 'jp'), ('EN', 'en', 'intl')):
                with self.subTest(tool=tool, scope=code):
                    await self.check_pools(f'/问 {prefix}这期卡池有哪些', code, server, ((tool,),), draw=False)

    async def test_site_read_retains_the_handle_region_timezone_and_release(self):
        for prefix, code in (('', 'tw'), ('韓服', 'kr'), ('EN', 'en'), ('JP', 'jp')):
            with self.subTest(region=code):
                await self.check_pools(f'/问 {prefix}这期卡池有哪些', code, REGIONS[code].catalog,
                                       (('site',), ('read',)), draw=False)

    async def test_pool_image_survives_reading_the_linked_pickup_card(self):
        # Both editions use the same card ID, with distinct titles to catch a wrong projection.
        repo = self.case.repo
        for view in (repo, repo.for_query_region.return_value):
            card = replace(view.cards[0], id=73, title=view.metadata['catalog_server']+'合成UP', localized={})
            view.cards = [card]
            view.gachas = [replace(pool, pickup_cards=(CardRef(2, card.id),),
                                   available_relations=pool.available_relations | {'pickup_cards'})
                           for pool in view.gachas]
        batches = (('catalog',), ('site',), ('pool_read',), ('pickup',))
        for prefix, code in (('英服', 'en'), ('韩服', 'kr'), ('日服', 'jp'), ('台服', 'tw'), ('', 'tw'), ('', 'kr')):
            with self.subTest(prefix=prefix, code=code):
                if not prefix and code == 'kr':
                    await self.set_personal_kr()
                region = REGIONS[code]
                outputs, sheet, _ = await self.turn(f'/查 {prefix}这期卡池详情', region.catalog, batches)
                self.assertEqual(sheet.region, code)
                for key in ('site', 'pool_read', 'pickup'):
                    self.assertEqual(outputs[key]['status'], 'ok')
                    data = outputs[key]['data']
                    self.assertEqual((data['server'], data['region'], data['timezone']),
                                     (region.catalog, code, region.zone_label))
                pool = outputs['pool_read']['data']['fields']
                self.assertIn(pool['id'], [row.id for row in sheet.records])
                self.assertEqual(outputs['pool_read']['data']['handle'], outputs['site']['data']['items'][0]['handle'])
                self.assertEqual(outputs['pickup']['data']['handle'], pool['related'][0]['handle'])
                card = outputs['pickup']['data']['fields']
                self.assertEqual((card['id'], card['title']), (73, region.catalog+'合成UP'))

    async def test_no_international_source_never_borrows_the_jp_catalog(self):
        self.case.repo.for_query_region.side_effect = DataError('missing')
        projection = self.case.repo.for_query_region.return_value
        for mode in ('missing', 'wrong_edition', 'wrong_release'):
            if mode == 'wrong_release':
                projection.metadata = {**projection.metadata, 'data_version':'other-publication'}
                self.case.repo.for_query_region.return_value = projection
            if mode == 'wrong_edition':
                self.case.repo.for_query_region.side_effect = None
                self.case.repo.for_query_region.return_value = self.case.repo
            with self.subTest(mode=mode):
                outputs, _, _ = await self.turn('/问 EN这期卡池有哪些', 'intl', (('site', 'catalog'),), missing=True)
                for tool in ('site', 'catalog'):
                    self.assertEqual(outputs[tool]['status'], 'source_unavailable')
                    self.assertNotIn('jp卡池', str(outputs[tool]))

    async def test_explicit_comparison_keeps_both_editions_and_operating_regions(self):
        for batches in ((('jp', 'site'),), (('site',), ('jp',))):
            with self.subTest(batches=batches):
                outputs, _, verify = await self.turn('/问 比较 JP 和 EN 这期卡池有哪些', 'intl', batches, draw=False)
                verify.assert_called_once()
                for key, code, ids in (('jp', 'jp', [101, 102]), ('site', 'en', [201, 202])):
                    self.assertEqual(outputs[key]['status'], 'ok')
                    evidence = outputs[key]['data']
                    region = REGIONS[code]
                    self.assertEqual((evidence['server'], evidence['region'], evidence['timezone']),
                                     (region.catalog, code, region.zone_label))
                    self.assertEqual(evidence['release'], 'release-'+region.catalog)
                    self.assertEqual(sorted(item['id'] for item in evidence['items']), ids)

    async def test_unsupported_knowledge_read_cannot_discard_an_en_pool_result(self):
        self.install_knowledge()
        for batches in ((('catalog',), ('knowledge',)), (('knowledge',), ('catalog',)),
                        (('knowledge', 'catalog'),)):
            with self.subTest(batches=batches):
                await self.check_pools('/问 EN这期卡池有哪些', 'en', 'intl', batches)

    async def test_unsupported_rules_question_still_stops_before_knowledge_io(self):
        self.install_knowledge()
        case = self.case
        raw = self.request()
        raw['trigger'] = 'ask'
        draft = '需要再核对这期卡池的说明'
        case.client.request.side_effect = [case.result(calls=(self.knowledge_call(),)), case.result(draft)]
        with patch.object(case, 'request', return_value=raw):
            plan, attempts = await case.prepare_native('/问 EN怎么根据攻略确认卡池兑换规则', seq=self.seq)
        case.acknowledge(plan)
        self.assertEqual(len(attempts), 2)
        rejected = self.tool_outputs()['knowledge']
        self.assertEqual(rejected['status'], 'query_server_unsupported')
        self.assertFalse(rejected['retryable'])
        part, = plan['parts']
        self.assertEqual(part['kind'], 'text')
        self.assertEqual(part['text'], draft)
        case.repo.for_query_region.assert_not_called()

    async def test_shared_songs_do_not_switch_editions_with_the_operating_default(self):
        for server, status in (('intl', 'query_server_mismatch'), ('jp', 'ok')):
            with self.subTest(server=server):
                outputs, _, _ = await self.turn('/问 去站内查歌曲', server, (('songs',),), draw=False)
                self.assertEqual(outputs['songs']['status'], status)
                self.case.repo.for_query_region.assert_not_called()

    async def test_foreign_song_handle_does_not_authorize_base_catalog_fields(self):
        with patch('ournotes_bot.application.chat_agent.read_entity_fields') as read:
            outputs, _, _ = await self.turn('/问 台服第一首歌的 EXPERT 物量', 'intl',
                                            (('songs',), ('read',), ('fields',)), draw=False)
        self.assertEqual(outputs['read']['data']['server'], 'intl')
        self.assertEqual(outputs['fields']['status'], 'query_server_mismatch')
        read.assert_not_called()

    async def test_bad_handle_after_rejected_edition_does_not_clear_valid_image(self):
        outputs, _, _ = await self.turn('/问 EN这期卡池有哪些', 'jp', (('catalog',), ('site',), ('read',)))
        self.assertEqual(outputs['site']['status'], 'query_server_mismatch')
        self.assertEqual(outputs['read']['status'], 'query_entity_mismatch')

    async def test_optional_chapter_and_pool_detail_are_separate_scopes(self):
        self.install_knowledge()
        for question, key, source in (('/问 EN这期卡池有哪些', 'catalog', 'chapter'),
                                      ('/问 EN卡池 201 的详情', 'pool', 'knowledge')):
            for batches in (((key, source),), ((source,), (key,))):
                with self.subTest(question=question, batches=batches):
                    outputs, _, _ = await self.turn(question, 'intl', batches, draw=False)
                    self.assertEqual(outputs[key]['status'], 'ok')
                    self.assertIn('201', str(outputs[key]['data']))
                    self.assertEqual(outputs[source]['status'], 'query_server_unsupported')

    async def test_negative_mentions_cannot_authorize_a_substitute_when_the_source_is_missing(self):
        for question in ('只查 EN 这期卡池，不要 JP', 'EN这期卡池有哪些，不要查日服',
                         '问 EN 这期卡池有哪些，不是 JP', 'EN这期卡池有哪些，别用日服资料',
                         '不是 JP，是 EN 这期卡池有哪些', 'EN这期卡池有哪些，不能用日服代替'):
            with self.subTest(question=question):
                outputs, _, _ = await self.turn('/问 '+question, 'intl', (('site', 'jp'),), draw=False)
                self.assertEqual(outputs['jp']['status'], 'query_server_mismatch')
                self.assertEqual(outputs['site']['data']['region'], 'en')
        self.case.repo.for_query_region.side_effect = DataError('missing')
        outputs, _, _ = await self.turn('/问 EN这期卡池有哪些，不要查日服', 'intl', (('site', 'jp'),),
                                        draw=False, missing=True)
        self.assertEqual(outputs['site']['status'], 'source_unavailable')
        self.assertEqual(outputs['jp']['status'], 'query_server_mismatch')
        self.assertNotIn('jp卡池', str(outputs))

    async def test_site_only_answer_is_revoked_if_publication_changes_before_intent(self):
        from ournotes_bot.application.backend_protocol import ProtocolError
        case = self.case
        raw = dict(self.request(), trigger='ask')
        search = ToolCall('site', 'site_search', json.dumps(dict(resource='gachas', server='intl', query='当前')))
        case.client.request.side_effect = [case.result(calls=(search,)), case.result('查过了。')]
        with patch.object(case, 'request', return_value=raw), patch('ournotes_bot.application.site_lookup.verify_catalog'):
            plan, _ = await case.prepare_native('/问 EN这期卡池有哪些', seq=self.seq)
        self.assertTrue(plan['send_allowed'])
        case.repo.metadata['text_version'] = 'new-intl'
        with self.assertRaisesRegex(ProtocolError, 'inactive_delivery'):
            case.event(plan, 'intent')

    async def test_oversized_search_does_not_issue_handles_or_revoke_the_earlier_pool(self):
        case = self.case
        intl = case.repo.for_query_region.return_value
        # The first detail fits on its own. Its candidate page exceeds the site budget.
        card = replace(intl.cards[0], id=73, title='未发出的候选', localized={})
        intl.cards = [card] + [replace(card, id=i, title='长'*2500) for i in range(74, 81)]
        for server, pool_id in (('jp', 101), ('intl', 201)):
            with self.subTest(server=server):
                raw = dict(self.request(), trigger='ask')
                self.bodies.clear()
                calls = (
                    ToolCall('pool', 'site_search', json.dumps(
                        dict(resource='gachas', server=server, query=str(pool_id)))),
                    ToolCall('page', 'site_search', json.dumps(dict(resource='cards', server='intl', query=''))),
                    ToolCall('guess', 'site_read', json.dumps(dict(handle='item2'))),
                    ToolCall('read', 'site_read', json.dumps(dict(handle='item1'))),
                )
                case.client.request.side_effect = [case.result(calls=(call,)) for call in calls] + [case.result('查过了')]
                with patch.object(case, 'request', return_value=raw), patch('ournotes_bot.application.site_lookup.verify_catalog'):
                    plan, _ = await case.prepare_native('/问 比较 JP 和 EN 这期卡池详情', seq=self.seq)
                case.acknowledge(plan)
                outputs = self.tool_outputs()
                self.assertEqual(outputs['page']['status'], 'model_input_too_large')
                self.assertEqual(outputs['guess']['status'], 'query_entity_mismatch')
                self.assertNotIn(card.title, str(outputs))
                pool = outputs['pool']['data']['items'][0]
                detail = outputs['read']['data']
                self.assertEqual((detail['handle'], detail['server'], detail['fields']['id']),
                                 (pool['handle'], server, pool_id))
