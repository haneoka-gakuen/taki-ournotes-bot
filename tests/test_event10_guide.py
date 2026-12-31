"""Event10 bonus completeness and all-attribute challenge regressions."""
import unittest
from copy import deepcopy
import tempfile
from unittest.mock import Mock, patch
from types import SimpleNamespace

from ournotes_bot.domain.activity_guide import full_bonus_targets, bonus_levels, guide_tracks, event_special_rewards, event_special_rewards_pending
from ournotes_bot.rendering.activity_infographic import _bonus_rows


def effect(role, target, ident, kind, curve):
    key = {'band': '_bandId', 'attribute': '_cardType'}[target]
    raw = {'_id': 1000*role+100*kind+ident+(10 if target == 'attribute' else 0), '_eventId': 10,
           '_resourceTypeConstraint': role, '_eventBonusType': kind,
           '_bandId': 0, '_cardType': 0, '_characterId': 0, '_memberCardId': 0,
           '_supportCardId': 0, '_tagId': 0, key: ident}
    raw.update({f'_rank{i}EffectValue': value for i, value in enumerate(curve, 1)})
    return {'resourceTypeConstraint': role, 'bonusType': kind, 'raw': raw,
            'sourceId': raw['_id'], 'sourceTable': 'MasterEventEffect', 'cardType': raw['_cardType'],
            'targets': {target: {'name': [f'{target} {ident}'], 'image': '',
                                 'href': f'/catalog/bands?band={ident}' if target == 'band' else ''}},
            'perRank': [{'rank': i, 'value': value} for i, value in enumerate(curve, 1)]}


def effect_set():
    return [effect(role, target, ident, kind,
                   [2000, 2300, 2600, 2900, 3200] if target == 'band'
                   else [1000, 1200, 1400, 1600, 1800])
            for role, kinds in ((2, (0, 2)), (3, (1, 2)))
            for kind in kinds for target in ('band', 'attribute') for ident in range(1, 6)]



def regional_reward_event():
    def row(table, raw, resource_type, reward_id, resource_id):
        return {'sourceTable': table, 'sourceId': raw['_id'], 'rewardId': reward_id,
                'raw': raw, 'resourceRaw': {'_id': reward_id, '_resourceType': resource_type,
                            '_resourceId': resource_id, '_resourceCount': 1},
                'resourceType': resource_type, 'resourceId': resource_id, 'resourceCount': 1,
                'reward': {'kind': 'Item' if resource_type == 1 else 'Degree',
                           'resourceType': resource_type, 'resourceId': resource_id,
                           'count': 1, 'name': ['fixture'], 'image': ''}}
    rewards = []
    for i in range(1, 9):
        raw = {'_id': i, '_eventId': 10, '_eventPoint': i*30, '_rewardIds': [100+i]}
        reward = row('MasterEventGlobalAchievementReward', raw, 1, 100+i, 1)
        reward['regionalEventPoints'] = {'tw': i*30, 'en': i*20, 'kr': i*10}
        rewards.append(reward)
    for i in range(4):
        raw = {'_id': 20+i, '_eventId': 10, '_rankStart': i*10+1, '_rankEnd': (i+1)*10,
               '_rewardIds': [300+i]}
        rewards.append(row('MasterEventRankingReward', raw, 17, 300+i, 901+i))
    return {'id': '10', 'eventType': 1, 'title': ['fixture'], 'rewards': rewards}


