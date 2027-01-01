"""Query-spec-v1 synthetic snapshot: semantic parity, never live accuracy claims."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from ournotes_bot.commands import resolve_command
from ournotes_bot.data import Chart, SongRepository
from ournotes_bot.application.chat_native_tools import TOOLS, execute
from ournotes_bot.application.chat_tool_validation import CAPABILITIES, validate_arguments
from ournotes_bot.domain.model_calls import ModelError
from ournotes_bot.query.event_cutoff_query import parse_cutoff, parse_natural_cutoff
from ournotes_bot.sources.haneoka.song_traits import SongTraits
from ournotes_bot.sources.yatta import BASE, build_data, detail_catalog
from ournotes_bot.structured_query import resolve_query
from test_query import CHARACTERS, CARDS, SONGS, META
from test_card_catalog import raw_detail


class QuerySpecificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        aliases = root / 'aliases.json'
        aliases.write_text(json.dumps({'song': {}, 'card': {}}), encoding='utf-8')
        env = patch.dict('os.environ', {'OURNOTES_ALIAS_FILE': str(aliases)})
        env.start()
        self.addCleanup(env.stop)
        self.repo = SongRepository(BASE, root / 'cache.json')
        self.repo.songs, self.repo.cards = build_data(CHARACTERS, CARDS, SONGS, META)
        song = replace(self.repo.songs[0], traits=SongTraits(2, ('JUST', 'JUST', 'COMBO')),
                       charts=(Chart('HARD', 20, 20.0, 0, ''), Chart('EXPERT', 25, 25.5, None, '')))
        self.repo.songs = [song, replace(song, id=100002, title='合成乙', titles=('合成乙',), localized={},
            traits=SongTraits(2, ('JUST',)), charts=(Chart('EXPERT', 25, 25.0, 123, ''),))]
        card = replace(self.repo.cards[0], id=1, card_type=2, rarity=4,
                       catalog=detail_catalog(raw_detail()))
        self.repo.cards = [card, replace(card, id=2, rarity=3), replace(card, id=3, rarity=20)]
        from ournotes_bot.data import SupportCard
        self.repo.support_cards = [SupportCard(7, '合成SNAP', card.character, (card.character,),
            10, 2, 0, 0, 0, '', '', '', catalog=detail_catalog(raw_detail(True)))]
        self.repo.metadata = {'cached_at': 'query-spec-v1', 'schema': self.repo.CACHE_SCHEMA,
                              'member_skill_index_complete': True, 'card_catalog_version': 1}
        for name in ('card_with_detail', 'support_card_with_detail'):
            load = patch.object(self.repo, name, side_effect=lambda card: card)
            load.start()
            self.addCleanup(load.stop)

    def test_spoken_rarity_multiselect_preserves_color_and_ids(self):
        tool = TOOLS['member_card_search']
        args = dict(colors=[2], rarities=[4, 3])
        direct = resolve_command('/查卡 颜色=蓝 稀有度=SSR/SR', self.repo)
        for separator in ('或', ' 或 ', '/', '、', '|', ','):
            question = '蓝色 SSR' + separator + 'SR 成员卡'
            result = execute(tool, args, question, self.repo).results[0]
            self.assertEqual(tuple(c.id for c in result.catalog.cards), (1, 2))
            self.assertEqual(result.catalog.request.filters, direct.catalog.request.filters)
        with self.assertRaisesRegex(ModelError, 'invalid_argument'):
            execute(tool, args, '蓝色 SSR或未知 成员卡', self.repo)

    def test_direct_card_multiselect_punctuation_and_unknown_value(self):
        for command in ("/查卡", "/查留影卡"):
            for assignment in ("=", ":", "："):
                for separator in ("/", ",", "，", "、", "|", "或"):
                    with self.subTest(command=command, assignment=assignment, separator=separator):
                        args = f"颜色{assignment}蓝{separator}红 稀有度{assignment}SSR"
                        result = resolve_command(f"{command} {args}", self.repo)
                        self.assertIsNotNone(result.catalog, args)
                        self.assertEqual(set(result.catalog.request.filters.type), {1, 2})
                        self.assertEqual(result.catalog.request.filters.rarity, (4,))
                        invalid = resolve_command(f"{command} 颜色{assignment}蓝{separator}虚构色", self.repo)
                        self.assertEqual(invalid.status, "invalid_arguments")

    def test_standalone_alias_lookup_is_removed(self):
        from ournotes_bot.application.replies import recognizes_message
        from ournotes_bot.commands import HELP_TEXTS, handle_command
        from ournotes_bot.domain.model_calls import ModelError, ToolCall
        from ournotes_bot.application.chat_native_tools import validate_call

        for head in ('查缩写', 'abbrev', '略称'):
            for suffix in ('', ' tmr'):
                with self.subTest(head=head, suffix=suffix):
                    command = '/' + head + suffix
                    self.assertFalse(recognizes_message(command))
                    self.assertIn('没有识别', handle_command(command, self.repo))
                    self.assertTrue(all('/' + head not in help_text for help_text in HELP_TEXTS.values()))

        with self.assertRaises(ModelError):
            validate_call(ToolCall('call', 'catalog_info', '{"kind":"abbreviation","query":"tmr"}'))

    def test_snap_alias_resolves_in_its_card_category(self):
        from ournotes_bot.commands import handle_command
        from ournotes_bot.query.entity_lexicon import known_alias_names, resolve_entity, unverified_alias_count
        import os
        path = Path(os.environ['OURNOTES_ALIAS_FILE'])
        path.write_text(json.dumps({'support_card': {'照片': '7', '不存在照片': '999'}}), encoding='utf-8')
        self.assertIn('照片', known_alias_names(self.repo))
        self.assertNotIn('不存在照片', known_alias_names(self.repo))
        self.assertEqual(unverified_alias_count(self.repo), 1)
        self.assertIn('词库：有效', handle_command('/数据状态', self.repo))
        self.assertEqual(resolve_entity('support_card', '照片', self.repo), '7')
        with patch.object(self.repo, 'support_card_with_detail', side_effect=lambda card: card):
            result = resolve_command('/查留影卡 照片', self.repo)
        self.assertEqual(tuple(card.id for card in result.support_cards), (7,))
        tool = execute(TOOLS['support_card_search'], {'query': '照片'}, '照片的留影卡', self.repo)
        self.assertEqual(tool.results[0].support_cards, result.support_cards)
        path.write_text(json.dumps({'support_card': {'照片': '7'}, 'card': {'照片': '1'}}), encoding='utf-8')
        self.assertEqual(resolve_entity('card', '照片', self.repo), '1')
        self.assertEqual(resolve_entity('support_card', '照片', self.repo), '7')

    def test_snap_only_character_alias_and_failed_file_status(self):
        from ournotes_bot.commands import handle_command
        from ournotes_bot.query.entity_lexicon import known_alias_names
        import os
        self.repo.cards = []
        path = Path(os.environ['OURNOTES_ALIAS_FILE'])
        path.write_text(json.dumps({'character': {'灯照片': '高松灯'}}), encoding='utf-8')
        for nickname in ('tmr', '灯照片'):
            self.assertIn(nickname, known_alias_names(self.repo))
            result = resolve_command('/查留影卡 ' + nickname, self.repo)
            self.assertEqual(tuple(card.id for card in result.support_cards), (7,))
        path.write_text('{', encoding='utf-8')
        self.assertIn('沿用本进程最后有效版本', handle_command('/数据状态', self.repo))
        self.assertIn('灯照片', known_alias_names(self.repo))

    def test_alias_change_invalidates_continuation_version(self):
        from ournotes_bot.query.continuation import catalog_version
        import os
        path = Path(os.environ['OURNOTES_ALIAS_FILE'])
        before = catalog_version(self.repo)
        stat = path.stat()
        path.write_text(json.dumps({'support_card': {'照片': '7'}}), encoding='utf-8')
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        after = catalog_version(self.repo)
        self.assertNotEqual(before, after)
        path.write_text('{', encoding='utf-8')
        self.assertEqual(after, catalog_version(self.repo))

    def test_song_normalization_and_complete_sets(self):
        cases = (
            ('蓝色 lv25', '蓝色 lv25的歌曲', '=', 'eq', 25, '', (100001, 100002)),
            ('蓝色 lv<=20', '蓝色 20级以下的歌曲', '<=', 'lte', 20, '', ()),
            ('蓝色 HD lv<=20', '蓝色 HD 20级以下的歌曲', '<=', 'lte', 20, 'HARD', (100001,)),
        )
        for command, question, symbol, operator, level, difficulty, ids in cases:
            with self.subTest(command=command):
                args = dict(colors=[2], level_operator=operator, level=level,
                            difficulty=difficulty, integer_level=True)
                direct = resolve_command('/查曲 ' + command, self.repo)
                result = execute(TOOLS['song_search'], args, question, self.repo).results[0]
                for selection in (direct.song_selection, result.song_selection):
                    self.assertEqual(selection.request.colors, (2,))
                    self.assertTrue(selection.request.integer_level)
                    self.assertEqual(selection.request.comparison, symbol)
                    self.assertEqual(selection.request.level, level)
                    self.assertEqual(tuple(s.id for s in selection.songs), ids)

    def test_decimal_metric_filters_keep_their_units_and_comparisons(self):
        from ournotes_bot.domain.meta_query import MetaFilter, MetaSnapshot, MetaSong, MetaSource
        from ournotes_bot.query.song_metrics import parse_meta_question, execute_meta

        chart = (('level', 25), ('notes', 910), ('nps', 9.2), ('bpm_min', 95.5),
                 ('bpm_first', 95.5), ('bpm_max', 122))
        song = MetaSong('100001', '甲', (1,), 'MyGO!!!!!', '', 95.5, ((), (), (), chart))
        snapshot = MetaSnapshot(MetaSource('jp', 'fixture', 'offline', 1), (song,))
        with patch.object(self.repo.song_metrics, 'current', return_value=snapshot):
            for question, field, op, value in (
                ('EX NPS至少9.2的歌', 'nps', 'gte', 9.2),
                ('EX密度不高于9.2的歌曲', 'nps', 'lte', 9.2),
                ('时长不低于95.5的歌曲', 'duration_seconds', 'gte', 95.5),
                ('时长至多95.5的歌曲', 'duration_seconds', 'lte', 95.5),
                ('EX BPM等于95.5的歌曲', 'bpm_min', 'eq', 95.5),
            ):
                with self.subTest(question=question):
                    spec = parse_meta_question(question, self.repo)
                    self.assertEqual(spec.filters, (MetaFilter(field, op, value),))
                    self.assertEqual([row.song.song_id for row in execute_meta(spec, self.repo).rows], ['100001'])

    def test_song_tool_accepts_only_integer_levels_with_or_without_color(self):
        capability = CAPABILITIES['song.search']
        for color in ('', '蓝色'):
            args = dict(query='', difficulty='EXPERT', level_operator='gte', integer_level=True)
            if color:
                args['colors'] = [2]
            for level in (25, 25.0, 25.5):
                arguments = dict(args, level=level)
                result = validate_arguments(arguments, capability, color + 'EX25以上的歌曲', self.repo)
                self.assertEqual(result.spec is not None, type(level) is int, arguments)

    def test_mission_modes_and_order_are_not_interchangeable(self):
        for value, mode, ids in (
            ('JUST', 'contains', (100001, 100002)), ('纯JUST', 'pure', (100002,)),
            ('混合', 'mixed', (100001,)), ('包含全部JUST/COMBO', 'all', (100001,)),
            ('JUST/JUST/COMBO', 'exact', (100001,)), ('JUST/COMBO/JUST', 'exact', ()),
        ):
            with self.subTest(value=value):
                answer = resolve_command('/查曲 激奏=' + value, self.repo)
                self.assertEqual(answer.song_selection.request.mode, mode)
                self.assertEqual(tuple(s.id for s in answer.songs), ids)

    def test_card_filters_bd_ex_and_list_detail_parity(self):
        for command, question, tool, rarities, ids in (
            ('/查卡 颜色=蓝 稀有度=SSR/SR', '成员卡 颜色=蓝 稀有度=SSR/SR', 'member_card_search', [4, 3], (1, 2)),
            ('/查卡 BD', 'BD成员卡有哪些', 'member_card_search', [20], (3,)),
            ('/查留影卡 EX', 'EX留影卡有哪些', 'support_card_search', [10], (7,)),
        ):
            with self.subTest(command=command):
                direct = resolve_command(command, self.repo)
                args = dict(rarities=rarities, colors=[2] if '蓝' in question else [])
                result = execute(TOOLS[tool], args, question, self.repo).results[0]
                self.assertEqual(result.catalog.request.filters, direct.catalog.request.filters)
                self.assertEqual(tuple(c.id for c in result.catalog.cards), ids)
                self.assertEqual(direct.catalog.request.mode, 'detail' if len(ids) == 1 else 'list')
                self.assertEqual(tuple(c.id for c in direct.catalog.cards), ids)
        with patch.object(self.repo, 'card_with_detail', side_effect=lambda card: card):
            self.assertEqual(resolve_command('/查卡 3', self.repo).catalog.request.mode, 'detail')
        self.assertEqual(resolve_command('/查卡 EX', self.repo).status, 'invalid_arguments')
        self.assertEqual(resolve_command('/查留影卡 BD', self.repo).status, 'invalid_arguments')

    def test_model_contract_parity_only_for_exposed_fields(self):
        question = '高松灯的SSR成员卡有哪些'
        validated = validate_arguments({'query': '高松灯', 'rarity': 4, 'page': 1},
                                       CAPABILITIES['member_card.search'], question, self.repo)
        self.assertIsNotNone(validated.spec)
        self.assertEqual(validated.spec.rarity, 4)
        actual = resolve_query(validated.spec, self.repo)
        direct = resolve_command('/查卡 角色=高松灯 稀有度=SSR', self.repo)
        self.assertEqual(tuple(c.id for c in actual.cards), (1,))
        self.assertEqual(actual.cards, direct.cards)
        for capability, arguments, field in (
            ('member_card.search', {'query': '', 'rarity': 20}, 'rarity'),
            ('support_card.search', {'query': '', 'rarity': 10}, 'rarity'),
            ('member_card.search', {'query': '', 'colors': ['blue']}, 'colors'),
        ):
            with self.subTest(capability=capability, field=field):
                self.assertIn(field, CAPABILITIES[capability].invalid_fields(arguments))

    def test_missing_zero_unknown_and_ambiguity_are_distinct(self):
        def field(question):
            return execute(TOOLS['field_query'], {}, question, self.repo).results[0]
        missing = field('100001 EX Note')
        zero = field('100001 HD Note')
        unknown = field('不存在歌曲 EX Note')
        self.assertIn('暂无资料', missing.short_text)
        self.assertIn('0 Notes', zero.short_text)
        self.assertEqual(zero.status, 'success')
        self.assertEqual(unknown.status, 'unknown_entity')
        self.repo.songs.append(replace(self.repo.songs[0], id=100003))
        self.assertEqual(field('迷星叫 EX Note').status, 'ambiguous')

    def test_cutoff_numbers_keep_their_namespaces(self):
        direct = parse_cutoff('/查榜线 hk id1 20-40')
        local = parse_natural_cutoff('查榜线 hk id1 20-40')
        for request in (direct, local):
            self.assertIsNotNone(request)
            self.assertFalse(request.error)
            self.assertEqual(request.server, 'tw')
            self.assertEqual(request.event_id, '1')
            self.assertEqual(request.mode, 'range')
            self.assertEqual(request.ranks, tuple(range(20, 41)))
        near = parse_cutoff('/查榜线 1')
        self.assertEqual(near.event_id, '')
        self.assertEqual(near.ranks, tuple(range(1, 12)))

    def test_card_contract_is_immutable_and_keeps_import_identity(self):
        from dataclasses import FrozenInstanceError
        from ournotes_bot.domain.card_query import CardFilters, CardRequest
        from ournotes_bot.query.card_catalog import CardRequest as CompatibleRequest
        from ournotes_bot.structured_query import QuerySpec
        from ournotes_bot.query.entity_lexicon import EntityRef
        self.assertIs(CardRequest, CompatibleRequest)
        filters=CardFilters(rarity=(4,),character=('高松灯',))
        with self.assertRaises(FrozenInstanceError):filters.rarity=(3,)
        with self.assertRaises(TypeError):CardFilters(rarity=[4])
        request=CardRequest(page=7,filters=filters)
        spec=QuerySpec('card',card_request=request,page=2)
        self.assertEqual((request.page,spec.card_request.page,replace(spec,page=3).card_request.page),(7,2,3))
        for fields in ({'card_query':''},{'subject':EntityRef('card',1)},{'rarity':4},
                       {'skill_query':'得分'},{'skill_kind':'live'}):
            with self.subTest(fields=fields),self.assertRaises(ValueError):
                QuerySpec('card',card_request=request,**fields)
        with self.assertRaises(ValueError):QuerySpec('support_card',card_request=request)
        with self.assertRaises(ValueError):CardRequest(card_id=1,filters=filters)

    def test_canonical_agent_direct_parity_and_no_execution_reparse(self):
        from ournotes_bot.application import chat_catalog_evidence
        from ournotes_bot.query.card_catalog import parse_card_request
        question='成员卡 颜色=蓝 稀有度=SSR/SR 角色=高松灯'
        command='/查卡 颜色=蓝 稀有度=SSR/SR 角色=高松灯'
        direct=resolve_command(command,self.repo)
        with patch.object(chat_catalog_evidence,'parse_card_request',wraps=parse_card_request) as parsed:
            grounded=validate_arguments({'query':'','colors':[2],'rarities':[3,4],'characters':['tmr'],'page':1},
                                        CAPABILITIES['member_card.search'],question,self.repo)
            self.assertIsNotNone(grounded.spec,grounded)
            self.assertEqual(parsed.call_count,1)
        with patch('ournotes_bot.structured_query.parse_card_request',side_effect=AssertionError('display reparsed')):
            model=resolve_query(grounded.spec,self.repo)
            label_only=resolve_query(replace(grounded.spec,card_request=replace(
                grounded.spec.card_request,query='展示标签不能作为过滤条件')),self.repo)
        self.assertEqual(model.cards,direct.cards)
        self.assertEqual(label_only.cards,direct.cards)
        original = {'query':'','colors':[2],'rarities':[3,4],'characters':['tmr'],'page':1}
        for changes in ({'colors':[]},{'rarities':[4]},{'characters':['skk']},
                        {'query':'角色=高松灯'},{'tags':['invented']}):
            arguments={**original, **changes}
            rejected=validate_arguments(arguments,CAPABILITIES['member_card.search'],question,self.repo)
            self.assertIsNone(rejected.spec,changes)
        from ournotes_bot.application.chat_native_tools import TOOLS, can_illustrate, execute
        for extra in ({'bands':['MyGO']}, {'page':2}, {'live_categories':['life']}):
            args = {**original, **extra}
            tool = TOOLS['member_card_search']
            probe = execute(tool, args, question, self.repo)
            self.assertEqual(probe.evidence()['scope'], 'exploration')
            self.assertFalse(can_illustrate(tool, args, question, probe))
            self.assertLessEqual({c.id for c in probe.results[0].cards}, {c.id for c in direct.cards})

    def test_typed_count_and_followup_never_parse_display_text(self):
        from ournotes_bot.query.card_catalog import parse_card_request
        from ournotes_bot.query.continuation import capture_context,execute_followup,Operation
        from ournotes_bot.structured_query import QuerySpec
        self.repo.cards=[replace(self.repo.cards[0],id=i) for i in range(1,36)]
        request=parse_card_request('SSR 页2',self.repo)
        result=resolve_query(QuerySpec('card',card_request=request,page=2),self.repo)
        context=capture_context(result,self.repo)
        self.assertEqual(context.query.card_request,request)
        with patch('ournotes_bot.structured_query.parse_card_request',side_effect=AssertionError('reparsed')):
            count=resolve_query(QuerySpec('card',card_request=request,page=2,field='count'),self.repo)
            next_result,_=execute_followup(context,Operation('page',1),self.repo)
            with patch.object(self.repo,'card_with_detail',side_effect=lambda card:card):
                selected,_=execute_followup(context,Operation('select',2),self.repo)
        self.assertIn('35 张',count.short_text)
        self.assertEqual(next_result.catalog.visible[0].id,33)
        self.assertEqual(selected.catalog.cards[0].id,18)

    def test_filtered_id_is_not_the_unfiltered_shortcut_and_legacy_adapts_once(self):
        from ournotes_bot.query.card_catalog import parse_card_request,execute_card_request
        from ournotes_bot.structured_query import QuerySpec
        from ournotes_bot.query.entity_lexicon import EntityRef
        with patch.object(self.repo,'card_with_detail',side_effect=lambda card:card) as detail:
            exact=parse_card_request('1 颜色=红色',self.repo)
            self.assertEqual((exact.mode,exact.card_id,exact.filters.title_ids),('detail',None,(1,)))
            self.assertEqual(execute_card_request(exact,self.repo).status,'empty')
            detail.assert_not_called()
            with patch('ournotes_bot.structured_query.parse_card_request',side_effect=AssertionError('generated command parsed')):
                legacy=resolve_query(QuerySpec('card',EntityRef('character','高松灯'),rarity=4),self.repo)
            self.assertEqual(tuple(c.id for c in legacy.cards),(1,))
            with patch('ournotes_bot.structured_query.parse_card_request',wraps=parse_card_request) as parse:
                resolve_query(QuerySpec('card',card_query='SSR',page=2),self.repo)
                self.assertEqual(parse.call_count,1)
