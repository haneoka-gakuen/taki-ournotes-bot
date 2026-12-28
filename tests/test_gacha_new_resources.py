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

    def test_background_thumbnail_narrow_asset_family(self):
        prefix='/assets/jp/Assets/AddressableResources/thumbnail/Event/'
        release='r-'+'1'*20
        self.assertIn('bg_event_fixture_01.png',asset_url(prefix+'01/bg_event_fixture_01.png',release))
        with self.assertRaises(ValueError):
            asset_url(prefix+'../bg_event_fixture_01.png',release)
