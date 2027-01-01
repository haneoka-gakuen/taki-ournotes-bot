"""Fixed synthetic ON cases; no game-stat claims, network, QQ or paid AI."""
import json
import re
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from ournotes_bot.commands import resolve_command
from ournotes_bot.data import Chart
from ournotes_bot.application.chat_catalog_evidence import catalog_conditions
from ournotes_bot.application.chat_tool_validation import CAPABILITIES, validate_arguments
from ournotes_bot.sources.haneoka.song_traits import SongTraits
from ournotes_bot.sources.moenotes_events import EventSnapshot
from ournotes_bot.structured_query import resolve_query
import test_query_spec
from test_info_queries import catalog, person, gacha, activity, CurrentSource, NOW

CASES = json.loads((Path(__file__).parent / "fixtures/catalog_commands.json").read_text("utf-8"))


class OnLanguageTests(unittest.TestCase):
    def test_short_entity_names_do_not_split_color_filter_words(self):
        self.repo.songs.append(replace(self.repo.songs[0], id=999999,
                                      title="颜", titles=("颜",), localized={}))
        self.repo.songs.append(replace(self.repo.songs[0], id=999998,
                                      title="蓝", titles=("蓝",), localized={}))
        cases = (
            ("颜色为蓝色的歌曲有哪些", "/查曲 颜色=蓝"),
            ("顏色為藍色的歌曲有哪些", "/查曲 颜色=蓝"),
            ("蓝色角色有哪些", "/查卡 颜色=蓝"),
            ("颜色是蓝色的留影卡有哪些", "/查留影卡 颜色=蓝"),
            ("颜的蓝色歌曲", "/查曲 颜 颜色=蓝"),
        )
        for question, command in cases:
            with self.subTest(question=question):
                spec = catalog_conditions(question, self.repo)
                result = resolve_query(spec, self.repo)
                direct = resolve_command(command, self.repo)
                self.assertEqual(result.songs or result.cards or result.support_cards,
                                 direct.songs or direct.cards or direct.support_cards)

    def test_color_phrases_are_filters_not_entity_names(self):
        cases = [
            ("蓝色角色有哪些", "/查卡 蓝色", [1, 2, 3]),
            ("蓝色的成员有哪些", "/查卡 蓝色", [1, 2, 3]),
            ("哪些角色卡是蓝色", "/查卡 蓝色", [1, 2, 3]),
            ("有哪些红卡", "/查卡 红色", [6]),
            ("蓝属性的成员卡有哪些", "/查卡 蓝色", [1, 2, 3]),
            ("属性为蓝色的成员卡有哪些", "/查卡 属性=蓝色", [1, 2, 3]),
            ("颜色是蓝色的留影卡有哪些", "/查留影卡 蓝色", [7]),
            ("蓝属性的歌有哪些", "/查曲 蓝色", [100001, 100002]),
            ("有哪些蓝歌", "/查曲 蓝", [100001, 100002]),
            ("颜色为蓝色的歌曲有哪些", "/查曲 蓝色", [100001, 100002]),
            ("颜色：蓝色的歌曲有哪些", "/查曲 颜色： 蓝色", [100001, 100002]),
            ("颜色是蓝色或绿色的歌曲有哪些", "/查曲 颜色=蓝/绿", [100001, 100002, 100003]),
            ("角色=tmr 属性=蓝色的成员卡有哪些", "/查卡 角色=tmr 颜色=蓝色", [1, 2, 3]),
        ]
        for question, command, ids in cases:
            with self.subTest(question=question):
                actual = resolve_query(catalog_conditions(question, self.repo), self.repo)
                direct = resolve_command(command, self.repo)
                for result in (actual, direct):
                    records = result.songs or result.cards or result.support_cards
                    self.assertEqual(sorted(c.id for c in records), ids)

    def test_filter_dimensions_and_order_through_commands_and_questions(self):
        cases = [
            ("查卡", "成员卡", ["颜色=蓝", "稀有度=SSR/SR", "角色=tmr", "乐队=MyGO", "LIVE=分数提升", "击奏=JUST", "得意=MyGO"], [1, 2]),
            ("查留影卡", "留影卡", ["颜色=蓝", "稀有度=EX", "角色=tmr", "LIVE=分数提升", "击奏=JUST"], [7]),
            ("查曲", "歌曲", ["颜色=蓝", "乐队=MyGO", "EX", "lv<=25", "激奏=JUST"], [100001, 100002]),
        ]
        for command, noun, fields, expected in cases:
            for index in range(len(fields)):
                ordered = fields[index:] + fields[:index]
                for query in (" ".join(ordered), " ".join(reversed(ordered))):
                    with self.subTest(command=command, query=query):
                        direct = resolve_command("/" + command + " " + query, self.repo)
                        spec = catalog_conditions(query + "的" + noun + "有哪些", self.repo)
                        for result in (direct, resolve_query(spec, self.repo)):
                            records = result.songs or result.cards or result.support_cards
                            self.assertEqual(sorted(c.id for c in records), expected)

    def test_color_names_remain_entities_and_unknown_filters_do_not_broaden(self):
        song = replace(self.repo.songs[0], title="蓝", titles=("蓝",), localized={})
        self.repo.songs[0] = song
        self.assertEqual(resolve_command("/查曲 蓝", self.repo).songs, (song,))
        for question in ("颜色为黑色的歌曲有哪些", "黑属性的成员卡有哪些",
                         "颜色为蓝色 不存在的歌曲有哪些", "蓝色角色有哪些但只要未拥有的"):
            self.assertIsInstance(catalog_conditions(question, self.repo), str, question)

    def setUp(self):
        test_query_spec.QuerySpecificationTests.setUp(self)
        base = self.repo.songs[0]
        self.repo.songs += [replace(base, id=100003, title="合成丙", titles=("合成丙",), localized={},
            traits=SongTraits(3, ("COMBO", "JUST", "LUCK")), charts=(Chart("EXPERT",26,26.2,500,""),)),
            replace(base, id=100004, title="合成丁", titles=("合成丁",), localized={},
            traits=SongTraits(1, ("COMBO",)), charts=(Chart("EXPERT",27,27.0,400,""),)),
            replace(base, id=100005, title="缺资料曲", titles=("缺资料曲",), localized={},
            traits=None, charts=(Chart("EXPERT",28,28.0,600,""),))]
        card = self.repo.cards[0]
        self.repo.cards = [replace(c, catalog={"categories":{"live":["score"],"gekisou":["JUST"]},
            "tags":{"1":{"zh":"MyGO!!!!!"}}, "character_ids":[1], "character_links_complete":True}) for c in self.repo.cards]
        for ident, rarity, color, live, gek in [(4,4,3,"life","COMBO"),(5,2,3,"judgement","LUCK"),(6,4,1,"score","JUST")]:
            self.repo.cards.append(replace(card, id=ident, title=f"合成卡{ident}", character="丰川祥子", band="Ave Mujica", localized={},
                rarity=rarity, card_type=color, catalog={"categories":{"live":[live],"gekisou":[gek]},
                "tags":{"2":{"zh":"Ave Mujica"}}, "character_ids":[6],"character_links_complete":True}))
        support = self.repo.support_cards[0]
        self.repo.support_cards = [replace(support,catalog={"categories":{"live":["score"],"gekisou":["JUST"]}}),
            replace(support,id=8,rarity=4,card_type=3,catalog={"categories":{"live":["life"],"gekisou":["COMBO"]}}),
            replace(support,id=9,rarity=3,card_type=1,catalog={"categories":{"live":["duration"],"gekisou":["LUCK"]}})]
        snapshot = catalog(cards=tuple(self.repo.cards),support_cards=tuple(self.repo.support_cards), songs=tuple(self.repo.songs),
            characters=(person(1,"高松灯",birthday=(11,22)), person(6,"丰川祥子","Ave Mujica",birthday=(2,14))),
            activities=(activity(11,"合成活动"), activity(12,"旧活动",end=NOW-1)),
            gachas=(gacha(21,"合成卡池"),gacha(22,"旧卡池",end=NOW-1)))
        for target, value in (("capture_catalog", lambda:snapshot),("card_with_detail",lambda c:c),("support_card_with_detail",lambda c:c)):
            mock = patch.object(self.repo,target,side_effect=value); mock.start();self.addCleanup(mock.stop)
        self.repo.event_cutoffs = CurrentSource(EventSnapshot("jp","11","当前活动","nowOn",(NOW-100)*1000,(NOW+100)*1000,(),source="haneoka"))
        timer = patch("time.time",return_value=NOW);timer.start();self.addCleanup(timer.stop)

    def test_catalog_commands_keep_expected_ids_and_filters(self):
        for row in CASES:
            with self.subTest(command=row["command"]):
                direct = resolve_command(row["command"], self.repo)
                if row["status"] == "invalid_arguments":
                    self.assertEqual(direct.status, row["status"])
                    self.assertIn("仅支持整数等级查询", direct.hint)
                elif row["kind"] == "song":
                    self.assertEqual([s.id for s in direct.songs], row["ids"])
                elif row["kind"] == "chart":
                    self.assertEqual([direct.songs[0].id], row["ids"])
                    charts = [c.difficulty for c in direct.songs[0].charts
                              if not direct.parsed[2] or c.difficulty == direct.parsed[2]]
                    self.assertEqual(charts, row["difficulties"])
                elif row["kind"] in {"card", "support_card"}:
                    self.assertEqual(sorted(c.id for c in direct.catalog.cards), row["ids"])
                else:
                    answer = direct.activity or direct.info
                    ids = sorted({int(x) for x in re.findall(r"(?:角色|活动|卡池) ID (\d+)", answer.text)})
                    self.assertEqual(ids, row["ids"])

    def test_model_typed_dimensions_and_grounding(self):
        cases = [
            ("song.search","蓝色EX25级歌曲",{"colors":[2],"difficulty":"EXPERT","level_operator":"eq","level":25,"integer_level":True},[100001,100002]),
            ("song.search","激奏顺序是JUST/JUST/COMBO的歌曲",{"mission_mode":"exact","missions":["JUST","JUST","COMBO"]},[100001]),
            ("song.search","纯JUST的歌曲",{"mission_mode":"pure","missions":["JUST"]},[100002]),
            ("song.search","混合激奏的歌曲",{"mission_mode":"mixed"},[100001,100003]),
            ("member_card.search","蓝色SSR或SR成员卡",{"colors":[2],"rarities":[4,3]},[1,2]),
            ("member_card.search","生日卡有哪些",{"rarities":[20]},[3]),
            ("support_card.search","EX SNAP有哪些",{"rarities":[10]},[7]),
            ("member_card.search","LIVE分数提升的成员卡",{"live_categories":["score"]},[1,2,3,6]),
            ("support_card.search","LIVE技能延长的SNAP",{"live_categories":["duration"]},[9]),
            ("member_card.search","得意MyGO的成员卡",{"tags":["1"]},[1,2,3]),
            ("member_card.search","角色=tmr或skk 颜色=蓝的成员卡",{"characters":["高松灯","丰川祥子"],"colors":[2]},[1,2,3]),
        ]
        for name,question,args,ids in cases:
            with self.subTest(question=question):
                cap=CAPABILITIES[name]
                payload={"query":"",**args}
                result=validate_arguments(payload,cap,question,self.repo)
                self.assertIsNotNone(result.spec,result)
                resolved=resolve_query(result.spec,self.repo)
                records=resolved.songs or resolved.cards or resolved.support_cards
                self.assertEqual(sorted(r.id for r in records),ids)
                for key in args:
                    broken=payload.copy()
                    broken.pop(key)
                    rejected=validate_arguments(broken,cap,question,self.repo)
                    if args[key] is not False:
                        self.assertIsNone(rejected.spec,(question,key))
        for key,value in (("colors",[True]),("colors",["blue"]),("colors",[[2]]),("missions",["ALL"]),("integer_level",1),("rarities",[10])):
            name="member_card.search" if key=="rarities" else "song.search"
            self.assertIn(key,CAPABILITIES[name].invalid_fields({"query":"",key:value}))

    def test_open_questions_allow_private_catalog_searches_without_authorizing_a_picture(self):
        from ournotes_bot.application.chat_native_tools import TOOLS, can_illustrate, execute
        for question, name, args, ids in (
            ('你觉得on最强的卡是哪一张', 'member_card_search', dict(rarity=4), [1,4,6]),
            ('换个角度呢', 'member_card_search', dict(rarities=[3,4], characters=['tmr'], colors=[2]), [1,2]),
            ('谁更适合上场', 'member_card_search', dict(live_categories=['score'], rarity=4), [1,6]),
            ('只看四星成员卡', 'member_card_search', dict(live_categories=['score'], rarity=4), [1,6]),
            ('你会选哪张', 'support_card_search', dict(rarity=4), [8]),
            ('国际服你会怎么选', 'support_card_search', dict(live_categories=['duration']), [9]),
            ('给我出一道练习题', 'song_search', dict(mission_mode='pure', missions=['JUST']), [100002]),
            ('蓝色的歌曲', 'song_search', dict(colors=[2], mission_mode='pure', missions=['JUST']), [100002]),
            ('蓝色SSR成员卡但只要未拥有的', 'member_card_search', dict(colors=[2], rarities=[4]), [1]),
        ):
            with self.subTest(question=question, args=args):
                tool = TOOLS[name]
                output = execute(tool, args, question, self.repo)
                result, = output.results
                self.assertEqual(sorted(r.id for r in result.cards or result.support_cards or result.songs), ids)
                self.assertEqual(output.evidence()['scope'], 'exploration')
                self.assertIn('其他条件未确认', output.evidence()['note'])
                self.assertFalse(can_illustrate(tool, args, question, output))

    def test_agent_filters_before_paging_and_distinguishes_an_explicit_first_page(self):
        from ournotes_bot.application.chat_native_tools import TOOLS, execute
        from ournotes_bot.domain.model_calls import ModelError
        self.repo.cards = [replace(self.repo.cards[0], id=n, rarity=4 if n%2 else 3) for n in range(10, 50)]
        tool = TOOLS['member_card_search']
        args = dict(rarity=4, page=2)
        output = execute(tool, args, '你会选哪张卡', self.repo)
        answer = output.results[0].catalog
        self.assertEqual(len(answer.cards), 20)
        self.assertEqual([c.id for c in answer.visible], [43,45,47,49])
        for question in ('只要三星卡', '第1页'):
            with self.subTest(question=question), self.assertRaisesRegex(ModelError, 'invalid_argument'):
                execute(tool, args, question, self.repo)

    def test_no_model_command_escape_or_silent_filter_loss(self):
        bad = [
            ("song.search","蓝色EX25.0级歌曲",{"query":"","colors":[2],"difficulty":"EXPERT","level_operator":"eq","level":25}),
            ("member_card.search","蓝色SSR成员卡",{"query":"","rarity":4}),
            ("member_card.search","高松灯的蓝色成员卡",{"query":"丰川祥子","characters":["高松灯"],"colors":[2]}),
            ("song.search","蓝色的歌曲",{"query":"迷星叫","colors":[2]}),
            ("song.search","激奏顺序是JUST/JUST/COMBO的歌曲",{"query":"","mission_mode":"exact","missions":["JUST","COMBO","JUST"]}),
            ("member_card.search","蓝色SSR或SR成员卡",{"query":"颜色=蓝 稀有度=SSR/SR"}),
            ("support_card.search","EX SNAP",{"query":"","rarities":[20]}),
            ("member_card.search","生日卡",{"query":"","rarities":[10]}),
        ]
        for name,q,args in bad:
            with self.subTest(q=q,args=args):
                result=validate_arguments(args,CAPABILITIES[name],q,self.repo)
                self.assertIsNone(result.spec)

    def test_entity_titles_survive_grammar_and_conditions(self):
        song=replace(self.repo.songs[0],title="蓝色的歌",titles=("蓝色的歌",),localized={})
        self.repo.songs[0]=song
        self.repo.cards[0]=replace(self.repo.cards[0],title="生日的约定",localized={})
        for question,command in [("蓝色的歌的27级歌曲","/查曲 蓝色的歌 lv=27"),("生日的约定的蓝色成员卡","/查卡 生日的约定 颜色=蓝")]:
            with self.subTest(question=question):
                result=resolve_query(catalog_conditions(question, self.repo), self.repo)
                direct=resolve_command(command,self.repo)
                self.assertEqual(result.cards or result.songs, direct.cards or direct.songs)

    def test_wrong_types_and_fabricated_constraints_are_rejected(self):
        cap=CAPABILITIES["song.search"]
        for field in ("difficulty","level_operator","mission_mode"):
            for value in ([],{},True):
                with self.subTest(field=field,value=value):
                    self.assertIn(field,cap.invalid_fields({"query":"",field:value}))
        for mode, missions in (("exact", ["JUST"]), ("pure", ["COMBO", "JUST"]),
                               ("all", ["JUST"] * 4), ("mixed", ["LUCK"])):
            with self.subTest(mode=mode):
                self.assertIn("missions", cap.invalid_fields({"mission_mode": mode, "missions": missions}))
        for name in ("activity.get","gacha.search","character.get"):
            self.assertNotIn(name,CAPABILITIES)
        name="song.search"
        for args in ({"query":"迷星叫"},{"query":"迷星叫","colors":[2]}):
            result=validate_arguments(args,CAPABILITIES[name],"迷星叫蓝色歌曲但只要未拥有的",self.repo)
            self.assertIsNone(result.spec)

    def test_page_keeps_filters_once_in_tool_arguments(self):
        q="蓝色SSR或SR成员卡第2页"
        args={"query":"","colors":[2],"rarities":[4,3],"page":2}
        grounded=validate_arguments(args,CAPABILITIES["member_card.search"],q,self.repo)
        self.assertNotIn("页",grounded.spec.card_request.query)
        self.assertIsNotNone(grounded.spec)
        self.assertEqual(grounded.spec.page,2)
        self.assertEqual(sorted(c.id for c in resolve_query(grounded.spec,self.repo).cards),[1,2])

    def test_negated_range_words_use_shared_level_evidence(self):
        for phrase, ids in (("不高于25级",[100001,100002]),("至少25级",[100001,100002]),("不到25级",[])):
            with self.subTest(phrase=phrase):
                spec = catalog_conditions("蓝色" + phrase + "的歌曲", self.repo)
                result = resolve_query(spec, self.repo)
                self.assertEqual([s.id for s in result.songs],ids)
