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
    def test_points_exchange_is_one_way_and_requires_a_visible_destination(self):
        a = GachaInfo(801, 'source', {}, category='stars', start_at=NOW-10, end_at=NOW+5)
        b = replace(a, id=802, title='destination', start_at=NOW+6, end_at=NOW+15)
        reward = dict(kind='GachaPoint', resourceType=7, resourceId=b.id, count=2)
        product = dict(reward=reward, cost=3, limit=4, resetType=1, startAt=[0], endAt=[0])
        shop = dict(id='91', startAt=[NOW-5], endAt=[NOW+20], products=[product],
                    currency=dict(kind='GachaPoint', resourceType=7, resourceId=a.id))
        ident = dict(server='jp')
        records = [a, b]
        index = {str(p.id): dict(id=str(p.id), category='stars') for p in records}
        details = dict(identity=ident, points={'91': shop})
        doc = {'gacha-details': details, 'gacha': index, 'support-cards': {'802': {}}}

        def project():
            return with_gacha_details(records, doc, ident, lambda t:t[0] or None, lambda p:p or '')

        for server in ('jp', 'intl'):
            ident['server'] = server
            source, dest = project()
            self.assertFalse(dest.offers)
            transfer, = source.offers
            self.assertEqual((transfer.currency_id, transfer.reward_type, transfer.reward_id,
                              transfer.cost, transfer.quantity, transfer.start_at, transfer.end_at),
                             (801, 7, 802, 3, 2, NOW-5, NOW+20))
            repo = Repository(catalog(gachas=(source, dest)))
            self.assertNotIn('/查卡池 802', execute_gacha('801', repo, now=NOW-6).text)
            result = execute_gacha('801', repo, now=NOW+6)
            self.assertIn('本池 3 点换卡池 #802 的 2 点', result.text)
            self.assertIn('/查卡池 802', [row.command for row in result.views[0].rows])
            self.assertNotIn('/查卡池 802', result.text)
            self.assertNotIn('·', result.text)
            item, = html_pool(result.views[0], lambda _: '', 'zh', 9)['shops'][0]['goods']
            self.assertEqual((item['kind'], item['id'], item['cost'], item['count']),
                             ('GachaPoint', 802, 3, 2))
            canvas = Mock()
            points(canvas, 0, source.offers, {}, False)
            self.assertTrue(any('#802' in str(call) for call in canvas.text.call_args_list))
        for pool in records:
            row = dict(id=str(pool.id), rewards=[], drawOptions=[], pointConversionDisabled=True)
            details['pools'] = {str(pool.id): compact_pool(row)}
            self.assertFalse(project()[0].offers)
        details.pop('pools')
        for marker in (True, 'true', 1):
            index['802']['__contentPreview'] = marker
            self.assertFalse(project()[0].offers)
        index['802'].clear()
        self.assertFalse(project()[0].offers)
        index['802'] = dict(id='802', category='stars')
        shop['currency']['kind'] = 'Item'
        self.assertFalse(project()[0].offers)
        shop['currency']['kind'] = 'GachaPoint'
        for invalid in (dict(reward=dict(reward, kind='Item')), dict(reward=dict(reward, resourceId=801)),
                        dict(reward=dict(reward, resourceId=804)), dict(paymentSteps=[1]), dict(cost=0)):
            shop['products'] = [dict(product, **invalid), product]
            self.assertEqual(project()[0].offers, (transfer,))
        records.pop()
        self.assertFalse(project()[0].offers)

    def test_transfers_keep_the_card_grid_and_do_not_change_the_four_card_threshold(self):
        from ournotes_bot.rendering.gacha_sheet import compact_shop
        card_offer = GachaOffer(5, 7, 804, 2, 1, 1, 200, 0, 1, NOW, NOW+90)
        cards = tuple(replace(card_offer, reward_id=i) for i in range(1, 6))
        transfer = replace(card_offer, reward_type=7, reward_id=805, cost=1)
        pool = GachaInfo(804, 'fixture', {}, category='stars', pickup_cards=(CardRef(2, 1),))
        for n in (0, 4, 5):
            self.assertEqual(compact_shop(pool, cards[:n] + (transfer,)), n == 5)
        self.assertFalse(compact_shop(pool, cards + (replace(transfer, reward_type=17),)))

    def test_cached_sp_does_not_skip_point_goods_without_an_event_shop(self):
        from ournotes_bot.sources.haneoka.catalog import _exchange_details
        ident = dict(server='jp', releaseId='test')
        currency = dict(resourceType=7, kind='GachaPoint', resourceId=8001)
        entry = dict(id='91', category=['fixture'], startAt=[NOW], endAt=[NOW+100])
        reward = dict(resourceType=17, kind='Degree', resourceId=654321, count=1)
        product = dict(id='81', reward=reward, cost=10, limit=0, resetType=1, startAt=[0], endAt=[0])
        shop = dict(entry, currency=currency, products=[product])
        full = dict(shop, products=[dict(product, reward=dict(reward, name=['[ステッカー]冬'], image='art'))])
        detail = compact_pool(dict(pool_fixture(), ticketItem=dict(id=654321), pointConversionDisabled=True))
        details = dict(identity=ident, pools={'8001': detail}, points={'91': shop}, sp={})
        docs = {'events': {}, 'gacha-details': details}
        get = Mock(side_effect=[dict(entries={'91': entry}), dict(items={'91': full}, missing=[])])
        _exchange_details(docs, ident, get)
        self.assertEqual(get.call_count, 2)
        base = replace(model(), offers=())
        record, = with_gacha_details([base], docs, ident, lambda t:t[0] or None, lambda p:p or '')
        item, = record.offers
        self.assertEqual((item.title, item.image_url), ('冬', 'art'))
        result = execute_gacha('8001', Repository(catalog(gachas=(record,))), now=NOW)
        goods = html_pool(result.views[0], lambda _: '', 'zh', 9)['shops'][0]['goods']
        self.assertEqual([(g['kind'], g['id']) for g in goods], [('Degree', 654321)])
        details['points'] = {}
        _exchange_details(docs, ident, get)
        self.assertEqual(get.call_count, 2)

    def test_fixed_free_ten_draw_uses_its_own_window_and_limit(self):
        from ournotes_bot.domain.info_catalog import GachaDraw
        from ournotes_bot.rendering.event_gacha_html import build_event_gacha
        draw = GachaDraw(10, '星钻', 0, 0, 1, 1, (), first_price=-1)
        pool = GachaInfo(881, '每日招募', {}, category='stars', draws=(draw,),
                         available_relations=frozenset({'detail'}), start_at=NOW, end_at=NOW+86399)
        entries = tuple(replace(pool, id=881+i, start_at=NOW+86400*i, end_at=NOW+86400*i+86399)
                        for i in range(3))
        repo = Repository(catalog(gachas=entries))
        for p in entries:
            # Catalog windows use [start, end). During a gap no previous draw carries over.
            self.assertEqual(execute_gacha('当前', repo, now=p.end_at).status, 'no_results')
            for stamp in (p.start_at, p.end_at-0.01):
                current = execute_gacha('当前', repo, now=stamp)
                self.assertEqual(current.views[0].gacha_sheet.records, (p,))
                self.assertIn('免费十连', current.public_text)
                self.assertNotIn('星钻 ×0', current.public_text)
                self.assertNotIn('保底', current.public_text)
                self.assertNotIn('获 0 招募点数', current.public_text)
                data = build_event_gacha(current.views[0], lambda _: None).model['detail']
                self.assertEqual(data['type'], '免费十连')
                self.assertFalse(data['minimum'])
                self.assertEqual(data['draws'][0]['limitCount'], 1)
            self.assertIn('限 1 次', execute_gacha(str(p.id), repo, now=p.start_at).public_text)
        listing = execute_gacha('列表', repo, now=NOW)
        self.assertNotIn('·', listing.public_text)
        self.assertEqual([e['type'] for e in build_event_gacha(listing.views[0], lambda _: None).model['entries']],
                         ['免费十连'] * 3)
        for edit in (dict(price=100), dict(reset_type=2), dict(limit=0), dict(points=1),
                     dict(pass_ids=(1,)), dict(first_price=0), dict(count=1)):
            self.assertFalse(replace(pool, draws=(replace(draw, **edit),)).free_ten)
        for category in ('ad','pass','ticket'):
            self.assertFalse(replace(pool, category=category).free_ten)

    def test_free_ten_keeps_real_draw_fields_through_the_compact_cache(self):
        option = dict(drawCount=10, price=0, firstPrice=-1, currency=['スター'], gachaPoint=0,
                      limitCount=1, resetType=1, monthlyPassIds=[], guaranteedCount=0)
        pool = GachaInfo(811, 'fixture', {}, category='stars', display_condition=3,
                         start_at=NOW, end_at=NOW+100)
        ident = dict(server='intl')
        for key, expected in ((None, True), ('firstPrice', False), ('price', False)):
            draw = {k: v for k, v in option.items() if k != key}
            detail = compact_pool(dict(id='811', rewards=[], rates=[], showPrizeRatio=False, drawOptions=[draw]))
            docs = {'gacha-details': dict(identity=ident, pools={'811': detail})}
            result, = with_gacha_details([pool], docs, ident, lambda _: None, lambda _: '')
            self.assertEqual(result.free_ten, expected)

    def test_point_conversion_flag_does_not_remove_explicit_sticker_and_background_goods(self):
        detail = compact_pool(dict(pool_fixture(), pointConversionDisabled=True))
        ident = dict(server='jp')
        products = [dict(reward=dict(resourceType=k, kind=tag, resourceId=i, count=1, name=[name]),
                         cost=cost, limit=limit, resetType=1, startAt=[0], endAt=[0])
                    for k, tag, i, name, cost, limit in (
                        (18, 'Background', 2, '[背景]花火', 50, 1),
                        (17, 'Degree', 3, '[ステッカー]冬', 10, 0))]
        shop = dict(id='90', currency=dict(resourceType=7, kind='GachaPoint', resourceId=8001),
                    products=products, startAt=[NOW], endAt=[NOW+500])
        docs = {'gacha-details':dict(identity=ident, pools={'8001':detail}, points={'90':shop})}
        template = replace(model(), offers=())
        record, = with_gacha_details([template], docs, ident, lambda t:t[0] or None, lambda p:p or '')
        self.assertTrue(record.point_conversion_disabled)
        self.assertEqual([(o.reward_type, o.cost, o.limit) for o in record.offers], [(18,50,1),(17,10,0)])
        repo = Repository(catalog(gachas=(record,)))
        self.assertFalse(execute_gacha('8001', repo, now=NOW-1).views[0].gacha_sheet.records[0].offers)
        result = execute_gacha('8001', repo, now=NOW)
        self.assertIn('背景 #2 花火', result.text)
        self.assertNotIn('[ステッカー]', result.text)
        self.assertNotIn('获 1 招募点数', result.text)
        self.assertEqual(len(html_pool(result.views[0], lambda _: '', 'zh', 9)['shops'][0]['goods']), 2)

    def test_same_title_and_start_match_the_sp_ticket_for_both_catalogs(self):
        stars = GachaInfo(701, 'star', {'ja': 'winter'}, category='stars', start_at=NOW)
        fes = replace(stars, id=702, names={'ja':'fest'})
        ticket = replace(stars, id=703, category='ticket', ticket_id=888)
        ident = dict(server='jp')
        currency = dict(resourceType=1, resourceId=45, name=['winter SPシール'])
        goods = [dict(reward=dict(resourceType=1, resourceId=i, count=1), cost=50, limit=1,
                      resetType=1, startAt=[0], endAt=[0]) for i in (888,889)]
        shop = dict(id='51', currency=currency, products=goods, startAt=[NOW], endAt=[NOW+100])
        docs = {'gacha-details':dict(identity=ident, sp={'51':shop})}
        def project(*rows):
            return with_gacha_details(rows, docs, ident, lambda t:t[0] or None, lambda p:p or '')
        for server in ('jp','intl'):
            ident['server'] = server
            pool, other, use = project(stars, fes, ticket)
            self.assertEqual([(p.cost,p.ticket_pool_id) for p in pool.offers], [(50,703)])
            self.assertFalse(other.offers)
            self.assertEqual([p.reward_id for p in use.offers], [888])
            for wrong in (replace(stars, start_at=NOW-1), replace(stars, names={'ja':'winter 2'})):
                self.assertFalse(project(wrong, ticket)[0].offers)
            self.assertFalse(project(stars, ticket, replace(ticket,id=704))[0].offers)
            self.assertFalse(project(stars, ticket, replace(stars, id=705))[0].offers)
            for missing in ([], ['', 'winter SPシール'], None):
                shop['currency'] = dict(currency, name=missing)
                pool, use = project(stars, ticket)
                self.assertFalse(pool.offers)
                self.assertEqual([p.reward_id for p in use.offers], [888])
            shop['currency'] = currency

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
