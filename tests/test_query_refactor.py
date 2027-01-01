"""Catalog metrics, song selection and Agent tool grounding on offline fixtures."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from ournotes_bot.data import Card, Chart, Song, SongRepository, SupportCard
from ournotes_bot.application.chat_tool_validation import CAPABILITIES, OutcomeCode, validate_arguments
from ournotes_bot.query.song_metrics import parse_meta_question, execute_meta


class QueryRefactorTests(unittest.TestCase):
    def test_song_selection_validated_arguments_and_independent_switches(self):
        from ournotes_bot.query.song_selection import parse_selection
        previous = parse_selection('五团 FC 诈称曲有哪些？')
        self.assertFalse(parse_selection('找五团实际难度高于标级的歌曲').fc_requested)
        self.assertEqual(parse_selection('日服最近的歌曲有哪些').goal, 'latest')
        for text in ('EX 24~29', 'EX 24～29级', 'EX 24-29', 'EX 24至29',
                     'EX 24到29', 'EX 24级以上且29级以下', 'EX 高于23且低于30'):
            with self.subTest(text=text):
                scope = parse_selection(text, previous)
                self.assertEqual((scope.goal, scope.difficulty, scope.low, scope.high),
                                 ('harder', 'EXPERT', 24, 29))
        changed = parse_selection('那换成韩服，缩小到25～27', scope)
        self.assertEqual((changed.region, changed.low, changed.high), ('kr', 25, 27))
        for text in ('EX 29~24', 'EX 24~41', 'EX 0~25', 'EX 24~26 27级', '日服韩服 EX 25级'):
            self.assertTrue(parse_selection(text, scope).issue, text)
        for text in ('不要 FC 诈称曲', 'GBP EX 24～29 诈称曲', '歌名《24-29》的 FC 诈称曲',
                     '五团12月23日最新歌曲', '五团 24～29 秒的歌曲有哪些', '我已经 FC 了 EX 25',
                     'EX 24～29 NPS最高的前10首', '按刚才的范围给我讲剧情', '推荐最新的纵连谱面',
                     '怎么练习短纵连和长纵连', '五团 BPM 24~29 诈称曲'):
            self.assertIsNone(parse_selection(text, scope), text)
        query = '给我推荐短纵连和长纵连练习曲'
        pending = parse_selection('国际服五团 FC 诈称曲有哪些？')
        clarified = parse_selection('EX 24~29 ' + query, pending)
        self.assertEqual((clarified.server, clarified.difficulty, clarified.low, clarified.high),
                         ('intl', 'EXPERT', 24, 29))
        limited = parse_selection('国际服五团 EX 24~29 每团3首 FC 诈称谱有哪些')
        for prefix, expected in (('', ('intl', 'EXPERT', 24, 29)), ('日服', ('jp', 'EXPERT', 24, 29)),
                                 ('HARD', ('intl', 'HARD', 24, 29)), ('日服 HARD 20~22', ('jp', 'HARD', 20, 22))):
            practice = parse_selection(prefix + query, limited)
            self.assertEqual((practice.server, practice.difficulty, practice.low, practice.high), expected)
            self.assertEqual(practice.band_ids, (1, 2, 3, 4, 5))
            self.assertFalse(practice.fc_requested)
            self.assertEqual(practice.limit, 0)
        self.assertFalse(parse_selection(query, limited, shared=True).difficulty)
        with patch.dict(os.environ, {'OURNOTES_SONG_PRACTICE': '0'}):
            self.assertIsNone(parse_selection(query))
            self.assertTrue(parse_selection('EX 24～29', scope))
        with patch.dict(os.environ, {'OURNOTES_SONG_SELECTION': '0'}):
            self.assertTrue(parse_selection(query))
            self.assertIsNone(parse_selection('EX 24～29', scope))

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        self.repo = SongRepository("https://bdon.yatta.moe", folder / "cache.json")
        self.repo.songs = [Song(
            id=100001, title="迷星叫", titles=("迷星叫",), band="MyGO!!!!!",
            composer="", lyricist="", arranger="", start_at="", jacket_url="",
            charts=(Chart("EXPERT", 25, 25.0, 768, ""),), localized={},
        )]
        self.repo.cards = [Card(
            id=1, asset_id=1, title="我们现在就在这里", character="高松灯", band="MyGO!!!!!",
            rarity=4, card_type=0, performance=0, technic=0, visual=0, start_at="",
            skill_name="", full_url="", thumbnail_url="", localized={},
        )]
        self.repo.support_cards = [SupportCard(
            id=1, title="并肩前行", character="高松灯", characters=("高松灯",),
            rarity=3, card_type=0, performance=0, technic=0, visual=0, start_at="",
            full_url="", thumbnail_url="", localized={},
        )]
        self.repo.metadata = {"cached_at": "refactor", "schema": 4}

    def test_model_must_preserve_page_and_rarity_from_question(self) -> None:
        capability = CAPABILITIES["support_card.search"]
        cases = (
            ("高松灯的支援卡有哪些 4星", None, 1, "rarity"),
            ("高松灯的支援卡有哪些 4星", 3, 1, "rarity"),
            ("高松灯的支援卡有哪些 页1", None, 3, "page"),
            ("高松灯的支援卡有哪些 页2", None, 1, "page"),
        )
        for question, rarity, page, field in cases:
            with self.subTest(question=question, rarity=rarity, page=page):
                args = {"query": "高松灯", "rarity": rarity, "page": page}
                validated = validate_arguments(args, capability, question, self.repo)
                self.assertIsNone(validated.spec)
                self.assertEqual(validated.code, OutcomeCode.INVALID_ARGUMENTS)
                self.assertEqual(validated.invalid_fields, (field,))

        for rarity, page in ((4, 1), (None, 3)):
            args = {"query": "高松灯", "rarity": rarity, "page": page}
            private = validate_arguments(args, capability, "高松灯的支援卡有哪些", self.repo)
            self.assertTrue(private.exploratory)
            self.assertEqual((private.spec.rarity, private.spec.page), (rarity, page))

        args = {"query": "高松灯", "rarity": 4, "page": 2}
        validated = validate_arguments(args, capability, "高松灯的支援卡有哪些 4星 页2", self.repo)
        self.assertEqual(validated.code, OutcomeCode.SUCCESS)
        self.assertEqual((validated.spec.rarity, validated.spec.page), (4, 2))

    def test_model_cannot_drop_skill_filter_from_empty_subject_query(self) -> None:
        question = "哪些成员卡的技能效果带有得分提升"
        args = {"query": "", "skill_query": "", "skill_kind": "", "rarity": None, "page": 1}
        checked = validate_arguments(args, CAPABILITIES["member_card.search"], question, self.repo)
        self.assertTrue(checked.exploratory)
        self.assertFalse(checked.spec.skill_query)

    def test_meta_rechecks_source_and_reports_outage(self):
        from ournotes_bot.domain.meta_query import MetaSource, MetaSnapshot, MetaSong, MetaError
        song = MetaSong('100080', 'fixture', (5,), '一家Dumb Rock!', '', 101.132, ((),)*4)
        snapshot = MetaSnapshot(MetaSource('intl', 'fixture-release', 'fixture-source', 1), (song,))
        spec = parse_meta_question('国际服家团最短的歌是哪首', self.repo)
        with patch.object(self.repo.song_metrics, 'current', return_value=snapshot) as source:
            for _ in range(2):
                self.assertEqual(execute_meta(spec, self.repo).rows[0].song.song_id, '100080')
            self.assertEqual(source.call_count, 2)
            source.assert_called_with('intl')
            source.side_effect = MetaError('source_unavailable', 'fixture outage')
            result = execute_meta(spec, self.repo)
            self.assertEqual(result.status, 'source_unavailable')
            self.assertFalse(result.rows)

    def test_meta_song_names_use_the_requested_public_snapshot(self):
        from ournotes_bot.domain.meta_query import MetaSource, MetaSnapshot, MetaSong
        from ournotes_bot.query.continuation import capture_context, execute_followup, parse_operation

        chart = (('level', 26), ('notes', 911), ('nps', 8), ('bpm_min', 120),
                 ('bpm_first', 120), ('bpm_max', 150))
        song = MetaSong('100019', 'シャルル', (1,), 'MyGO!!!!!', '', 101.132, ((), (), (), chart))
        songs = (song, replace(song, song_id='100105', title='ホワイトノイズ'),
                 replace(song, song_id='100091', title='春日影', band='CRYCHIC'),
                 replace(song, song_id='100007', title='春日影 (MyGO!!!!! ver.)'),
                 replace(song, song_id='100005', title='家人的歌'),
                 replace(song, song_id='100006', title='唱'),
                 replace(song, song_id='100008', title='Simple HARD'),
                 replace(song, song_id='100026', title='Ave Mujica', band_ids=(2,), band='Ave Mujica'),
                 replace(song, song_id='100028', title='另一首', band_ids=(2,), band='Ave Mujica', duration_seconds=95))
        from ournotes_bot.domain.meta_query import MetaError
        from ournotes_bot.structured_query import QuerySpec, resolve_query

        def lookup(question):
            spec = QuerySpec('song_meta', meta_request=parse_meta_question(question, self.repo))
            return resolve_query(spec, self.repo)

        def snapshot(server):
            return MetaSnapshot(MetaSource(server, 'r', 's', 1), songs if server == 'jp' else songs[1:3])

        with patch.object(self.repo.song_metrics, 'current', side_effect=snapshot) as source:
            for question, expected in (
                ('夏露露时长', '100019'), ('シャルル的谱面时长是多少？', '100019'),
                ('ID100019 EX 谱面时长', '100019'), ('白噪音的时长', '100105'),
                ('夏露露时长多少秒', '100019'), ('100019时长多少秒', '100019'),
                ('歌曲 夏露露 时长', '100019'), ('歌曲 シャルル 时长', '100019'),
                ('歌曲《夏露露》时长', '100019'),
                ('夏露露的歌曲时长', '100019'), ('歌曲白噪音时长', '100105'),
                ('国际服《春日影》时长', '100091'), ('《春日影 (MyGO!!!!! ver.)》时长', '100007'),
                ('家人的歌时长', '100005'), ('唱时长', '100006'), ('Ave Mujica时长', '100026'),
                ('Simple HARD 时长', '100008'), ('夏露露 EX 的 NPS 是多少？', '100019'),
                ('日服 夏露露 EX 难度 NPS', '100019'), ('日服 シャルル EX 难度 NPS', '100019'),
            ):
                with self.subTest(question=question):
                    source.reset_mock()
                    result = lookup(question)
                    self.assertEqual(result.meta.status, "ok", result.meta.text())
                    source.assert_called_once_with('intl' if question.startswith('国际服') else 'jp')
                    self.assertEqual([row.song.song_id for row in result.meta.rows], [expected])
                    self.assertIn('101.132 秒', result.meta.text())
                    if question.startswith('Simple'):
                        self.assertIsNone(result.meta.spec.difficulty)
                    if 'NPS' in question:
                        self.assertIn('NPS 8', result.meta.text())
            source.reset_mock()
            result = lookup('春日影时长')
            self.assertEqual(result.meta.status, "ok")
            self.assertEqual([row.song.song_id for row in result.meta.rows], ['100007', '100091'])
            for choice in ('MyGO!!!!!', 'CRYCHIC', '100007', '100091', '/问 选'):
                self.assertIn(choice, result.meta.text())
            context = capture_context(result, self.repo)
            selected, _ = execute_followup(context, parse_operation('/问 选 2'), self.repo)
            self.assertEqual([row.song.song_id for row in selected.meta.rows], ['100091'])
            self.assertNotIn('/问 选', selected.meta.text())
            self.assertIn('原候选覆盖', selected.meta.text())
            source.assert_called_once_with('jp')
            for question in ('国际服 夏露露时长', '国际服 春日影 (MyGO!!!!! ver.) 时长',
                             '国际服 《日服夏露露》时长', '唱歌时长', '迷星叫时长', '茉莉花时长'):
                result = lookup(question)
                self.assertEqual(result.meta.status, "empty", question)
                self.assertIn('当前区服', result.meta.text())
                self.assertNotIn('100019', result.meta.text())
            with self.assertRaises(MetaError):
                lookup('夏露露 NPS')
            for question, expected in (('Ave Mujica最短的歌', ['100028']), ('鸡团时长', ['100026', '100028'])):
                result = lookup(question)
                self.assertEqual([row.song.song_id for row in result.meta.rows], expected)

    def test_meta_native_band_filter_still_checks_the_original_arguments(self):
        from ournotes_bot.domain.model_calls import ModelError
        from ournotes_bot.application.chat_native_tools import grounded_meta

        args = {'queries': [{'resource_server': 'jp', 'band_ids': [2]}]}
        (spec,), exploratory = grounded_meta('鸡团时长', args, self.repo)
        self.assertEqual(spec.band_ids, (2,))
        self.assertFalse(exploratory)
        for question in ('夏露露时长', '茉团时长'):
            with self.assertRaises(ModelError):
                grounded_meta(question, args, self.repo)

    def test_chat_level_comparisons_keep_difficulty_and_scope(self):
        from ournotes_bot.domain.regions import CURRENT_REGION, REGIONS
        from ournotes_bot.query.song_conditions import extract_song_conditions
        from ournotes_bot.query.song_metrics import LevelComparison, parse_chat_ranking_question, parse_meta_question

        question = '你评估下哪首28最简单'
        self.assertFalse(extract_song_conditions(question).has_difficulty)
        self.assertEqual(extract_song_conditions('简单难度').difficulty, 'EASY')
        self.assertEqual(extract_song_conditions('EX 28 哪首最困难').difficulty, 'EXPERT')
        self.assertIsNone(parse_meta_question(question, self.repo))
        token = CURRENT_REGION.set(REGIONS['tw'])
        try:
            for text, expected in (
                (question, LevelComparison('intl', '', '28', False)),
                ('哪一首28的歌最简单', LevelComparison('intl', '', '28', False)),
                ('28最简单的歌是哪首', LevelComparison('intl', '', '28', False)),
                ('28级最简单的谱面是哪一张', LevelComparison('intl', '', '28', False)),
                ('Taki你觉得ON的28难度哪首最简单', LevelComparison('intl', '', '28', False)),
                ('Taki，请问 Our Notes 日服 EX 28 里哪张谱最难？', LevelComparison('jp', 'EXPERT', '28', True)),
                ('立希，日服最简单的 HARD 21 是哪首？', LevelComparison('jp', 'HARD', '21', False)),
                ('28.0级里最简单的是哪首', LevelComparison('intl', '', '28.0', False)),
                ('哪首25.50最简单', LevelComparison('intl', '', '25.50', False)),
            ):
                self.assertEqual(parse_chat_ranking_question(text), expected, text)
        finally:
            CURRENT_REGION.reset(token)
        for text in ('哪首28最简单，限 MyGO', '这28首歌哪首最简单', '28首里哪一首最水', '28首歌里哪首最简单',
                     '28号哪首新歌最简单', '哪首28最容易FC', '哪首28最简单？再看看活动',
                     'PJSK哪首28最简单', '哪首28最简单的钢琴谱', '28级任务哪一个最简单',
                     '日服和国际服28哪首最简单', 'EX 28以上哪首最简单', '哪首128最容易', '哪首2 8最容易'):
            self.assertIsNone(parse_chat_ranking_question(text), text)

    def test_chat_song_analysis_keeps_conditions_modes_and_score_settings(self):
        from ournotes_bot.query.song_analysis_intent import Deck, parse_analysis, tool_analysis
        for question, focus, modes, difficulty, titles in (
            ('日服EX28哪首密度最高', 'hard', (), 'EXPERT', ()),
            ('日服EX28哪首密度最低', 'easy', (), 'EXPERT', ()),
            ('日服EX28哪首最容易FC', 'fc', (), 'EXPERT', ()),
            ('28级哪首最难全连', 'fc_high', (), '', ()),
            ('别看定数，哪首28最简单', 'easy', (), '', ()),
            ('EX哪首歌激奏效率最高', 'efficiency', ('gekisou',), 'EXPERT', ()),
            ('请分析一下迷星叫 EX', 'analysis', ('normal', 'gekisou'), 'EXPERT', ('迷星叫',)),
            ('迷星叫普通和激奏的参考分数和效率分别是多少', 'efficiency', ('normal', 'gekisou'), '', ('迷星叫',)),
            ('《迷星叫》NORMAL 普通模式算分', 'score', ('normal',), 'NORMAL', ('迷星叫',)),
            ('《迷星叫》普通难度激奏倍率', 'factor', ('gekisou',), 'NORMAL', ('迷星叫',)),
            ('《迷星叫》EX的难点在哪里', 'peak', (), 'EXPERT', ('迷星叫',)),
            ('迷星叫 EX有什么难点', 'peak', (), 'EXPERT', ('迷星叫',)),
            ('歌曲id 100001和《第二首》EX哪首更好打', 'easy', (), 'EXPERT', ('100001', '第二首')),
        ):
            with self.subTest(question=question):
                result = parse_analysis(question, self.repo)
                self.assertIsNotNone(result)
                self.assertEqual((result.focus, result.modes, result.difficulty, result.titles),
                                 (focus, modes, difficulty, titles))
        for question in ('那激奏呢', 'HARD呢', '定数呢', 'PJSK哪首28最容易FC', '日服和国际服28哪首简单',
                         '哪首28最简单，限 MyGO', '28首歌里哪首最简单', '哪首28最容易AP', '哪首28最简单？再看看活动',
                         '迷星叫 EX和HARD哪首好打', '迷星叫 120%活动加成效率', '迷星叫综合力0算分',
                         '迷星叫 EX技能120/100/130算分', '28级以上哪首效率最高', '激奏活动截止时间',
                         '迷星叫是谁写的', '乐曲分析页面在哪', '给我推荐配队', '我昨天FC了迷星叫'):
            self.assertIsNone(parse_analysis(question, self.repo), question)
        req = parse_analysis('日服 迷星叫 EX 综合力120万 技能100/110/120/130/140 GREAT10% 间隔20秒算分', self.repo)
        self.assertEqual(req.deck, Deck(1200000, tuple((n, 0, 0) for n in (100, 110, 120, 130, 140)), 10, 20))
        self.assertEqual(parse_analysis('那激奏呢', self.repo, req).modes, ('gekisou',))
        self.assertEqual(parse_analysis('换成国际服呢', self.repo, req).resource_server, 'intl')
        self.assertEqual(parse_analysis('改成综合力123456呢', self.repo, req).deck.power, 123456)
        self.assertEqual(parse_analysis('换成HARD呢', self.repo, req).deck, req.deck)
        hard = parse_analysis('日服 EX 28 哪首密度最高', self.repo)
        estimate = parse_analysis('那全连定数呢', self.repo, hard)
        self.assertEqual(estimate.focus, 'fc_high')
        self.assertEqual(parse_analysis('那哪首最容易全连', self.repo, hard).focus, 'fc')
        self.assertEqual(parse_analysis('那普通效率呢', self.repo, estimate).focus, 'efficiency')
        self.assertIsNone(tool_analysis('别看定数，迷星叫简单吗', 'jp', [100001], 'EXPERT', 'fc'))
        self.assertIsNone(tool_analysis('迷星叫好打吗', 'jp', [100001], 'EXPERT', 'fc'))
        self.assertIsNone(tool_analysis('昨天FC了迷星叫，聊聊这歌的难点', 'jp', [100001], 'EXPERT', 'fc'))

    def test_song_analysis_single_character_titles_do_not_capture_ordinary_verbs(self):
        from dataclasses import replace
        from ournotes_bot.query.song_analysis_intent import parse_analysis
        song = self.repo.songs[0]
        self.repo.songs = [replace(song, id=song.id+i, title=name, titles=(name,))
                           for i, name in enumerate(('唱', '顔', '合唱'))]
        for text, titles in (
            ('分析一下日服 唱 EX', ('唱',)), ('分析一下国际服 顔 EX', ('顔',)),
            ('分析下唱EX', ('唱',)), ('分析下合唱EX', ('合唱',)),
            ('分析下《唱》和《顔》EX', ('唱', '顔')),
        ):
            self.assertEqual(parse_analysis(text, self.repo).titles, titles)
        for text in ('能唱首歌吗', '分析一下唱歌怎么样', '谁唱歌更好听', '分析一下我的唱功'):
            self.assertIsNone(parse_analysis(text, self.repo), text)

    def test_meta_ties_unknowns_and_filter_conjunction(self):
        from ournotes_bot.domain.meta_query import MetaSource, MetaSnapshot, MetaSong, MetaQuerySpec, MetaFilter, MetaOrder
        from ournotes_bot.query.song_metrics import select_meta
        rows = tuple(MetaSong(key, key, band, '', '', seconds, ((),)*4) for key, band, seconds in (
            ('10', (5,), 90), ('2', (5,), 90), ('3', None, 70), ('4', (1,), None), ('5', (5,), None)))
        snap = MetaSnapshot(MetaSource('jp','r','s',1),rows)
        spec = MetaQuerySpec(band_ids=(5,), order_by=(MetaOrder('duration_seconds'),))
        result = select_meta(spec,snap)
        self.assertEqual([r.song.song_id for r in result.rows], ['2','10','5'])
        self.assertEqual((result.status,result.coverage.unknown), ('partial',2))
        result = select_meta(replace(spec, filters=(MetaFilter('duration_seconds','lte',80),)), snap)
        self.assertFalse(result.rows)
        self.assertEqual(result.status,'partial')

    def test_level_intervals_are_grounded_and_do_not_consume_other_numbers(self):
        from dataclasses import asdict
        from ournotes_bot.domain.meta_query import MetaError
        from ournotes_bot.domain.model_calls import ModelError
        from ournotes_bot.application.chat_native_tools import grounded_meta
        from ournotes_bot.query.song_metrics import parse_chat_ranking_question, parse_meta_question

        def question(levels):
            return f'日服 EX {levels} NPS最高的前10首'
        expected = parse_meta_question(question('24级以上 29级以下'), self.repo)
        args = {'queries': [json.loads(json.dumps(asdict(expected)))]}
        for form in ('24~29级', '24～29', '24-29级', '24至29', '24 到 29 级', '24级以上且29级以下',
                     '高于23级且低于30级', '24级〜29级', '高于23且低于30', 'Lv.24–29'):
            with self.subTest(levels=form):
                self.assertEqual(grounded_meta(question(form), args, self.repo), ((expected,), False))
                self.assertEqual(parse_chat_ranking_question(question(form)), expected)
        for text in ('GBP EX 24~29 NPS最高的前10首', '日服 EX 24~29 NPS最高的前20首',
                     '日服 EX 24~29 NPS最高的前10首，适合练纵连吗？'):
            self.assertIsNone(parse_chat_ranking_question(text))
        with self.assertRaises(ModelError):
            grounded_meta(question('25~29级'), args, self.repo)
        for invalid in ('29~24级', '29级以上且24级以下', '24~41级', '0~29级', '24.5~29级', '24~29秒',
                        '24~29 30~31', '1/24~1/29', 'BPM 24~29', '24~29 BPM', '24~29级 等级>=30', '高于40级', '低于1级'):
            with self.subTest(invalid=invalid), self.assertRaises(MetaError):
                parse_meta_question(question(invalid), self.repo, named_songs=False)
        title = parse_meta_question('《24~29》 EX 的 NPS 是多少？', self.repo)
        self.assertFalse(title.filters)
        self.assertIn('《24~29》', title.subject)

    def test_site_song_band_scope_and_debut_order_precede_pagination(self):
        from ournotes_bot.application.site_lookup import SiteLookup
        from datetime import datetime, timezone

        self.repo.metadata.update(data_source='haneoka', data_version='fixture', text_version='fixture')
        titles = ['Ave Mujica'] + [f'第{i}首' for i in range(1, 12)]
        dates = ['2026/09/24'] * 8 + ['2026/12/16 15:00', '2026/12/16 15:00', '', '2027/01/01']
        self.repo.songs = [replace(self.repo.songs[0], id=100001+i, title=title, titles=(title,),
                                   band='Ave Mujica', catalog={'available_at': day},
                                   start_at='2026-12-22T00:00:00Z')
                           for i, (title, day) in enumerate(zip(titles, dates))]
        def lookup(question, query='Ave Mujica', page=1):
            search = SiteLookup(self.repo, question, verify=lambda *_: None, rich_details=True, allow_rewrite=True,
                                clock=lambda: datetime(2026, 12, 23, tzinfo=timezone.utc).timestamp())
            return search.search(dict(resource='songs', server='jp', query=query, page=page), None)
        self.assertEqual(lookup('查《Ave Mujica》这首歌')['total_in_snapshot'], 1)
        self.assertEqual(lookup('Ave Mujica是哪个乐队的歌')['total_in_snapshot'], 1)
        self.assertEqual(lookup('按五团分别列出曲目')['total_in_snapshot'], 12)
        self.assertEqual(lookup('五团中《Ave Mujica》这首歌是谁唱的')['total_in_snapshot'], 1)
        ordinary = lookup('Ave Mujica乐队有哪些歌')
        self.assertEqual(ordinary['total_in_snapshot'], 12)
        self.assertEqual(ordinary['items'][0]['title'], 'Ave Mujica')
        recent = lookup('Ave Mujica 最近实装的歌')
        self.assertEqual(recent['total_in_snapshot'], 10)
        self.assertEqual([r['id'] for r in recent['items'][:2]], [100009, 100010])
        self.assertEqual(recent['items'][0]['available_at'], dates[8])
        self.assertTrue(recent['more'])
        second = lookup('鸡团最新歌曲', '鸡团', page=2)
        self.assertEqual([r['id'] for r in second['items']], [100007, 100008])
        self.assertFalse(second['more'])
        self.assertEqual(lookup('最新歌曲', '最新歌曲')['items'][0]['id'], 100009)

    def test_meta_unknown_conditions_and_contract_limits_are_terminal(self):
        from ournotes_bot.domain.meta_query import MetaError, MetaQuerySpec, MetaOrder
        from ournotes_bot.query.song_metrics import parse_meta_question
        self.assertEqual(parse_meta_question('请问母鸡卡最短的歌是哪首',self.repo).band_ids,(2,))
        self.assertIsNone(parse_meta_question('四星5秒技能的成员卡',self.repo))
        self.assertIsNone(parse_meta_question('这首歌的最高难度是多少',self.repo))
        ranking = parse_meta_question('鸡团哪一首歌难度最高', self.repo)
        self.assertEqual(ranking.order_by[0], MetaOrder('max_level', 'desc'))
        for question in ('家团最短的0首', '最短的前51首', '韩服最短的歌', '家团最短但红色的歌', 'NPS最高的歌'):
            with self.subTest(question=question), self.assertRaises(MetaError):
                parse_meta_question(question,self.repo)
        with self.assertRaises(MetaError):
            MetaQuerySpec(difficulty='expert', order_by=tuple(MetaOrder(f) for f in ('notes','nps','level')))
        with self.assertRaises(MetaError):
            MetaQuerySpec.from_dict({'filters':[{'field':'score','op':'eq','value':1}]})


if __name__ == "__main__":
    unittest.main()
