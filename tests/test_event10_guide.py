"""Event10 bonus completeness and all-attribute challenge regressions."""
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch
from types import SimpleNamespace

from ournotes_bot.domain.activity_guide import full_bonus_targets, bonus_levels, guide_tracks, event_special_rewards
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


class Event10BonusTests(unittest.TestCase):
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

    def test_renderer_uses_two_all_labels_not_twenty_marks(self):
        canvas = Mock(y=0)
        canvas.data.event = {'id': '10', 'effects': effect_set()}
        canvas.data.master = {'bands': {str(i): {} for i in range(1, 6)}}
        with patch('ournotes_bot.rendering.activity_infographic.wash'), \
             patch('ournotes_bot.rendering.activity_infographic.fit') as fit, \
             patch('ournotes_bot.rendering.activity_infographic.attribute') as attr, \
             patch('ournotes_bot.rendering.activity_infographic.band_mark') as band:
            _bonus_rows(canvas)
        self.assertEqual([call.args[3] for call in fit.call_args_list if str(call.args[3]).endswith('ALL')],
                         ['全部乐队 ALL', '全部属性 ALL'])
        attr.assert_not_called()
        band.assert_not_called()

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
            canvas = Mock(y=0, data=data)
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
