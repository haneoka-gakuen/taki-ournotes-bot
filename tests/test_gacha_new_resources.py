"""Synthetic 1.4 non-card gacha regression: no unreleased prize IDs or real hidden rates."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from ournotes_bot.domain.info_catalog import GachaInfo, GachaOffer, GachaPrize, CardRef
from ournotes_bot.sources.haneoka.gacha_details import compact_pool, with_gacha_details
from ournotes_bot.sources.haneoka.catalog_assets import asset_url
from ournotes_bot.query.gacha_query import execute_gacha
from ournotes_bot.rendering.event_gacha_html import _pool as html_pool
from ournotes_bot.rendering.gacha_sheet import items, points
from test_info_queries import Repository, catalog, card, NOW


def pool_fixture(show=False):
    sticker = {'resourceType': 17, 'resourceId': 901, 'rarity': 0,
               'name': ['fixture sticker'], 'image': '', 'count': 1, 'rate': .5, 'pickup': False}
    item = {'resourceType': 1, 'resourceId': 901, 'rarity': 0,
            'name': ['fixture item'], 'image': '', 'count': 2, 'rate': .3, 'pickup': False}
    item2 = dict(item, resourceId=902, rate=.2)
    return {'id': '8001', 'showPrizeRatio': show, 'rewards': [sticker, item, item2],
            'rates': [{'resourceType':'Degree', 'rarity':0, 'weight':50000, 'rate':.5, 'prizes':[sticker]},
                      {'resourceType':'Item', 'rarity':0, 'weight':30000, 'rate':.3, 'prizes':[item]},
                      {'resourceType':'Item', 'rarity':0, 'weight':20000, 'rate':.2, 'prizes':[item2]}],
            'drawOptions':[], 'ticketItem':{}, 'appeal':[]}


def model(show=False, start=NOW-100):
    detail = compact_pool(pool_fixture(show))
    identity = {'server':'jp', 'releaseId':'fixture'}
    shop = {'id':'9001', 'currency':{'resourceType':7,'resourceId':8001},
            'startAt':[NOW-100], 'endAt':[NOW+100],
            'products':[{'reward':{'resourceType':18, 'resourceId':903, 'kind':'Background', 'count':1},
                         'cost':50, 'limit':1, 'resetType':1, 'paymentSteps':[], 'paymentStepResourceCounts':[],
                         'startAt':[0], 'endAt':[0]}]}
    documents = {'gacha-details':{'identity':identity,'pools':{'8001':detail},'points':{'9001':shop}}}
    record = GachaInfo(8001,'fixture pool',{'zh':'fixture pool'},category='ticket',
                       start_at=start,end_at=NOW+100,available_relations=frozenset({'pickup_cards'}))
    return with_gacha_details([record], documents, identity, lambda t:t[0] or None, lambda p:p or '')[0]


class GachaNewResourcesTests(TestCase):
    def test_hidden_noncards_keep_typed_identity_and_validated_weight(self):
        record = model()
        self.assertIn('detail', record.available_relations)
        self.assertFalse(record.show_prize_ratio)
        self.assertEqual({(p.resource_type,p.id) for p in record.items}, {(17,901),(1,901),(1,902)})
        self.assertTrue(all(p.rate is None for p in record.items))
        self.assertEqual({r.total_weight for r in record.rates}, {100000})
        self.assertEqual({r.resource_type:r.weight for r in record.rates},{1:50000,17:50000})
        self.assertEqual([(o.reward_type,o.reward_id,o.cost,o.limit) for o in record.offers],
                         [(18,903,50,1)])
        self.assertEqual(record.prizes, ())
        bad=pool_fixture()
        bad['rates'].pop()
        with self.assertRaises(ValueError):
            compact_pool(bad)

    def test_tampered_cached_total_cannot_renormalize_partial_weights(self):
        from ournotes_bot.sources.haneoka.gacha_details import _pool
        detail = compact_pool(pool_fixture())
        detail['rates'][0][3] -= 1
        with self.assertRaises(ValueError):
            _pool(GachaInfo(8001,'fixture',{}), detail, {}, lambda p:p or '')

    def test_hidden_prizes_and_background_render_without_odds(self):
        record = model()
        answer=execute_gacha('8001',Repository(catalog(gachas=(record,))),now=NOW)
        self.assertEqual(answer.status,'success')
        self.assertIn('fixture sticker',answer.text)
        self.assertIn('背景',answer.text)
        self.assertNotIn('%',answer.text)
        view=answer.views[0]
        data=html_pool(view,lambda p:p or '', 'zh', 9)
        self.assertTrue(all(p['prob']=='' for p in data['items']+data['groups']))
        self.assertEqual({p['kind'] for p in data['items']},{'Item','Degree'})
        self.assertEqual(data['shops'][0]['goods'][0]['kind'],'Background')
        self.assertEqual(data['shops'][0]['goods'][0]['cost'],50)
        c=Mock()
        c.title.return_value=0
        items(c,0,record)
        self.assertEqual([x.args[1] for x in c.title.call_args_list],['道具','贴纸'])
        self.assertFalse(any('%' in str(x) for x in c.text.call_args_list))
        with patch('ournotes_bot.rendering.gacha_sheet.price_bar',return_value=0), patch('ournotes_bot.rendering.gacha_sheet.price') as price:
            points(c,0,record.offers,{},False)
            price.assert_called_once()

    def test_future_special_pool_does_not_expose_contents(self):
        record=model(start=NOW+1)
        answer=execute_gacha('8001',Repository(catalog(gachas=(record,))),now=NOW)
        self.assertEqual(answer.status,'success')
        self.assertNotIn('fixture sticker',answer.text)
        selected=answer.views[0].gacha_sheet.records[0]
        self.assertEqual(selected.items, ())
        self.assertEqual(selected.offers, ())
        self.assertEqual(selected.rates, ())
        opened=execute_gacha('8001',Repository(catalog(gachas=(record,))),now=NOW+1)
        self.assertIn('fixture sticker',opened.text)

    def test_partial_future_offers_and_hidden_fallback_prizes(self):
        offer=GachaOffer(9002,7,8001,17,904,1,25,1,1,NOW+1,NOW+100,
                         'future sticker','')
        record=replace(model(start=NOW+1),items=(),rates=(),offers=(offer,))
        answer=execute_gacha('8001',Repository(catalog(gachas=(record,))),now=NOW)
        self.assertNotIn('future sticker',answer.text)
        self.assertEqual(answer.views[0].gacha_sheet.records[0].offers, ())
        # Guard the render/query boundary too, even if a fallback record was
        # constructed with a numeric rate instead of the sanitized source model.
        ref=CardRef(2,90)
        hidden=replace(record,category='stars',start_at=NOW-10,offers=(),
                       prizes=(GachaPrize(ref,4,.98765),),pickup_cards=(ref,),
                       show_prize_ratio=False)
        repo=Repository(catalog(gachas=(hidden,),cards=(card(90),)))
        answer=execute_gacha('8001',repo,now=NOW)
        self.assertNotIn('98.765%',answer.text)
        self.assertEqual(html_pool(answer.views[0],lambda p:p or '', 'zh',9)['picks'][0][0]['prob'],'')
        self.assertTrue(all(row.prize_rate is None for row in answer.views[0].rows))

    def test_only_ordinary_sticker_ticket_can_show_verified_single_odds(self):
        from ournotes_bot.sources.haneoka.gacha_details import _pool
        draw = dict(drawCount=1, currency=['券'], price=1, gachaPoint=0,
                    guaranteedNew=False, guaranteedCount=0, limitCount=0, resetType=0, monthlyPassIds=[])
        row = dict(pool_fixture(), ticketItem={'id': 1}, guaranteeRule='slot',
                   drawOptions=[draw, dict(draw, drawCount=10, guaranteedCount=1)])
        ticket = GachaInfo(8001, 'fixture pool', {}, category='ticket', start_at=NOW-1, end_at=NOW+1)
        detail = compact_pool(row)
        record = _pool(ticket, detail, {}, lambda _: '')
        self.assertTrue(record.single_draw_rates)
        self.assertFalse(record.show_prize_ratio)
        self.assertEqual([p.rate for p in record.items], [.5, .3, .2])
        for opening in (None, NOW+1):
            answer = execute_gacha('8001', Repository(catalog(gachas=(replace(record, start_at=opening),))), now=NOW)
            self.assertNotIn('%', answer.text)
            self.assertFalse(answer.views[0].gacha_sheet.records[0].single_draw_rates)
        for changes in (dict(guaranteeRule='unknown'), dict(pickUpSelectCount=1), dict(showPrizeRatio=None),
                        dict(ticketItem={}), dict(drawOptions=[dict(draw, guaranteedNew=True)]),
                        dict(drawOptions=[dict(draw, guaranteedCount=1)]), dict(drawOptions=[])):
            with self.subTest(changes=changes):
                masked = _pool(ticket, compact_pool(dict(row, **changes)), {}, lambda _: '')
                self.assertFalse(masked.single_draw_rates)
                self.assertEqual(len(masked.items), 3)
                self._assert_no_visible_odds(masked)
        for changes in (dict(rule='other'), dict(pickUpSelectCount=None), dict(showPrizeRatio='false'),
                        dict(draws=[dict(draw, guaranteedCount=1)]), dict(draws=[dict(draw, guaranteedNew=True)])):
            self._assert_no_visible_odds(_pool(ticket, dict(detail, **changes), {}, lambda _: ''))
        self._assert_no_visible_odds(_pool(replace(ticket, category='stars'), detail, {}, lambda _: ''))

    def test_visible_raw_rates_are_not_fes_adjusted(self):
        record = model(True)
        self.assertTrue(record.show_prize_ratio)
        self.assertEqual([p.rate for p in record.items],[.5,.3,.2])
        self.assertEqual({r.resource_type:r.weight/r.total_weight for r in record.rates},{1:.5,17:.5})
        # Visible member/snapshot card groups retain the exact source ratio.
        base=pool_fixture(True)
        groups=[]
        for kind, name, weight in ((2,'MemberCard',600),(3,'SupportCard',600),(1,'Item',8800)):
            p={'resourceType':kind,'resourceId':100+kind,'rarity':4 if kind in (2,3) else 0,
               'name':['test'],'image':'','count':1,'rate':weight/10000,'pickup':kind!=1}
            groups.append({'resourceType':name,'rarity':p['rarity'],'weight':weight,
                           'rate':weight/10000,'prizes':[p]})
        base['rates']=groups
        base['rewards']=[r for g in groups for r in g['prizes']]
        compact=compact_pool(base)
        self.assertEqual([r[3] for r in compact['rates']],[600,600,8800])

    def _assert_no_visible_odds(self, record):
        self.assertFalse(record.show_prize_ratio)
        self.assertTrue(all(p.rate is None for p in (*record.items, *record.prizes)))
        answer = execute_gacha('8001', Repository(catalog(gachas=(record,))), now=NOW)
        self.assertNotIn('%', answer.text)
        data = html_pool(answer.views[0], lambda p: p or '', 'zh', 9)
        self.assertTrue(all(p['prob'] == '' for p in data['items'] + data['groups']))
        c = Mock()
        c.title.return_value = 0
        items(c, 0, record)
        self.assertFalse(any('%' in str(x) for x in (*c.title.call_args_list, *c.text.call_args_list)))

    def test_old_hidden_cache_and_unconfirmed_live_flag_fail_closed(self):
        from ournotes_bot.sources.haneoka.gacha_details import _pool
        fixture = pool_fixture(False)
        wanted = [dict(p, rate=r) for p, r in zip(fixture['rewards'][1:], (.6, .4), strict=True)]
        fixture['rewards'] = wanted
        fixture['rates'] = [{'resourceType': 'Item', 'rarity': 0, 'weight': 10000, 'rate': 1, 'prizes': wanted}]
        original = GachaInfo(8001, 'fixture pool', {}, category='stars', start_at=NOW-100, end_at=NOW+100)
        legacy = compact_pool(fixture)
        legacy.pop('showPrizeRatio')
        legacy.pop('totalWeight')
        legacy['items'] = [row[1:] for row in legacy['items']]
        identity = {'server': 'jp', 'releaseId': 'fixture'}
        record = with_gacha_details([original], {'gacha-details': {'identity': identity, 'pools': {'8001': legacy}}},
                                    identity, lambda t: t[0] or None, lambda p: p or '')[0]
        self.assertEqual(len(record.items), 2)
        self._assert_no_visible_odds(record)
        for flag in (None, 'true', 1):
            fixture['showPrizeRatio'] = flag
            compact = compact_pool(fixture)
            self.assertFalse(compact['showPrizeRatio'])
            compact['showPrizeRatio'] = flag
            self._assert_no_visible_odds(_pool(original, compact, {}, lambda p: p or ''))
        fixture.pop('showPrizeRatio')
        self._assert_no_visible_odds(_pool(original, compact_pool(fixture), {}, lambda p: p or ''))

    def test_partial_group_mass_disables_odds_at_producer_and_cache_boundaries(self):
        from ournotes_bot.sources.haneoka.gacha_details import _pool
        fixture = pool_fixture(True)
        # Both copies of a visible group agree structurally but 40% is missing.
        only = dict(fixture['rewards'][1], rate=.6)
        fixture['rewards'] = [only]
        fixture['rates'] = [{'resourceType': 'Item', 'rarity': 0, 'weight': 10000, 'rate': 1, 'prizes': [only]}]
        compact = compact_pool(fixture)
        self.assertFalse(compact['showPrizeRatio'])
        original = GachaInfo(8001, 'fixture pool', {}, category='stars', start_at=NOW-100, end_at=NOW+100)
        record = _pool(original, compact, {}, lambda p: p or '')
        self.assertEqual(len(record.items), 1)
        self._assert_no_visible_odds(record)
        compact['showPrizeRatio'] = True  # old/tampered cache cannot certify itself
        self._assert_no_visible_odds(_pool(original, compact, {}, lambda p: p or ''))
        fixture['rates'][0]['rate'] = .6  # whole source lot missing, other identities still known
        compact = compact_pool(fixture)
        self.assertEqual(len(compact['items']), 1)
        self.assertFalse(compact['showPrizeRatio'])

    def test_complete_visible_probability_contract_survives_four_regions_and_float_rounding(self):
        from ournotes_bot.sources.haneoka.gacha_details import _pool
        from ournotes_bot.domain.regions import CURRENT_REGION, REGIONS
        fixture = pool_fixture(True)
        groups = []
        for kind, name, rank, weight, rates in (
            (2, 'MemberCard', 4, 600, (.005, .05500000000000001)),
            (3, 'SupportCard', 4, 600, (.01, .05)),
            (2, 'MemberCard', 3, 850, (.085,)),
            (2, 'MemberCard', 2, 3550, (.355,)),
            (3, 'SupportCard', 3, 1700, (.17,)),
            (3, 'SupportCard', 2, 2700, (.27,)),
        ):
            prizes = [{'resourceType': kind, 'resourceId': rank*10+i, 'rarity': rank, 'name': ['fixture'],
                       'count': 1, 'rate': rate, 'pickup': rank == 4 and i == 1}
                      for i, rate in enumerate(rates, 1)]
            groups.append({'resourceType': name, 'rarity': rank, 'weight': weight, 'rate': weight/10000,
                           'prizes': prizes})
        fixture['rates'] = groups
        fixture['rewards'] = [p for g in groups for p in g['prizes']]
        documents = {key: {str(p['resourceId']): {} for p in fixture['rewards'] if p['resourceType'] == kind}
                     for kind, key in ((2, 'cards'), (3, 'support-cards'))}
        compact = compact_pool(fixture)
        self.assertTrue(compact['showPrizeRatio'])
        original = GachaInfo(8001, 'fixture pool', {}, category='stars', start_at=NOW-100, end_at=NOW+100)
        record = _pool(original, compact, documents, lambda p: p or '')
        self.assertTrue(record.show_prize_ratio)
        self.assertEqual({(p.card.resource_type, p.card.id): p.rate for p in record.prizes}[(2, 41)], .005)
        self.assertEqual({(p.card.resource_type, p.card.id): p.rate for p in record.prizes}[(3, 41)], .01)
        self.assertEqual({r.resource_type: r.weight/r.total_weight for r in record.rates if r.rarity == 4}, {2: .06, 3: .06})
        cards = tuple(card(p['resourceId'], support=p['resourceType'] == 3) for p in fixture['rewards'])
        for region in REGIONS.values():
            token = CURRENT_REGION.set(region)
            try:
                answer = execute_gacha('8001', Repository(catalog(gachas=(record,), cards=cards)), now=NOW)
                data = html_pool(answer.views[0], lambda p: p or '', 'zh', 9)
                self.assertEqual({r['prob'] for r in data['groups'] if r['rarity'] == 4}, {'6%'})
            finally:
                CURRENT_REGION.reset(token)

    def test_background_thumbnail_narrow_asset_family(self):
        prefix='/assets/jp/Assets/AddressableResources/thumbnail/Event/'
        release='r-'+'1'*20
        self.assertIn('bg_event_fixture_01.png',asset_url(prefix+'01/bg_event_fixture_01.png',release))
        with self.assertRaises(ValueError):
            asset_url(prefix+'../bg_event_fixture_01.png',release)