class Event10BonusTests(unittest.TestCase):
    def test_rankings_use_track_groups_and_require_every_same_release_reward(self):
        from ournotes_bot.domain.activity_guide import ranking_rewards
        event = regional_reward_event()
        event.update(rankingDisabled=False, musicRankingDisabled=False, totalMusicRankingEnabled=True)
        single, total, points = ('MasterChallengeMusicRankingReward', 'MasterChallengeMusicTotalRankingReward',
                                 'MasterEventRankingReward')
        tables = {single: [], total: [], points: []}
        for row in event['rewards'][-4:]:
            raw = row['raw']
            tables[points].append({k[1:]: v for k, v in raw.items()})
        master = {'events': {'10': {'tables': tables}}, 'challengeMusicTable': {'rows': [
            dict(eventId=10, liveMusicId=78, rankingRewardGroup=5),
            dict(eventId=10, liveMusicId=21, rankingRewardGroup=9)]},
            'songs': {'78': {'bandId': 2}, '21': {'bandId': 1}}}
        for sid, mid, group, band in ((1, 0, 0, 0), (2, 21, 9, 1), (3, 78, 5, 2)):
            table = single if group else total
            selector = dict(group=group) if group else dict(eventId=10)
            ids = [sid*10, sid*10+1, sid*10+2] if group else [sid*10]
            tier = dict(id=sid, rankStart=1, rankEnd=40, rewardIds=ids, **selector)
            tables[table].append(tier)
            for index, rid in enumerate(ids):
                kind, key, count = ((17, sid, 1), (1, 33, 7), (1, 27+band, 80))[index]
                event['rewards'].append(dict(
                    sourceTable=table, sourceId=sid, musicId=mid, raw={'_'+k: v for k, v in tier.items()},
                    rewardId=rid, resourceType=kind, resourceId=key, resourceCount=count,
                    resourceRaw=dict(_id=rid, _resourceType=kind, _resourceId=key, _resourceCount=count),
                    reward=dict(resourceType=kind, resourceId=key, count=count, image=str(sid),
                                kind='Degree' if kind == 17 else 'Item')))
        result = ranking_rewards(event, master)
        self.assertEqual((result.songs, result.stickers, result.cutoff), (2, 7, 40))
        self.assertEqual(result.ranks, {(0, 40): '1', (21, 40): '2', (78, 40): '3'})
        self.assertEqual(result.prisms, ((1, 40, 7, 80),))
        for band in (True, None, 3):
            other = deepcopy(master)
            other['songs']['21']['bandId'] = band
            self.assertEqual(ranking_rewards(event, other).prisms, ())
        self.assertIsNone(ranking_rewards(dict(event, totalMusicRankingDisabled=True), master))
        self.assertIsNone(ranking_rewards(dict(event, rankingDisabled=True), master))
        self.assertEqual(event_special_rewards(dict(event, rankingDisabled=True))[1], ())
        for change in ('group', 'song', 'duplicate', 'missing', 'count', 'wrong total'):
            bad = deepcopy(event)
            row = bad['rewards'][-1]
            if change == 'group':
                row['raw']['_group'] = 9
            elif change == 'song':
                row['musicId'] = 21
            elif change == 'missing':
                bad['rewards'].pop()
            elif change == 'count':
                row['reward']['count'] = 1
            elif change == 'wrong total':
                bad['rewards'][12]['raw']['_eventId'] = 11
            else:
                bad['rewards'].append(row)
            with self.subTest(change=change), self.assertRaises((ValueError, KeyError)):
                ranking_rewards(bad, master)

    def test_challenge_basic_yields_match_independent_groups_without_scaling(self):
        from ournotes_bot.domain.activity_guide import challenge_base_rewards
        from ournotes_bot.rendering.guide_rewards import _global_target
        self.assertEqual([_global_target(n) for n in (0, 1250000000, 40000000000)], ['0', '12.5 亿', '400 亿'])
        event = dict(eventItem=dict(resourceType=1, resourceId=71), rankings=[],
                     boosts=dict(challenge=[dict(consumed=200, pointRate=1, rewardRate=1)]),
                     rewardGroups=dict(challengeLiveEventPoint=4, challengeLiveEventReward=7))
        for grade in range(7, 1, -1):
            raw = dict(_id=grade, _group=4, _scoreRank=grade, _value=grade*100)
            badge = dict(_id=grade, _eventGroup=7, _scoreRank=grade, _resourceType=1, _resourceId=71,
                         _probability=10000, _resourceCount=grade*200)
            event['rankings'].append(dict(kind='challenge', raw=raw, group=4, scoreRank=grade, pointSourceId=grade,
                                          pointValue=grade*100, rewards=[dict(
                                              sourceTable='MasterChallengeLiveEventReward', sourceId=grade,
                                              resourceId=71, resourceType=1, raw=badge, resourceCount=grade*200)]))
        cost, values = challenge_base_rewards(event)
        self.assertEqual((cost, values[0], values[-1]), (200, (200, 400), (700, 1400)))
        event['rankings'][0]['rewards'][0]['raw']['_eventGroup'] = 4
        with self.assertRaises(ValueError):
            challenge_base_rewards(event)

    def test_complete_axes_in_each_card_role(self):
        rows = effect_set()
        self.assertEqual(len(bonus_levels(rows)), 20)
        self.assertEqual(set(full_bonus_targets(rows, range(1, 6), 10)),
                         {(2, 'band'), (2, 'attribute'), (3, 'band'), (3, 'attribute')})

    def test_catalog_unknown_or_incomplete_never_all(self):
        rows = effect_set()
        self.assertNotIn((2, 'band'), full_bonus_targets(rows, (), 10))
        self.assertNotIn((2, 'band'), full_bonus_targets(rows, range(1, 7), 10))
        partial = [r for r in rows if not (
            r['resourceTypeConstraint'] == 2 and r['raw']['_bandId'] == 5)]
        result = full_bonus_targets(partial, range(1, 6), 10)
        self.assertNotIn((2, 'band'), result)
        self.assertIn((3, 'band'), result)

    def test_middle_rank_changes_and_foreign_conditions_are_not_all(self):
        rows = effect_set()
        changed = deepcopy(rows)
        changed[0]['perRank'][2]['value'] += 1
        changed[0]['raw']['_rank3EffectValue'] += 1
        self.assertNotIn((2, 'band'), full_bonus_targets(changed, range(1, 6), 10))
        changed = deepcopy(rows)
        changed[0]['raw']['_tagId'] = 3
        self.assertNotIn((2, 'band'), full_bonus_targets(changed, range(1, 6), 10))
        changed = rows+[deepcopy(rows[0])]
        self.assertNotIn((2, 'band'), full_bonus_targets(changed, range(1, 6), 10))

    def test_campaign_dates_and_starter_goals_are_separate_from_event_missions(self):
        from ournotes_bot.domain.guide_missions import new_year_campaign, starter_missions
        event = dict(startAt=[1000], endAt=[500000000])
        master = dict(bands={str(n): dict(bandId=n, bandName=[f'Band{n}']) for n in range(1, 6)},
                      members={'11': dict(id=11, characterId=8, rarity=3)},
                      characters={'8': dict(characterId=8, characterName=['fixture'])})
        entries = {}
        for i in (3, 1, 2):
            key = f'start-{i}'
            entries[key] = dict(kind='limited-mission', id=key, groupId=3, groupCategory=17, category=17,
                                missionType=167, startAt=[500], endAt=[0], goal=i, priority=len(entries),
                                rewards=[dict(resourceType=1, resourceId=2000005 if i == 3 else 2000002,
                                              count=1 if i == 3 else 5)])
        for day in range(5, 0, -1):
            band = 6-day
            steps = [(2, 8*day), (1, day), (125, 1)] + [(79, n) for n in range(1, 7)]
            for i, (kind, goal) in enumerate(steps):
                key = f'day-{day}-{i}'
                entries[key] = dict(event, kind='limited-mission', id=key, groupId=4, groupCategory=2,
                                    releaseDay=day, staggered=True, missionType=kind, goal=goal,
                                    title=[f'「Band{band}」のメンバーのみでスコアランクD以上'],
                                    rewards=[dict(resourceType=2, resourceId=11, rarity=3, count=1)] if i == 0 else [])
        entries['other'] = dict(kind='event-mission', groupId=4)
        tasks = new_year_campaign(entries, event, master)
        self.assertEqual([r.band for r in tasks.days], [5, 4, 3, 2, 1])
        self.assertEqual([r.completed for r in tasks.days], [8, 16, 24, 32, 40])
        self.assertEqual(tasks.days[-1].unlock, 1000+4*86400000)
        self.assertEqual(tasks.closes, event['endAt'][0])
        self.assertEqual([r[0] for r in starter_missions(entries, event)], [1, 2, 3])
        mixed = {k: dict(v, startAt=[100000000]) for k, v in entries.items()}
        mixed['start-1']['startAt'] = [500]
        with self.assertRaises(ValueError):
            starter_missions(mixed, dict(startAt=[100000000]))
        for field in (dict(releaseDay=5), dict(goal=9), dict(staggered=False), dict(endAt=[0])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                new_year_campaign({**entries, 'day-1-0': dict(entries['day-1-0'], **field)}, event, master)
        master['members']['11']['__contentPreview'] = True
        with self.assertRaises(ValueError):
            new_year_campaign(entries, event, master)

    def test_event_ticket_counts_require_confirmed_item_pool_and_complete_goals(self):
        from ournotes_bot.domain.guide_missions import event_tickets
        event = dict(id='10', startAt=[1000], endAt=[9000], missions=[])
        pool = dict(id='49', startAt=[1000], endAt=[10000], category='ticket', ticketItem=dict(id=2000025))
        for kind, place, count in ((1, 0, 1), (76, 0, 45), (137, 0, 30), (139, 3, 20), (139, 2, 10), (139, 1, 5)):
            for goal in range(1, count+1):
                key = len(event['missions'])+1
                raw = dict(_id=key, _eventId=10, _missionType=kind, _value=place,
                           _achievementCount=goal, _missionRewardIds=[15])
                prize = dict(sourceId=key, sourceTable='MasterEventMission', resourceType=1,
                             resourceCount=1, resourceId=2000025, rewardId=15,
                             resourceRaw=dict(_id=15, _resourceId=2000025, _resourceType=1, _resourceCount=1),
                             reward=dict(resourceId=2000025, resourceType=1, count=1))
                event['missions'].append(dict(sourceId=key, sourceTable='MasterEventMission', raw=raw, rewards=[prize]))
        self.assertEqual(sum(n for _, n in event_tickets(event, pool).goals), 111)
        for bad in (dict(pool, ticketItem=dict(id=1)), dict(pool, endAt=[1001]), dict(pool, startAt=[999])):
            with self.assertRaises(ValueError):
                event_tickets(event, bad)
        with self.assertRaises(ValueError):
            event_tickets(dict(event, missions=event['missions'][:-1]), pool)
        event['missions'][0]['rewards'][0]['reward']['resourceId'] = 91
        with self.assertRaises(ValueError):
            event_tickets(event, pool)

    def test_future_item_pool_is_matched_by_ticket_and_prizes_are_not_numbered_by_event(self):
        from ournotes_bot.sources.haneoka.activity_infographic import InfographicData
        from ournotes_bot.sources.haneoka.guide_extras import guide_extras
        from ournotes_bot.rendering.guide_rewards import _item_pool, missions

        root = '/assets/jp/Assets/AddressableResources/'
        image = root+'Item/common/item_icon_star.png'
        raw = dict(_id=5, _eventId=17, _missionType=76, _achievementCount=1, _missionRewardIds=[15])
        reward = dict(sourceId=5, sourceTable='MasterEventMission', resourceType=1, resourceCount=1,
                      resourceId=700, rewardId=15,
                      resourceRaw=dict(_id=15, _resourceId=700, _resourceType=1, _resourceCount=1),
                      reward=dict(resourceId=700, resourceType=1, count=1))
        event = dict(id='17', title=['fixture'], eventType=1, startAt=[1000], endAt=[9000], rewards=[],
                     missions=[dict(sourceId=5, sourceTable='MasterEventMission', raw=raw, rewards=[reward])])
        identity = {'server': 'jp', 'releaseId': 'r-'+'a'*20}
        source = dict(eventId=17, sourceId=5, missionType=76, achievementCount=1)
        master = {'events': {'17': {'tables': {'MasterEventMission': [source]}}}}
        data = InfographicData(event, None, (), master, identity, {})
        pools = {key: dict(id=key, startAt=[1000], endAt=[11000], category='ticket',
                           image=root+f'Gacha/Banner/gacha_banner_{key}.png') for key in ('61', '64')}
        prizes = [dict(resourceType=kind, resourceId=key, count=count, image=image, name=[title])
                  for kind, key, count, title in ((17, 7, 2, 'new(レア)'), (17, 9, 1, 'another'), (1, 7, 72, 'item'))]
        resources = {'gacha': dict(entries=pools), 'stickers': dict(entries={}), 'missions': dict(entries={}),
                     'gacha/61': dict(pools['61'], ticketItem={'id': 701}),
                     'gacha/64': dict(pools['64'], ticketItem={'id': 700, 'image': image}, rates=[dict(prizes=prizes)])}

        def capture():
            def resource(path, pinned, *args):
                self.assertEqual(pinned, identity)
                return resources[path]
            return guide_extras(data, resource, lambda: None)

        result = capture()
        self.assertFalse(result.pending)
        self.assertEqual(result.mission_tickets.pool_id, '64')
        self.assertEqual(result.mission_tickets.goals, (('通关演出', 1),))
        self.assertEqual(len(result.prizes), 3)
        self.assertTrue(next(r for r in result.prizes if r.kind == 17 and r.id == 7).rare)
        canvas = Mock(y=0, region=SimpleNamespace(code='jp'))
        canvas.stamp.return_value = '12/31 23:59'
        with patch('ournotes_bot.rendering.guide_rewards.fit') as fit:
            _item_pool(canvas, result)
        self.assertIn('每款 ×2', [a.args[2] for a in canvas.text.call_args_list])
        self.assertIn('×72', [a.args[3] for a in fit.call_args_list])
        with patch.dict(resources['gacha/64'], rates=[dict(prizes=[dict(resourceType=2)])]):
            card_pool = capture()
            self.assertFalse(card_pool.pending)
            self.assertIsNone(card_pool.mission_tickets)
        prizes.append(prizes[0])
        bad = capture()
        self.assertTrue(bad.pending)
        self.assertFalse(bad.prizes)
        self.assertEqual(bad.mission_tickets, result.mission_tickets)
        for extra in (result, bad):
            preview = Mock(y=0, region=canvas.region, data=SimpleNamespace(extras=extra))
            preview.stamp.return_value = '12/31 23:59'
            with patch('ournotes_bot.rendering.guide_rewards.fit'):
                missions(preview)
            preview.stamp.assert_called_once_with(11000)
            labels = [call.args[2] for call in preview.text.call_args_list]
            self.assertEqual(sum('12/31 23:59' in label for label in labels), 1)
            self.assertTrue(any('#64' in label for label in labels))
        prizes.pop()
        resources['gacha/61']['ticketItem']['id'] = 700
        ambiguous = capture()
        self.assertTrue(ambiguous.pending)
        self.assertIsNone(ambiguous.mission_tickets)
        resources['gacha/61']['ticketItem']['id'] = 701
        source['achievementCount'] = 2
        self.assertTrue(capture().pending)
        self.assertFalse(capture().prizes)

    def test_only_current_staggered_tasks_and_new_starter_groups_qualify(self):
        from ournotes_bot.domain.guide_missions import campaign_groups
        event = dict(startAt=[500000000], endAt=[900000000])
        rows = {'a': dict(event, kind='limited-mission', groupId=88, groupCategory=2, staggered=True, missionType=79),
                'b': dict(kind='limited-mission', groupId=89, groupCategory=17, missionType=167,
                          startAt=[499999999], endAt=[0])}
        self.assertEqual(campaign_groups(rows, event), (88, 89))
        with self.assertRaises(ValueError):
            campaign_groups(dict(rows, c=dict(rows['a'], groupId=90)), event)
        rows['a']['endAt'] = [900000001]
        rows['b']['startAt'] = [1]
        self.assertEqual(campaign_groups(rows, event), (None, None))

    def test_complete_base_is_added_once_and_partial_axes_keep_the_card_bonus(self):
        rows = effect_set()
        for kind in (0, 2):
            card = effect(2, 'band', 1, kind, (3000, 3500, 4000, 4500, 5000))
            card['raw'].update(_bandId=0, _memberCardId=93)
            card['targets'] = {'memberCard': dict(resourceId=93, resourceType=2, image='', name=['m'])}
            rows.append(card)
        for effects, percent in ((rows, '100%'), (rows[1:], '50%')):
            canvas = Mock(y=0)
            canvas.data.event = {'id': '10', 'effects': effects}
            canvas.data.master = {'bands': {str(i): {} for i in range(1, 6)}}
            with patch('ournotes_bot.rendering.activity_infographic.wash'), \
                 patch('ournotes_bot.rendering.activity_infographic.fit') as fit, \
                 patch('ournotes_bot.rendering.activity_infographic.band_mark'):
                _bonus_rows(canvas)
            self.assertEqual(next(c.args[3] for c in fit.call_args_list if c.args[1] == 967), percent)

    def test_universe_and_condition_guards(self):
        rows = effect_set()
        self.assertNotIn((2, 'band'), full_bonus_targets(
            [r for r in rows if r['raw']['_bandId'] != 5], range(1, 5), 10))
        for condition in ('_tagId', '_characterId'):
            changed = deepcopy(rows)
            for x in changed:
                if x['resourceTypeConstraint'] == 2 and 'band' in x['targets']:
                    x['raw'][condition] = 3
            self.assertNotIn((2, 'band'), full_bonus_targets(changed, range(1, 6), 10))
        changed = deepcopy(rows)
        for x in changed:
            if x['resourceTypeConstraint'] == 3 and 'band' in x['targets']:
                x['perRank'][2]['value'] += 1
                x['raw']['_rank3EffectValue'] += 1
        groups = full_bonus_targets(changed, range(1, 6), 10)
        self.assertNotEqual(groups[2, 'band'], groups[3, 'band'])

    def test_renderer_shows_each_band_and_verified_all_attribute_once(self):
        canvas = Mock(y=0)
        canvas.data.event = {'id': '10', 'effects': effect_set()}
        canvas.data.master = {'bands': {str(i): {} for i in range(1, 6)}}
        with patch('ournotes_bot.rendering.activity_infographic.wash'), \
             patch('ournotes_bot.rendering.activity_infographic.fit') as fit, \
             patch('ournotes_bot.rendering.activity_infographic.attribute') as attr, \
             patch('ournotes_bot.rendering.activity_infographic.band_mark') as band:
            _bonus_rows(canvas)
        self.assertFalse(any(str(call.args[3]).endswith('ALL') for call in fit.call_args_list))
        self.assertEqual(canvas.art.call_count, 5)
        canvas.data.attribute.assert_not_called()
        self.assertEqual([call.args[0] for call in canvas.attribute_mark.call_args_list], [99])
        attr.assert_not_called()
        band.assert_not_called()

    def test_renderer_retains_partial_attribute_groups(self):
        canvas = Mock(y=0)
        effects = [row for row in effect_set()
                   if row['raw']['_cardType'] != 5]
        canvas.data.event = {'id': '10', 'effects': effects}
        canvas.data.master = {'bands': {str(i): {} for i in range(1, 6)}}
        with patch('ournotes_bot.rendering.activity_infographic.wash'), \
             patch('ournotes_bot.rendering.activity_infographic.fit'), \
             patch('ournotes_bot.rendering.activity_infographic.attribute') as attr:
            _bonus_rows(canvas)
        self.assertEqual([call.args[1] for call in attr.call_args_list], [1, 2, 3, 4])
        canvas.attribute_mark.assert_not_called()

    def test_all_attribute_uses_pinned_live_mark_and_packaged_fallback(self):
        from ournotes_bot.sources.haneoka.activity_infographic import InfographicData
        from ournotes_bot.sources.haneoka.catalog_assets import attribute_url, live_attribute_url
        from ournotes_bot.rendering.guide_canvas import InfographicCanvas
        from ournotes_bot.domain.regions import REGIONS
        release = 'r-'+'1'*20
        path = ('runtime/unity/Assets/AddressableResources/UI/Atlas/FixUiSpriteAtlas.spriteatlasv2/'
                'sp_icon_live_music_type_99--Sprite--7014312281891175280.png')
        identity = {'server': 'jp', 'releaseId': release}
        marks = {'sp_icon_live_music_type_99.png': path}
        data = InfographicData({}, None, (), None, identity, marks)
        url = data.attribute(99)
        self.assertEqual(url, f'https://haneoka.org/runtime/jp/{path.removeprefix("runtime/")}?release={release}')
        self.assertEqual(attribute_url(marks, 99, release), '')
        self.assertEqual(live_attribute_url({'sp_icon_live_music_type_99.png': path.replace('_99--', '_1--')},
                                            99, release), '')
        self.assertEqual(live_attribute_url(marks, True, release), '')
        # Unavailable dynamic artwork reuses the same statically reviewed mark.
        load = Mock(return_value=None)
        canvas = InfographicCanvas(data, load, REGIONS['jp'])
        try:
            with patch('ournotes_bot.rendering.guide_canvas.attribute') as fallback:
                canvas.attribute_mark(99, 10, 50, 68)
                canvas.paint_artwork()
                load.assert_called_once_with(url, (68, 68))
                fallback.assert_called_once_with(canvas, 99, 10, 50, 68)
        finally:
            canvas.image.close()

    def test_home_spot_asset_is_release_pinned_and_narrow(self):
        from ournotes_bot.sources.haneoka.catalog_assets import asset_url
        prefix = '/assets/jp/Assets/AddressableResources/Image/Spot/'
        release = 'r-'+'1'*20
        actual = prefix+'home_001_fixture_alpha_01.png'
        self.assertEqual(asset_url(actual, release), 'https://haneoka.org'+actual+'?release='+release)
        for bad in (prefix+'../secret.png', prefix+'home_001/file.png', prefix+'not_home.png'):
            with self.assertRaises(ValueError):
                asset_url(bad, release)

    def test_immersive_home_and_missing_new_year_projection(self):
        from ournotes_bot.rendering.guide_rewards import rewards
        from ournotes_bot.sources.haneoka.guide_extras import guide_extras
        from ournotes_bot.domain.activity_guide import IMMERSIVE_HOME, reward
        event = {'id': '10', 'eventType': 1, 'title': ['test'], 'rewards': [
            {'sourceTable': 'MasterEventAchievementReward',
             'raw': {'_eventId': 10, '_eventPoint': 14000},
             'reward': {'resourceType': IMMERSIVE_HOME, 'resourceId': 12345, 'count': 1,
                        'name': ['test home'], 'image': 'home.png', 'kind': 'HomeSpot'}}]}
        self.assertEqual(reward(event['rewards'][0]['reward']).kind, 'HomeSpot')
        data = SimpleNamespace(event=event, master=None, identity={'server': 'jp'}, exchange=None,
                               extras=SimpleNamespace(ticket=None))
        canvas = Mock(y=0, data=data)
        with patch('ournotes_bot.rendering.guide_rewards.wash'), patch('ournotes_bot.rendering.guide_rewards.fit'):
            rewards(canvas)
        self.assertIn('home.png', [c.args[0] for c in canvas.art.call_args_list])
        source = Mock(return_value={'entries': {}})
        self.assertTrue(guide_extras(data, source, lambda: None).pending)
        event['id'] = '9'
        self.assertFalse(guide_extras(data, source, lambda: None).pending)

    def test_future_public_preview_cannot_break_an_earlier_event_or_become_a_scoring_card(self):
        from ournotes_bot.sources.errors import ChartDataError
        from ournotes_bot.sources.haneoka.activity_infographic import _scoring_cards
        for prefix in ('m', 's'):
            rows = {'1': {'id': 1, 'catalogMetadata': {'releasedAt': [1000]}},
                    '2': {'id': 2, '__contentPreview': True, 'releasedAt': [2000]}}
            self.assertEqual(_scoring_cards(rows, prefix, 1000), [{'key': prefix+'1', 'cardId': 1}])
            with self.assertRaises(ChartDataError):
                _scoring_cards(rows, prefix, 2000)
            for stamp in (None, [], [True], ['2000'], [0], [-1]):
                with self.assertRaises(ChartDataError):
                    _scoring_cards({'2': dict(rows['2'], releasedAt=stamp)}, prefix, 1000)
            with self.assertRaises(ChartDataError):
                _scoring_cards({'2': dict(rows['2'], __contentPreview=False)}, prefix, 1000)
            rows['2'] = {'id': 2, 'catalogMetadata': {'releasedAt': [2000]}}
            self.assertEqual(len(_scoring_cards(rows, prefix, 2000)), 2)

    def test_old_pinned_engine_never_ignores_selected_context(self):
        from ournotes_bot.sources.haneoka.activity_infographic import _check_pinned_engine_conditions
        from ournotes_bot.sources.errors import ChartDataError
        master = {'skillReference': {
            'conditions': [{'id': 324, 'conditionType': 4013, 'isPositive': True},
                           {'id': 31, 'conditionType': 3000, 'isPositive': True},
                           {'id': 35, 'conditionType': 3001, 'isPositive': True}],
            'conditionSets': [{'group': 428, 'conditionIds': [324]},
                              {'group': 428, 'conditionIds': [31]},
                              {'group': 36, 'conditionIds': [31]},
                              {'group': 175, 'conditionIds': [35]}]},
            'skills': {
                'leader': {'701': {'effects': [{'conditionGroup': 36}]}},
                'live': {'702': {'effects': [{'conditionGroup': 0}]}},
                'support': {'703': {'effects': [{'skillTriggerConditionGroup': 428}]}}},
            'members': {'9001': {'leaderSkillId': 701, 'liveSkillId': 702}},
            'snapshots': {'9002': {'supportSkillIds': [703, 0]}}}
        payload = {'master': master, 'members': [{'cardId': 9001}], 'snaps': []}
        _check_pinned_engine_conditions(payload)
        with self.assertRaises(ChartDataError):
            _check_pinned_engine_conditions({'master': {}, 'members': [{'cardId': 9001}]})
        payload['snaps'] = [{'cardId': 9002}]
        with self.assertRaises(ChartDataError):
            _check_pinned_engine_conditions(payload)
        payload['snaps'] = []
        for group in (36, 175):
            with self.subTest(family='live', group=group):
                master['skills']['live']['702']['effects'][0]['conditionGroup'] = group
                with self.assertRaises(ChartDataError):
                    _check_pinned_engine_conditions(payload)
        master['skills']['live']['702']['effects'][0]['conditionGroup'] = 0
        master['skillReference']['conditions'][1]['isPositive'] = False
        with self.assertRaises(ChartDataError):
            _check_pinned_engine_conditions(payload)

    def test_regional_global_thresholds_never_fall_back_to_tw(self):
        event = regional_reward_event()
        for region, step in (('tw', 30), ('en', 20), ('kr', 10)):
            with self.subTest(region=region):
                values, ranking = event_special_rewards(event, region=region)
                self.assertEqual([points for points, _ in values], [i*step for i in range(1, 9)])
                self.assertEqual(len(ranking), 4)
                self.assertFalse(event_special_rewards_pending(event, region=region))
                missing = deepcopy(event)
                missing['rewards'].pop(0)
                self.assertTrue(event_special_rewards_pending(missing, region=region))
                missing = deepcopy(event)
                missing['rewards'].pop()
                self.assertTrue(event_special_rewards_pending(missing, region=region))
        missing = deepcopy(event)
        del missing['rewards'][0]['regionalEventPoints']['en']
        self.assertEqual(event_special_rewards(missing, region='en')[0], ())
        self.assertTrue(event_special_rewards_pending(missing, region='en'))
        self.assertFalse(event_special_rewards_pending(missing, region='tw'))
        self.assertFalse(event_special_rewards_pending(missing, region='kr'))
        wrong_anchor = deepcopy(event)
        wrong_anchor['rewards'][0]['regionalEventPoints']['tw'] += 1
        for region in ('tw','en','kr'):
            self.assertTrue(event_special_rewards_pending(wrong_anchor, region=region))
            self.assertEqual(event_special_rewards(wrong_anchor, region=region)[0], ())
        old_projection = deepcopy(event)
        for reward in old_projection['rewards']:
            reward.pop('regionalEventPoints', None)
        self.assertFalse(event_special_rewards_pending(old_projection, region='tw'))
        for region in ('en','kr'):
            self.assertTrue(event_special_rewards_pending(old_projection, region=region))
            self.assertEqual(event_special_rewards(old_projection, region=region)[0], ())
        self.assertFalse(event_special_rewards_pending({'id':'9','eventType':1,'rewards':[]}, region='en'))
        # Real authored zero is not absent. A future event containing
        # explicit global rows must not silently become ready on a missing mapping.
        zero = deepcopy(event)
        zero['rewards'][0]['raw']['_eventPoint'] = 0
        zero['rewards'][0]['regionalEventPoints'] = {'tw': 0, 'en': 0, 'kr': 0}
        for region in ('tw','en','kr'):
            self.assertEqual(event_special_rewards(zero, region=region)[0][0][0], 0)
            self.assertFalse(event_special_rewards_pending(zero, region=region))
        future = deepcopy(missing)
        future['id'] = '9'
        for row in future['rewards']:
            row['raw']['_eventId'] = 9
        self.assertTrue(event_special_rewards_pending(future, region='en'))
        self.assertFalse(event_special_rewards_pending(future, region='tw'))


    def test_shared_intl_capture_has_independent_region_readiness(self):
        from ournotes_bot.application.activity_infographic import ActivityInfographic
        from ournotes_bot.sources.haneoka.activity_infographic import InfographicData
        event = regional_reward_event()
        del event['rewards'][0]['regionalEventPoints']['en']
        identity = {'server':'intl','releaseId':'r-'+'1'*20}
        start, end = 1_798_000_000_000, 1_799_000_000_000
        source = Mock()
        source.capture.return_value = InfographicData(event, None, (), None, identity, {})
        live = Mock(foreground_active=False)
        live.event.side_effect = lambda region, _deadline: SimpleNamespace(
            event_id='10', title='fixture', server=region, start_ms=start, end_ms=end,
            songs=(), metadata_version=identity['releaseId'])
        render = Mock(return_value=b'\xff\xd8test\xff\xd9')
        with tempfile.TemporaryDirectory() as directory:
            worker = ActivityInfographic(SimpleNamespace(event_cutoffs=live), directory=directory,
                source=source, render=render, clock=lambda:start/1000+90)
            captures = {}
            with patch('ournotes_bot.application.activity_infographic.event_opening_unconfirmed', return_value=False), \
                 patch('ournotes_bot.application.activity_infographic.event_display_period',
                       side_effect=lambda raw, *_args: raw):
                result = {region: worker.refresh(server=region, captures=captures)['code']
                          for region in ('tw','en','kr')}
        self.assertEqual(result, {'tw':'ready', 'en':'preview', 'kr':'ready'})
        source.capture.assert_called_once()

    def test_only_repeat_background_preview_waits_for_memory(self):
        from ournotes_bot.application.activity_infographic import ActivityInfographic
        from ournotes_bot.sources.haneoka.activity_infographic import InfographicData
        start = 1_798_000_000_000
        event = SimpleNamespace(event_id='10', title='title', server='en', start_ms=start,
                                end_ms=start+10000000, songs=(), metadata_version='v1')
        live = Mock(foreground_active=False)
        live.event.return_value = event
        source = Mock()
        raw = regional_reward_event()
        del raw['rewards'][0]['regionalEventPoints']['en']
        source.capture.return_value = InfographicData(raw, None, (), None, {'releaseId':'v1'}, {})
        clock = Mock(return_value=start/1000+90)
        render = Mock(return_value=b'\xff\xd8preview\xff\xd9')
        with tempfile.TemporaryDirectory() as directory, \
             patch('ournotes_bot.application.activity_infographic.event_opening_unconfirmed', return_value=False), \
             patch('ournotes_bot.application.activity_infographic.event_display_period', side_effect=lambda raw, *_: raw), \
             patch('ournotes_bot.application.activity_infographic.low_sheet_headroom', return_value=True) as low:
            worker = ActivityInfographic(SimpleNamespace(event_cutoffs=live), directory=directory,
                                         source=source, render=render, clock=clock)
            self.assertEqual(worker.refresh(server='en')['code'], 'preview')
            clock.return_value += 901
            self.assertEqual(worker.refresh(server='en')['code'], 'preview')
            self.assertEqual(source.capture.call_count, 1)
            self.assertEqual(render.call_count, 1)
            low.return_value = False
            worker.refresh(server='en')
            self.assertEqual(render.call_count, 2)
            low.return_value = True
            worker.refresh(server='en', rebuild=True)
            event.metadata_version = 'v2'
            worker.refresh(server='en')
            self.assertEqual(render.call_count, 4)
            store = worker.stores['en']
            (store.directory / store.period().filename(preview=True)).unlink()
            worker.refresh(server='en')
            self.assertEqual(render.call_count, 5)

    def test_cgroup_sheet_budget(self):
        from ournotes_bot.application import heap_maintenance as heap
        mib = 1024 * 1024
        files = {'cgroup': '0::/system.slice/test.service', 'memory.high': str(1600*mib),
                 'memory.max': 'max', 'memory.stat': f'anon {1216*mib}\nfile {512*mib}\nshmem 0\nkernel 0'}
        def read_file(p):
            if p.name not in files:
                raise FileNotFoundError(p.name)
            return files[p.name]
        with patch.object(heap.sys, 'platform', 'linux'), \
             patch.object(heap.Path, 'read_text', read_file):
            files['memory.swap.current'] = '0'
            self.assertFalse(heap.low_sheet_headroom())
            files['memory.swap.current'] = str(128*mib)
            self.assertTrue(heap.low_sheet_headroom())
            del files['memory.swap.current']
            self.assertFalse(heap.low_sheet_headroom())
            files['memory.stat'] += '\nkernel 4096'
            self.assertTrue(heap.low_sheet_headroom())
            files['memory.high'] = 'max'
            self.assertFalse(heap.low_sheet_headroom())
            files.clear()
            self.assertFalse(heap.low_sheet_headroom())

    def test_score_retry_stores_only_complete_validated_proofs(self):
        from ournotes_bot.sources.haneoka import activity_infographic as scoring

        identity = {'server': 'jp'}
        cards = {str(i): {'id': i, 'catalogMetadata': {'releasedAt': [1000]}} for i in range(1, 6)}
        master = dict(identity=identity, members=cards, snapshots=cards,
                      masterCharacterRoster=dict(identity=identity, rows=[
                          dict(id=i, isNonPlayable=False) for i in range(1, 26)]),
                      progression={'characterRanks': [{'rank': 1}]},
                      runtimeRules={'tables': {'vipRankBonuses': {'rows': [{'vipBonusType': 7, 'vipRank': 1}]}}},
                      bandItems={'1': {'bandItemId': 1, 'levels': [{'level': 1}]}})
        cache = {}
        source = scoring.InfographicSource('.', judged_times=Mock(), score_cache=cache)
        source._chart = source._resource = Mock(return_value={})
        team = ['m'+key for key in cards]
        rows = [dict(songId=i, members=team, snaps=['s'+key for key in cards],
                     order=team, proven=i == 1, score=100) for i in (1, 2)]
        args = (SimpleNamespace(event_id='10', start=1000), {}, None, identity, ('1', '2'), master)
        with patch.object(scoring, '_engine_result', return_value=(rows, 'candidate')):
            source._score(*args)
            self.assertEqual(cache, {})
            rows[1].update(proven=True, score=0)
            with self.assertRaises(scoring.ChartDataError):
                source._score(*args)
            self.assertEqual(cache, {})
            rows[1].update(score=100)
            source._score(*args)
            self.assertEqual(cache, {'jp': 'candidate'})

    def test_preview_rechecks_pixels_and_saved_bytes_and_promotes_fresh_data(self):
        from ournotes_bot.application import activity_infographic as app

        live = Mock(foreground_active=False)
        live.event.return_value = SimpleNamespace(server='tw', event_id='10', title='fixture',
            start_ms=1000, end_ms=99_000_000, metadata_version='v1', songs=())
        source = Mock()
        data = source.capture.return_value
        data.event = {'eventType': 1}
        data.extras.pending = True
        clock = Mock(return_value=100)
        pixels = b'first'
        encoded = []

        def render(period, data, *, load, reuse):
            previous = reuse(pixels)
            if previous:
                return previous
            encoded.append(pixels)
            return b'\xff\xd8' + pixels + b'\xff\xd9'

        with tempfile.TemporaryDirectory() as directory, \
             patch.object(app, 'event_opening_unconfirmed', return_value=False), \
             patch.object(app, 'event_display_period', side_effect=lambda raw, *_: raw), \
             patch.object(app, 'low_sheet_headroom', return_value=False), \
             patch.object(app, 'render_infographic', render):
            worker = app.ActivityInfographic(SimpleNamespace(event_cutoffs=live), directory=directory,
                                             source=source, render=render, clock=clock)
            store = worker.stores['tw']
            def refresh(**kwargs):
                clock.return_value += 901
                return worker.refresh(server='tw', **kwargs)['code']

            self.assertEqual(refresh(), 'preview')
            self.assertEqual(refresh(), 'preview')
            self.assertEqual(encoded, [b'first'])
            pixels = b'new'
            self.assertEqual(refresh(), 'preview')
            store.publish(store.period(), b'\xff\xd8modified\xff\xd9', preview=True)
            self.assertEqual(refresh(), 'preview')
            self.assertEqual(store.image(store.period()), b'\xff\xd8new\xff\xd9')
            self.assertEqual(refresh(rebuild=True), 'preview')
            data.extras.pending = False
            data.identity = {'server': 'intl', 'releaseId': 'v1', 'sourceId': 'm1'}
            self.assertEqual(refresh(), 'ready')
            self.assertTrue(store.ready(store.period()))
            self.assertEqual(source.capture.call_count, 6)
            self.assertEqual(encoded, [b'first', b'new', b'new', b'new'])

    def test_ready_image_revision_rebuild_and_curated_png(self):
        import json
        from ournotes_bot.application.activity_infographic import ActivityInfographic
        from ournotes_bot.sources.haneoka import activity_infographic as source_module
        from ournotes_bot.sources.haneoka.activity_infographic import InfographicData, ScoreUnavailable
        from ournotes_bot.sources.activity_infographic_store import ActivityPeriod
        start, end = 1_798_000_000_000, 1_799_000_000_000
        live = Mock(foreground_active=False)
        event = SimpleNamespace(event_id='5', title='fixture', server='tw', start_ms=start,
                                end_ms=end, songs=(), metadata_version='tracker-old')
        live.event.return_value = event
        data = InfographicData({'id': '5', 'eventType': 1, 'rewards': []}, None, (), None,
                               {'server':'intl','releaseId':'r-'+'1'*20,'sourceId':'master-v1'}, {})
        source = Mock()
        source.capture.return_value = data
        old, new = b'\xff\xd8old\xff\xd9', b'\xff\xd8new\xff\xd9'
        render = Mock(return_value=old)
        clock = Mock(return_value=start/1000+90)
        period = ActivityPeriod('5','fixture',start,end,'tw')
        with tempfile.TemporaryDirectory() as directory, \
             patch('ournotes_bot.application.activity_infographic.event_opening_unconfirmed', return_value=False), \
             patch('ournotes_bot.application.activity_infographic.event_display_period', side_effect=lambda raw, *_: raw):
            worker = ActivityInfographic(SimpleNamespace(event_cutoffs=live), directory=directory,
                source=source, render=render, clock=clock)
            store = worker.stores['tw']
            # A previous generated layout migrates once; curated PNGs stay authoritative.
            store.observe(period)
            store.publish(period, old, revision=['tracker-old', source_module.scoring_pin_revision(),
                          'challenge-rewards-3'], capture_identity=data.identity)
            self.assertEqual(worker.refresh(server='tw')['code'], 'ready')
            record = json.loads(store.generated_revision.read_text())
            self.assertEqual(record['capture'], data.identity)
            self.assertEqual(record['revision'][0], 'tracker-old')
            self.assertEqual(record['revision'][2], 'challenge-rewards-4')
            self.assertEqual(worker.refresh(server='tw')['code'], 'cached')
            self.assertEqual(source.capture.call_count, 1)
            # Tracker and captured releases can differ. This must not itself trigger a retry.
            restarted = ActivityInfographic(SimpleNamespace(event_cutoffs=live), directory=directory,
                source=source, render=render, clock=clock)
            self.assertEqual(restarted.refresh(server='tw')['code'], 'cached')
            # A changed metadata version retries, retaining the complete JPEG on failure.
            event.metadata_version = 'tracker-new'
            source.capture.side_effect = ScoreUnavailable(data)
            self.assertEqual(worker.refresh(server='tw')['code'], 'incomplete')
            self.assertEqual(store.image(period), old)
            self.assertEqual(worker.refresh(server='tw')['code'], 'incomplete')
            self.assertEqual(source.capture.call_count, 2)
            # A different exact engine pin/config bypasses the prior revision's throttle.
            source.capture.side_effect = None
            render.return_value = new
            with patch.object(source_module, 'ENGINE_SHA256', 'f'*64):
                self.assertEqual(worker.refresh(server='tw')['code'], 'ready')
                self.assertEqual(store.image(period), new)
                self.assertEqual(worker.refresh(server='tw')['code'], 'cached')
                self.assertEqual(source.capture.call_count, 3)
            # A new tracker version alone also refreshes successful revisions.
            event.metadata_version = 'tracker-next'
            self.assertEqual(worker.refresh(server='tw')['code'], 'ready')
            self.assertEqual(worker.refresh(server='tw')['code'], 'cached')
            self.assertEqual(source.capture.call_count, 4)
            # Missing tracker revision is not proof of stability: permit the
            # release-pinned result, then retain it under bounded retry.
            event.metadata_version = ''
            self.assertEqual(worker.refresh(server='tw')['code'], 'ready')
            self.assertEqual(worker.refresh(server='tw')['code'], 'incomplete')
            self.assertEqual(store.image(period), new)
            self.assertEqual(source.capture.call_count, 5)
            event.metadata_version = 'unknown'
            self.assertEqual(worker.refresh(server='tw')['code'], 'incomplete')
            self.assertEqual(source.capture.call_count, 5)
            clock.return_value += 901
            self.assertEqual(worker.refresh(server='tw')['code'], 'ready')
            self.assertEqual(source.capture.call_count, 6)
            event.metadata_version = 'tracker-recovered'
            self.assertEqual(worker.refresh(server='tw')['code'], 'ready')
            self.assertEqual(worker.refresh(server='tw')['code'], 'cached')
            self.assertEqual(source.capture.call_count, 7)
            png = b'\x89PNG\r\n\x1a\nimageIEND\xaeB\x60\x82'
            store.publish(period, png)
            event.metadata_version = 'tracker-curated'
            with patch.object(source_module,'ENGINE_SHA256','e'*64):
                self.assertEqual(worker.refresh(server='tw')['code'], 'cached')
            self.assertEqual(store.image(period), png)
            self.assertEqual(source.capture.call_count, 7)

    def test_generated_revision_must_match_capture_catalog_and_provenance(self):
        import json
        from ournotes_bot.sources.activity_infographic_store import ActivityInfographicStore, ActivityPeriod
        period = ActivityPeriod('5','fixture',100_000,200_000,'tw')
        revision = ['tracker', ['pin']]
        image = b'\xff\xd8fixture\xff\xd9'
        with tempfile.TemporaryDirectory() as directory:
            store = ActivityInfographicStore(directory, 'tw')
            valid = {'server':'intl','releaseId':'r-'+'1'*20,'sourceId':'master'}
            store.publish(period, image, revision=revision, capture_identity=valid)
            self.assertTrue(store.current_layout(period, revision=revision))
            original = json.loads(store.generated_revision.read_text())
            for capture in ({}, dict(valid, server='jp'), dict(valid, releaseId=''), dict(valid, sourceId='')):
                self.assertFalse(store.current_layout(period, revision=['unknown', ['pin']]))
                store.generated_revision.write_text(json.dumps(dict(original, capture=capture)))
                self.assertFalse(store.current_layout(period, revision=revision))
                self.assertEqual(store.image(period), image)

    def test_account_caps_follow_the_release_and_each_instrument(self):
        from ournotes_bot.sources.haneoka.activity_infographic import _max_account
        from ournotes_bot.sources.errors import ChartDataError
        master = {
            'progression': {'characterRanks': [{'rank': 42}, {'rank': 1}]},
            'runtimeRules': {'tables': {'vipRankBonuses': {'rows': [
                {'vipBonusType': 7, 'vipRank': 18}, {'vipBonusType': 1, 'vipRank': 25}]}}},
            'bandItems': {'1': {'bandItemId': 1, 'levels': [{'level': 16}, {'level': 2}]},
                          '3': {'bandItemId': 3, 'levels': [{'level': 24}]}},
        }
        roster = [{'id': 31}, {'id': 32}]
        self.assertEqual(_max_account(master, roster), {
            'characterRanks': {'31': 42, '32': 42}, 'characterTotalRank': 84,
            'bandItems': {'1': 16, '3': 24}, 'vipRank': 18,
            'musicMemory': {}, 'characterMemory': {}})
        master['bandItems']['3']['levels'] = []
        with self.assertRaises(ChartDataError):
            _max_account(master, roster)

    def test_multiple_pass_variants_keep_the_ranking_rail(self):
        from ournotes_bot.sources.haneoka.guide_extras import _stickers
        from ournotes_bot.domain.info_catalog import CHALLENGE_EVENT
        data = SimpleNamespace(identity={'server': 'jp', 'releaseId': 'r-'+'a'*20},
                               event={'id': '10', 'eventType': CHALLENGE_EVENT,
                                      'title': ['春'], 'startAt': [1700000000000]})
        prefix = '/assets/jp/Assets/AddressableResources/Image/Degree/Event/01_00010/degree_event_'
        entries = {str(n): {'degreeType': 4, 'stickerId': n, 'releasedAt': data.event['startAt'],
                            'image': prefix+str(n)+'.png', 'name': ['春/総合ランキング TOP10' if n == 1 else '春'],
                            'description': ['' if n == 1 else 'プレミアムミッションパス']}
                   for n in range(1, 5)}
        data.master = {'bands': {'3': {'bandId': 3, 'bandName': ['夢限大みゅーたいぷ']}}}
        entries['2']['name'] = ['[ステッカー]春 夢限大みゅーたいぷ ver.']
        entries['4']['name'] = ['[ステッカー]春 別のバンド ver.']
        passes = ((3, prefix+'2.png'), (None, prefix+'3.png'), (None, prefix+'4.png'))
        self.assertEqual(_stickers(dict(reversed(entries.items())), data, False),
                         (passes, {(0, 10): prefix+'1.png'}, ()))
        self.assertEqual(_stickers({'2': entries['2']}, data, False)[0], passes[:1])
        self.assertEqual(_stickers({'1': entries['1']}, data, False)[0], ())

    def test_campaign_member_and_task_counts_share_the_card_table(self):
        from ournotes_bot.rendering import guide_rewards as rewards
        days = [SimpleNamespace(completed=n) for n in (8, 16, 24, 32, 40)]
        campaign = SimpleNamespace(member=11, days=days)
        member = dict(id=11, rarity=3, image='member-11')
        data = SimpleNamespace(event={'id': '10'}, exchange=None, master={'members': {'11': member}},
                               extras=SimpleNamespace(ticket=None, campaign=campaign))
        canvas = Mock(data=data, y=0)
        with patch.object(rewards, 'guide_achievements', return_value=([], [])), \
                patch.object(rewards, 'wash'), patch.object(rewards, 'fit') as fit:
            rewards.rewards(canvas)
        canvas.section.assert_called_once_with('活动奖励')
        self.assertEqual(canvas.draw_card.call_args.args[0]['image'], 'member-11')
        self.assertEqual(canvas.draw_card.call_args.args[-1], '#11')
        self.assertIn('新年任务', [call.args[2] for call in canvas.text.call_args_list])
        self.assertEqual([call.args[3] for call in fit.call_args_list], ['8 项', '16 项', '24 项', '32 项', '40 项'])

    def test_pass_images_are_separate_from_ranks_and_single_pass_keeps_its_slot(self):
        from ournotes_bot.rendering.guide_rewards import stickers
        from ournotes_bot.sources.haneoka.guide_extras import GuideExtras
        passes = ((3, 'mew'), (4, 'millsage'), (5, 'dumb'))
        for count in (0, 1, 3):
            extra = GuideExtras(pass_stickers=passes[:count], ranks={(0, 1): 'first'})
            canvas = Mock(data=SimpleNamespace(extras=extra), y=0)
            with self.subTest(count=count), patch('ournotes_bot.rendering.guide_rewards.fit'):
                stickers(canvas, ())
                art = {call.args[0]: call.args[1:] for call in canvas.art.call_args_list}
                self.assertEqual(set(art), {'first'} | {path for _, path in passes[:count]})
                self.assertEqual(canvas.section.call_count, 2 if count == 3 else 1)
                if count == 1:
                    self.assertLess(art['mew'][1], art['first'][1])
                    self.assertEqual(art['mew'][2:], (86, 86))
                elif count == 3:
                    self.assertGreater(art['mew'][1], art['first'][1])
                    self.assertEqual([row.args[2] for row in canvas.text.call_args_list][-3:],
                                     ['梦限大MewType', 'millsage', '一家Dumb Rock!'])

    def test_event_header_prefers_original_and_skips_preview_cards(self):
        from ournotes_bot.rendering.guide_canvas import InfographicCanvas, _NEW_YEAR
        from ournotes_bot.domain.info_catalog import CHALLENGE_EVENT
        from PIL import Image

        card = {'image': '/SupportCard/99/snap_thumbnail.png'}
        data = SimpleNamespace(image=lambda path: path, master={'snapshots': {'99': card}})
        event = {'id': '10', 'title': [_NEW_YEAR], 'eventType': CHALLENGE_EVENT, 'image': 'banner'}
        load = Mock(return_value=None)
        canvas = InfographicCanvas(data, load, None)
        self.addCleanup(canvas.image.close)
        canvas._portrait(dict(event, backgroundImage='official'), 486)
        load.assert_called_once_with('official', (1440, 1080))
        load.reset_mock()
        card['__contentPreview'] = True
        canvas._portrait(event, 486)
        load.assert_not_called()
        self.assertEqual(canvas.artwork[-1][0], 'banner')
        card.pop('__contentPreview')
        canvas.artwork.clear()
        load.return_value = Image.new('RGB', (1920, 1080))
        canvas._portrait(event, 486)
        load.assert_called_once_with('/SupportCard/99/snap_full.png', (1920, 1080))
        self.assertFalse(canvas.artwork)

    def test_cover_version_wraps_as_a_unit(self):
        from ournotes_bot.rendering.activity_infographic import _song_lines
        for width, size in ((367, 36), (454, 34)):
            self.assertEqual(_song_lines('黒のバースデイ(MyGO!!!!! ver.)', width, size),
                             ('黒のバースデイ', '(MyGO!!!!! ver.)'))
            self.assertEqual(_song_lines('unravel', width, size), ('unravel',))

    def test_contextual_engine_capability_is_exact_selected_pin(self):
        from pathlib import Path
        from ournotes_bot.sources.haneoka import activity_infographic as source
        from ournotes_bot.sources.errors import ChartDataError
        future = 'a'*64
        legacy = '8b4e442f534b61f930f79c36ebf0b68ae03fedb71db9d332fb491f9cb03fba38'
        payload = {'master': {'skillReference': {
            'conditions': [{'id': 1, 'conditionType': 4013, 'isPositive': True}],
            'conditionSets': [{'group': 2, 'conditionIds': [1]}]},
            'skills': {'live': {'3': {'effects': [{'conditionGroup': 2}]}}},
            'members': {'4': {'liveSkillId': 3}}}, 'members': [{'cardId': 4}]}
        self.assertEqual(source.CONTEXTUAL_ORDINARY_ENGINE_SHA256,
                         {source.ENGINE_SHA256, source.PREVIOUS_ENGINE_SHA256})
        source._check_pinned_engine_conditions(payload, source.PREVIOUS_ENGINE_SHA256)
        source._check_pinned_engine_conditions(payload, source.ENGINE_SHA256)
        for unsupported in (legacy, future, None):
            with self.subTest(unsupported=unsupported), self.assertRaises(ChartDataError):
                source._check_pinned_engine_conditions(payload, unsupported)
        incomplete = deepcopy(payload)
        incomplete['master']['skillReference']['conditionSets'] = []
        with self.assertRaises(ChartDataError):
            source._check_pinned_engine_conditions(incomplete, source.ENGINE_SHA256)
        with patch.object(source, 'CONTEXTUAL_ORDINARY_ENGINE_SHA256', frozenset({future})):
            source._check_pinned_engine_conditions(payload, future)
            with self.assertRaises(ChartDataError):
                source._check_pinned_engine_conditions(payload, legacy)
            with patch.object(source, 'ENGINE_SHA256', future), \
                 patch.object(source, '_engine_file', return_value=Path(legacy+'.wasm')) as select, \
                 patch.object(source.shutil, 'which', return_value='node'), \
                 patch.object(source.subprocess, 'Popen') as process:
                with self.assertRaises(ChartDataError):
                    source.run_engine(payload, Path('.'))
                select.assert_called_once()
                process.assert_not_called()

    def test_rank_sticker_rail_compacts_only_when_art_missing(self):
        from PIL import Image
        from ournotes_bot.rendering.guide_rewards import special_rewards
        raw = {'_id': 1, '_eventId': 10, '_rankStart': 1, '_rankEnd': 100, '_rewardIds': [626]}
        reward_row = {'sourceTable': 'MasterEventRankingReward', 'sourceId': 1,
                      'rewardId': 626, 'resourceType': 17, 'resourceId': 9000001, 'resourceCount': 1,
                      'raw': raw, 'resourceRaw': {'_id': 626, '_resourceType': 17,
                              '_resourceId': 9000001, '_resourceCount': 1},
                      'reward': {'resourceType': 17, 'resourceId': 9000001, 'count': 1,
                                 'kind': 'Degree', 'name': ['test'], 'image': 'sticker.png'}}
        for available in (False, True):
            data = SimpleNamespace(event={'id': '10', 'rewards': [reward_row]}, image=lambda x: x)
            canvas = Mock(y=0, data=data, region=SimpleNamespace(code='jp'))
            canvas.load.return_value = Image.new('RGBA',(160,160),'white') if available else None
            with patch('ournotes_bot.rendering.guide_rewards.fit'):
                special_rewards(canvas)
            self.assertEqual(canvas.y, 220 if available else 90)
            if available:
                canvas.paste.assert_called_once()
            else:
                self.assertIn('暂无', [call.args[2] for call in canvas.text.call_args_list])

    def test_global_and_rank_reward_source_identity(self):
        def row(table, raw, resource_type, resource_id, count):
            reward_id = raw['_rewardIds'][0]
            return {'sourceTable': table, 'sourceId': raw['_id'], 'rewardId': reward_id,
                    'resourceType': resource_type, 'resourceId': resource_id, 'resourceCount': count,
                    'raw': raw,
                    'resourceRaw': {'_id': reward_id, '_resourceType': resource_type,
                                    '_resourceId': resource_id, '_resourceCount': count},
                    'reward': {'resourceType': resource_type, 'resourceId': resource_id,
                               'count': count, 'kind': 'Item' if resource_type == 1 else 'Sticker',
                               'name': ['test'], 'image': ''}}
        rows = [
            row('MasterEventGlobalAchievementReward',
                {'_id': 1, '_eventId': 10, '_eventPoint': 2_147_483_700, '_rewardIds': [7]}, 1, 1, 500),
            row('MasterEventRankingReward',
                {'_id': 2, '_eventId': 10, '_rankStart': 101, '_rankEnd': 1000, '_rewardIds': [627]},
                17, 9000002, 1)]
        global_rows, rank_rows = event_special_rewards({'id': '10', 'rewards': rows})
        self.assertEqual((global_rows[0][0], global_rows[0][1].count), (2_147_483_700, 500))
        self.assertEqual(rank_rows[0][:2], (101, 1000))
        self.assertEqual(event_special_rewards({'id': '9', 'rewards': []}), ((), ()))
        bad = deepcopy(rows)
        bad[0]['raw']['_eventId'] = 11
        with self.assertRaises(ValueError):
            event_special_rewards({'id': '10', 'rewards': bad})
        bad = deepcopy(rows)
        bad[1]['resourceRaw']['_resourceId'] = 1
        with self.assertRaises(ValueError):
            event_special_rewards({'id': '10', 'rewards': bad})

    def test_all_attribute_challenge_tracks(self):
        song = {'musicId': 100001, 'musicTitle': ['test'], 'jacketUrl': 'test',
                'difficulty': [{'difficulty': i, 'scoreId': 10000100+i, 'playLevel': 10+i}
                               for i in range(4)]}
        master = {'songs': {'100001': song},
                  'challengeMusicTable': {'rows': [
                      {'eventId': 10, 'liveMusicId': 100001, 'musicType': 99}]}}
        song['difficulty'][3]['displayLevel'] = 13.9
        track = guide_tracks(master, {'id': '10', 'eventType': 1})[0]
        self.assertEqual(track.attribute, 99)
        self.assertEqual(track.levels[3], 13)
        self.assertEqual(track.display_levels[3], 13.9)
        master['trialMusic'] = master['challengeMusicTable']['rows']
        with self.assertRaises(ValueError):
            guide_tracks(master, {'id': '10', 'eventType': 2})


if __name__ == '__main__':
    unittest.main()
