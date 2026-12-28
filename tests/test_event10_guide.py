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
            # Old generated JPEG and v2 marker migrate once; curated PNGs stay authoritative.
            store.observe(period)
            store.publish(period, old)
            self.assertEqual(worker.refresh(server='tw')['code'], 'ready')
            record = json.loads(store.generated_revision.read_text())
            self.assertEqual(record['capture'], data.identity)
            self.assertEqual(record['revision'][0], 'tracker-old')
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

    def test_contextual_engine_capability_is_exact_selected_pin(self):
        from pathlib import Path
        from ournotes_bot.sources.haneoka import activity_infographic as source
        from ournotes_bot.sources.errors import ChartDataError
        future = 'a'*64
        legacy = source.PREVIOUS_ENGINE_SHA256
        payload = {'master': {'skillReference': {
            'conditions': [{'id': 1, 'conditionType': 4013, 'isPositive': True}],
            'conditionSets': [{'group': 2, 'conditionIds': [1]}]},
            'skills': {'live': {'3': {'effects': [{'conditionGroup': 2}]}}},
            'members': {'4': {'liveSkillId': 3}}}, 'members': [{'cardId': 4}]}
        with self.assertRaises(ChartDataError):
            source._check_pinned_engine_conditions(payload, future)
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
