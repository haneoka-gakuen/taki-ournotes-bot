"""Operating-server activity dates never come from another region's calendar."""
from dataclasses import replace
import json
import time
import unittest
from unittest.mock import Mock, patch

import test_chat_site_regions as regions
from ournotes_bot.application.site_lookup import SiteLookup
from ournotes_bot.domain.info_catalog import CardRef
from ournotes_bot.domain.model_calls import ModelError, ToolCall
from ournotes_bot.domain.regions import REGIONS
from ournotes_bot.sources.moenotes_events import EventSnapshot, SourceError


class SiteEventRegionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = regions.ChatSiteRegionTests.asyncSetUp
    request = regions.ChatSiteRegionTests.request

    async def test_supplemental_search_cannot_override_an_operating_event_or_a_miss(self):
        now = int(self.case.now * 1000)
        event = EventSnapshot('kr', '3', '本服活动', 'nowOn', now-60000, now+60000, ())
        site = ToolCall('site', 'site_search', json.dumps(dict(resource='events', server='intl', query='当前')))
        catalog = ToolCall('catalog', 'catalog_info', json.dumps(dict(kind='event', query='当前')))
        for code, source, calls in (('en', SourceError('not_found'), (catalog, site)), ('kr', event, (site, catalog))):
            raw = dict(self.request(), trigger='ask')
            self.case.client.request.side_effect = [self.case.result(calls=calls), self.case.result('查过了。')]
            with self.subTest(code=code), patch.object(self.case, 'request', return_value=raw), \
                    patch.object(self.case.repo.event_cutoffs, 'event', side_effect=[source]) as read, \
                    patch('ournotes_bot.application.site_lookup.verify_catalog') as verify:
                plan, attempts = await self.case.prepare_native(f'/问 {code.upper()}这期活动是什么', seq=self.seq)
                self.case.acknowledge(plan)
                self.assertEqual(len(attempts), 2)
                self.assertEqual([call.args[0] for call in read.call_args_list], [code])
                outputs = {row['tool_call_id']: json.loads(row['content'])
                           for row in self.bodies[-1]['messages'] if row['role'] == 'tool'}
                self.assertEqual(outputs['site']['status'], 'query_server_unsupported')
                self.assertNotIn('intl活动', str(outputs))
                self.assertEqual(outputs['catalog']['status'], 'ok' if code == 'kr' else 'not_found')
                self.assertEqual('本服活动' in str(outputs), code == 'kr')
                verify.assert_not_called()

    def lookup(self, **kwargs):
        return SiteLookup(self.case.repo, '活动与卡池', verify=Mock(), allow_rewrite=True,
                          allow_intl_catalog=True, clock=lambda: self.case.now, max_operations=10, **kwargs)

    @staticmethod
    def search(site, region, query, resource='events', server='intl'):
        return json.loads(site.execute('site_search', dict(resource=resource, server=server, query=query),
                                       time.monotonic()+5, region=region))

    @staticmethod
    def detail(site, handle):
        return json.loads(site.execute('site_read', dict(handle=handle), time.monotonic()+5))['fields']

    async def test_query_rewrites_cannot_reach_an_unrelated_calendar(self):
        for code in ('kr', 'en'):
            site = self.lookup()
            for query in ('当前', '最近', '历史', '', '8', 'intl活动'):
                with self.subTest(code=code, query=query), self.assertRaisesRegex(ModelError, 'query_server_unsupported'):
                    self.search(site, REGIONS[code], query)
            self.assertFalse(site.handles)
            site.verify.assert_not_called()
            default = self.lookup(default_region=REGIONS[code])
            with self.assertRaisesRegex(ModelError, 'query_server_unsupported'):
                self.search(default, None, '当前')
            default.verify.assert_not_called()

    async def test_related_cards_and_pools_do_not_grant_event_dates_or_handles(self):
        intl = self.case.repo.for_query_region.return_value
        links = [dict(kind='相关活动', id='8', name='intl活动', start='tw-event-start', end='tw-event-end'),
                 dict(kind='相关卡池', id='201', name='intl卡池', start='pool-start', end='pool-end')]
        intl.cards = [replace(intl.cards[0], id=73, catalog={'relations': links})]
        intl.activities = [replace(intl.activities[0], pickup_cards=(CardRef(2, 73),))]
        intl.gachas = [replace(intl.gachas[0], pickup_cards=(CardRef(2, 73),))]
        for code in ('kr', 'en'):
            site = self.lookup(default_region=REGIONS[code])
            card = self.search(site, None, '73', 'cards')
            fields = self.detail(site, card['items'][0]['handle'])
            self.assertNotIn('tw-event-', str(fields))
            self.assertIn('pool-start', str(fields))
            pool = self.search(site, REGIONS[code], '201', 'gachas')
            pool_fields = self.detail(site, pool['items'][0]['handle'])
            for row in (fields, pool_fields):
                event, = [item for item in row['related'] if item['resource'] == 'events']
                self.assertEqual(event['id'], 8)
                self.assertIsNone(event['handle'])
            self.assertFalse(any(resource == 'events' for resource, _ in site.handles.values()))

    async def test_detail_rechecks_an_earlier_handle_after_the_operating_region_is_bound(self):
        site = self.lookup()
        earlier = self.search(site, None, '8')['items'][0]['handle']
        self.search(site, REGIONS['kr'], '201', 'gachas')
        with self.assertRaisesRegex(ModelError, 'query_server_unsupported'):
            self.detail(site, earlier)

    async def test_supported_calendar_retains_its_own_candidates_and_details(self):
        for code in ('jp', 'tw'):
            region = REGIONS[code]
            site = self.lookup(default_region=REGIONS['en'])
            for query in ('当前', '8'):
                result = self.search(site, region, query, server=region.catalog)
                item, = result['items']
                self.assertTrue(item['active'])
                self.assertEqual(item['title'], region.catalog+'活动')
                fields = self.detail(site, item['handle'])
                self.assertEqual(fields['title'], item['title'])
                self.assertEqual(fields['start_at'], item['start_at'])

    async def test_shared_card_cannot_issue_jp_pool_handles_for_other_defaults(self):
        repo = self.case.repo
        links = [dict(kind='相关卡池', id='101', name='jp卡池', start='jp-only', end='jp-end')]
        repo.cards = [replace(repo.cards[0], id=73, catalog={'relations': links})]
        for region in (None, REGIONS['jp']):
            site = self.lookup(default_region=REGIONS['kr'])
            card = self.search(site, region, '73', 'cards', server='jp')
            fields = self.detail(site, card['items'][0]['handle'])
            pool, = [row for row in fields['related'] if row['resource'] == 'gachas']
            self.assertEqual(bool(pool['handle']), region is not None)
            self.assertEqual('jp-only' in str(fields), region is not None)

    async def test_static_catalog_does_not_present_tw_windows_as_kr_or_en_dates(self):
        from ournotes_bot.application.replies import render_prepared
        for question, query in (('EN活动 8 什么时候结束', '8'), ('韩国服活动列表', '列表')):
            raw = dict(self.request(), trigger='ask')
            call = ToolCall('catalog', 'catalog_info', json.dumps(dict(kind='event', query=query, show_image=True)))
            self.case.client.request.side_effect = [self.case.result(calls=(call,)), self.case.result('查到活动了。')]
            with self.subTest(question=question), patch.object(self.case, 'request', return_value=raw), \
                    patch('ournotes_bot.application.chat_agent.render_prepared', wraps=render_prepared) as draw:
                plan, _ = await self.case.prepare_native('/问 '+question, seq=self.seq)
                self.case.acknowledge(plan)
                self.assertEqual(plan['parts'][0]['kind'], 'image')
                row, = draw.call_args.args[1].activity.views[0].activity_sheet.records
                self.assertIsNone(row.notice)
                self.assertIsNone(row.start_at)
                self.assertIsNone(row.end_at)
                self.assertIn('开放时间未确认', draw.call_args.args[0])
                self.assertNotIn('时间窗内', draw.call_args.args[0])

    async def test_region_only_tool_query_cannot_select_the_nearest_tw_event(self):
        for question, query, code in (('EN现在有什么活动', 'EN', 'en'), ('韩服有什么活动', '韩服', 'kr')):
            raw = dict(self.request(), trigger='ask')
            call = ToolCall('catalog', 'catalog_info', json.dumps(dict(kind='event', query=query, show_image=True)))
            self.case.client.request.side_effect = [self.case.result(calls=(call,)), self.case.result('没有查到。')]
            with self.subTest(question=question), patch.object(self.case, 'request', return_value=raw), \
                    patch.object(self.case.repo.event_cutoffs, 'event', side_effect=SourceError('not_found')) as lookup:
                plan, _ = await self.case.prepare_native('/问 '+question, seq=self.seq)
                self.case.acknowledge(plan)
                self.assertEqual(plan['parts'][0]['kind'], 'text')
                self.assertEqual([call.args[0] for call in lookup.call_args_list], [code])
                outputs = [json.loads(row['content']) for row in self.bodies[-1]['messages'] if row['role'] == 'tool']
                self.assertEqual(outputs[0]['status'], 'not_found')
                self.assertNotIn('intl活动', str(outputs))
