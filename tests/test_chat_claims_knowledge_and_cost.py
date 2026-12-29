"""Checks for the knowledge table reader and persisted group/model cost projections."""

import json
import os
import sqlite3
import unittest
from unittest.mock import patch

import test_continuation
from contextlib import closing
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from test_console_policies import native_profile
from ournotes_bot.application.usage_ledger import UsageLedger, day
from ournotes_bot.domain.model_calls import ModelError, Usage
from ournotes_bot.query.knowledge_retrieval import labelled_tables


class KnowledgeTableTests(unittest.TestCase):
    def test_table_with_extra_or_missing_cells_keeps_source_verbatim(self):
        for row in ("| COMBO |", "| COMBO | three | extra |"):
            with self.subTest(row=row):
                text = f"|区间|条件|\n|---|---|\n| JUST | two |\n{row}\n"
                self.assertEqual(labelled_tables(text), text)


class LiveKnowledgeTests(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        from scripts.prepare_live_knowledge import drafts
        from ournotes_bot.query import knowledge_retrieval as search
        from ournotes_bot.sources.knowledge_files import parse_document

        docs = [parse_document(text) for text in drafts()]
        self.assertTrue(all(doc.review_status == 'draft' for doc in docs))
        self.assertEqual(len(docs), len({doc.id for doc in docs}))
        self.rows = search.build_lexical_index([(doc, SimpleNamespace(approval_revision=0)) for doc in docs])
        self.assertEqual(len(self.rows), len(docs), 'Keep conditions and sources in a single passage')

    def lookup(self, question, scope, *, rewrite=None):
        from ournotes_bot.query import knowledge_retrieval as search

        pool = tuple(row for row in self.rows if set(scope.servers) <= set(row.chunk.servers)
                     and row.chunk.applicability.matches(scope, '2026-12-23'))
        query = search.chat_search_terms(rewrite or question, question=question)
        ranked = search.rank(query, pool, None, distinct_documents=True)
        limit = 6 if scope.server == 'common' else 4
        return search.bounded(search.complete_sections(ranked, pool), limit, prioritize_adjacent=True)

    def test_collection_rejects_missing_or_duplicate_cells_and_nonintegral_rates(self):
        from scripts.build_live_tables import grid
        from scripts.prepare_live_knowledge import shares

        axes = (('phase', [1]), ('rank', [1, 2]))
        row = dict(phase=1, rank=1, value=250)
        rows = [dict(row, rank=2, value=190), row]
        self.assertEqual(grid(rows, axes, 'value'), {1: [250, 190]})
        for invalid in (rows[:1], [*rows, row], [row, dict(row, rank=3)]):
            with self.assertRaises(ValueError):
                grid(invalid, axes, 'value')
        for weights in ([0, 0], [-1, 101], [1, 2]):
            with self.assertRaises(ValueError):
                shares(weights)

    def test_numeric_claims_retain_table_and_calculation_sources(self):
        from ournotes_bot.domain.knowledge import KnowledgeScope

        for question, article, table, facts in (
            ('LUCK 初始和续抽概率', 'on-live-lottery', 'GekisouLuckBonusLot',
             ('10%/26%/20%/44%', '90%/70%/50%/30%', '重置')),
            ('长条的抽选条累积量', 'on-live-gauge', 'GekisouLuckBasePoint',
             ('50%/30%/20%', 'BAD、MISS 加0', '固定2')),
            ('教学和正常打歌的抽选条上限', 'live-rush', 'Settings',
             ('140', '70', '50/35', '旧版', '演出分加10%')),
            ('激奏名次加成', 'on-live-ranking', 'GekisouRankingScoreBonus',
             ('区间序号', '向下取整', '个人自由演出分')),
            ('综合力和单键得分怎么算', 'live-base', 'Settings', ('101.9', '101', '90分')),
        ):
            with self.subTest(question=question):
                hits = self.lookup(question, KnowledgeScope(server='common'))
                self.assertIn(article, [c.doc_id for c in hits])
                hit = next(c for c in hits if c.doc_id == article)
                self.assertTrue(all(f in hit.text for f in facts))
                refs = [r for r in hit.source_refs if 'MasterLive'+table+'.json?' in r.uri]
                self.assertEqual(len(refs), 2)
                self.assertTrue(any(r.kind == 'reviewed_analysis' for r in hit.source_refs))
                self.assertNotIn('{', hit.text)

    def test_rewritten_scoring_questions_find_calculations_in_the_first_batch(self):
        from ournotes_bot.domain.knowledge import KnowledgeScope

        for player, rewrite, expected, fact in (
            ('日服激奏里的 luck 怎么玩啊？能抽到哪几种，哪个给的点数最多？',
             '激奏 LUCK 玩法 抽到哪几种 点数', 'live-rush', '0/5/10/10'),
            ('综合力1019、Lv5、折算数30，普通tap打P，满血开辅助没别的加成，单键90还是91分？',
             '普通打歌 单键得分公式 综合力1019 Lv5 折算数30 普通tap PERFECT 满血开辅助 取整',
             'live-base', '再向下取整'),
        ):
            with self.subTest(player=player):
                first = self.lookup(player, KnowledgeScope(server='jp'), rewrite=rewrite)[0]
                self.assertEqual(first.doc_id, expected)
                self.assertIn(fact, first.text)

    def test_versions_follow_server_corrections_and_never_cross(self):
        from ournotes_bot.natural_query.native_tools import scope_for

        previous = None
        for server, version, question in (
            ('jp', '1.3.0', '日服1.3.0 普通Tap的PERFECT判定区间多大'),
            ('intl', '1.3.1', '国际服1.3.1呢？'),
            ('jp', None, '那日服呢？'),
        ):
            scope = scope_for(question, dict(server=server, version=version, date=None), previous,
                              reset_on_server_change=True)
            hits = self.lookup('普通Tap的PERFECT判定区间', scope)
            self.assertTrue(hits, question)
            hit = hits[0]
            self.assertEqual(hit.doc_id, 'on-live-timing-1')
            self.assertIn('±50 ms', hit.text)
            self.assertFalse(self.lookup('P判多宽', replace(scope, version='1.3.1' if server == 'jp' else '1.3.0')))
            previous = scope

    def test_named_notes_take_priority_even_when_the_grade_is_missing(self):
        from ournotes_bot.domain.knowledge import KnowledgeScope

        for question, ids in (
            ('P判多宽', ['1']),
            ('长条尾的p判多宽', ['11']),
            ('长按尾的JUST判定窗口有多大', ['11']),
            ('普通长按尾能打出just吗', ['11']),
            ('粉键和长条尾perfect判定窗口一样吗', ['5', '11']),
            ('critical tap和普通tap的P窗差几ms', ['1', '2']),
            ('滑条尾的JUST窗口', ['22']),
            ('长按尾 JUST', ['11']),
            ('JUST 长条尾', ['11']),
            ('Trace有just吗', ['21']),
        ):
            with self.subTest(question=question):
                hits = self.lookup(question, KnowledgeScope())
                expected = {'on-live-timing-' + key for key in ids}
                self.assertEqual({hit.doc_id for hit in hits[:len(ids)]}, expected)
                if 'just' in question.lower():
                    self.assertIn('JUST', hits[0].text)
                    self.assertIn('未列', hits[0].text)
                    self.assertFalse(any('±2 ms' in hit.text for hit in hits))
                if ids == ['11'] and 'p判' in question:
                    self.assertIn('前84/后66', hits[0].text)

    def test_comparisons_with_a_shared_note_name_keep_both_tables(self):
        from ournotes_bot.domain.knowledge import KnowledgeScope

        for question, pair in (
            ('长条头尾的P窗分别是多少', ('10', '11')),
            ('长按头和尾的判定范围', ('10', '11')),
            ('长条起点和结束的判定时间', ('10', '11')),
            ('长按起点和终点的判定范围', ('10', '11')),
            ('普通单点和critical单点的P窗有区别吗', ('1', '2')),
            ('长条尾和头的P窗', ('10', '11')),
            ('长条头尾的JUST窗口一样吗', ('10', '11')),
            ('普通单点跟critical的判定时间', ('1', '2')),
            ('普通和critical长按头的P窗', ('10', '15')),
        ):
            with self.subTest(question=question):
                hits = self.lookup(question, KnowledgeScope())
                self.assertEqual({hit.doc_id for hit in hits[:2]}, {'on-live-timing-' + k for k in pair})

    def test_rewritten_comparisons_keep_the_players_notes_on_first_search(self):
        from ournotes_bot.domain.knowledge import KnowledgeScope

        for question, rewrite, pair in (
            ('普通单点跟critical的P窗差多少？都按5级算。', '普通单点 Critical 辅助5级 PERFECT 判定窗', ('1', '2')),
            ('Critical Tap 和普通 Tap 的P判差几毫秒', 'Critical Tap P判', ('1', '2')),
            ('长条头尾的P窗分别是多少', '长按尾 PERFECT 判定范围', ('10', '11')),
            ('普通和critical长按头的P窗', 'Critical 长按头 判定时间', ('10', '15')),
            ('粉键和长条尾的判定窗一样吗', '粉键 判定窗口', ('5', '11')),
            ('普通单点跟critical的P窗是不是一样？', '普通单点 Critical 辅助5级 PERFECT 判定窗', ('1', '2')),
            ('长条头尾的P窗是不是一样', '长按尾 PERFECT 判定范围', ('10', '11')),
            ('普通长按头、critical长按头和粉键的P窗分别多少？', '粉键 判定窗', ('10', '15', '5')),
            ('Trace、Trace尾和粉键的P窗分别多少？', '粉键 判定窗', ('21', '22', '5')),
        ):
            with self.subTest(question=question):
                hits = self.lookup(question, KnowledgeScope(server='jp', version='1.3.0'), rewrite=rewrite)
                self.assertEqual({hit.doc_id for hit in hits[:len(pair)]}, {'on-live-timing-' + k for k in pair})

    def test_search_does_not_copy_unrelated_or_excluded_note_names(self):
        from ournotes_bot.query.knowledge_retrieval import chat_search_terms

        for question, rewrite in (
            ('PJSK 普通单点跟critical的P窗差多少', '普通单点 判定窗'),
            ('普通单点跟critical的P窗差多少', 'PJSK 普通单点 判定窗'),
            ('别比较普通单点跟critical的P窗，讲普通单点', '普通单点 判定窗'),
            ('粉键不好划，普通单点的P窗多宽？', '普通单点 判定窗'),
            ('粉键和长条尾的P窗一样吗？普通单点呢？', '普通单点 判定窗'),
            ('普通单点跟critical的P窗差多少', '普通单点 断连'),
            ('普通单点跟critical的P窗差多少', '普通单点 判定窗'.ljust(500)),
        ):
            with self.subTest(question=question):
                self.assertEqual(chat_search_terms(rewrite, question=question), chat_search_terms(rewrite))

    def test_engine_explanations_have_their_own_verifiable_reference(self):
        for row in self.rows:
            chunk = row.chunk
            if '引擎' not in chunk.text:
                continue
            with self.subTest(article=chunk.doc_id):
                refs = [s for s in chunk.source_refs if s.kind == 'reviewed_analysis']
                self.assertEqual(len(refs), 1)
                self.assertIn('[source:' + refs[0].source_id + ']', chunk.text)
                self.assertIn('live-engine.md#', refs[0].uri)
                section = refs[0].uri.split('#')[-1]
                note = Path(__file__).resolve().parents[1] / 'docs/knowledge/live-engine.md'
                self.assertIn('## ' + section, note.read_text(encoding='utf8').lower().splitlines())

    def test_luck_ranking_is_resolved_for_both_servers_with_distinct_sources(self):
        from ournotes_bot.domain.knowledge import KnowledgeScope

        for server, version, question, rewrite in (
            ('jp', '1.3.0', '日服LUCK同点先看分还是P数？', None),
            ('intl', '1.3.1', '国际服到底比激奏分还是点数？', 'LUCK 英文帮助 最终激奏分 中文 点数 实际排名'),
            ('common', None, '那日服跟国际服实际一样吗？', '日服与国际服 LUCK 区间排名 实装 排序 中英文帮助'),
            ('common', None, '日服和国际服 LUCK 同分怎么判？我看英文写的是比激奏分？', None),
            ('common', None, '那80个P和85个P谁赢？连P数也一样呢？', 'LUCK 点数和区间得分都一样 PERFECT 数 并列'),
        ):
            with self.subTest(question=question):
                scope = KnowledgeScope(server=server, version=version)
                first = self.lookup(question, scope, rewrite=rewrite)[0]
                self.assertEqual(first.doc_id, 'live-luck')
                text = first.text.split('\n\n', 1)[1]
                self.assertIn('实际排名规则相同', text.split('。', 1)[0])
                order = ['最终 LUCK pt', '区间得分', '区间 PERFECT 数', '并列']
                self.assertEqual(sorted(order, key=text.index), order)
                self.assertIn('英文教程', text)
                self.assertIn('最终激奏分', text)
                self.assertNotRegex(text, '待核实|无法确认|不能据此|实测证明')
                refs = [r for r in first.source_refs if r.kind == 'official_game_text']
                self.assertEqual(len(refs), 2)
                for ref in refs:
                    self.assertIn('tutorial_live_gekisou_review_luck_summary_message', ref.locator)
                    self.assertIn('120005', ref.locator)
                    self.assertIn('120008', ref.locator)
                    self.assertIn('[source:'+ref.source_id+']', text)
                analysis, = [r for r in first.source_refs if r.kind == 'reviewed_analysis']
                self.assertRegex(analysis.uri, r'/blob/[0-9a-f]{40}/docs/knowledge/live-engine\.md#luck$')

    def test_draft_player_questions_return_scoped_source_and_answer_together(self):
        from ournotes_bot.domain.knowledge import KnowledgeScope

        for server, question, expected, *facts in (
            ('jp', 'PERFECT 的判定区间多大来着', 'on-live-timing-1', '±50', '100 ms'),
            ('intl', '国际服P窗多少', 'on-live-timing-1', '±50'),
            ('common', '日服和国际服普通tap判定一样吗', 'on-live-timing-1', '±50'),
            ('jp', '早50ms刚好算P吗', 'on-live-timing-1', '边界'),
            ('jp', '辅助5级普通单点的good是多少毫秒', 'on-live-timing-1', '±129'),
            ('jp', 'critical tap的P窗', 'on-live-timing-2', '±92'),
            ('intl', '粉键判定前后多少ms', 'on-live-timing-5', '前83/后67'),
            ('jp', 'flick开满辅助perfect窗', 'on-live-timing-5', '前108/后67'),
            ('jp', '长条头判定范围', 'on-live-timing-10', '±50'),
            ('jp', '长按松手能晚多少毫秒', 'on-live-timing-11', '前84/后66'),
            ('jp', '类型12对应哪个音符', 'on-live-timing-12', '未确认'),
            ('jp', 'critical长按头判定', 'on-live-timing-15', '±92'),
            ('jp', 'trace判定窗口', 'on-live-timing-21', '±67'),
            ('intl', '滑条尾判定', 'on-live-timing-22', '±92'),
            ('jp', '激奏just基础窗口几ms', 'on-live-timing-1', '±2'),
            ('jp', 'bad和miss分别扣多少血', 'on-live-grades', '扣50', '扣100'),
            ('intl', 'great和good给多少分', 'on-live-grades', '80%', '50%'),
            ('jp', 'JUST比P多多少分', 'on-live-grades', '230%'),
            ('jp', '99连和100连有啥差别', 'on-live-combo', '100 连'),
            ('intl', '激奏400连加多少', 'on-live-combo', '400 连'),
            ('jp', '普通combo加成500以后呢', 'on-live-combo', '500 连'),
            ('jp', '开辅助还能AP吗', 'live-assist', '90%'),
            ('jp', '粉键必须按箭头划吗', 'live-notes', '任意方向'),
            ('intl', '判定调一格是几ms', 'live-offset', '没有给出'),
            ('jp', 'GOOD断连吗', 'live-clear', '续连'),
            ('jp', '空血之后还能拿分吗', 'live-life', '0.3'),
            ('jp', '长条中间的点怎么算分', 'live-score', '10%'),
            ('jp', '加分技能怎么叠加', 'live-stack', '1.30'),
            ('intl', '队长技能何时发动', 'live-skills', '队长'),
            ('jp', '普通演出有just吗', 'live-just', '只有激奏'),
            ('jp', 'COMBO区间断了之前还算吗', 'live-gekiso-combo', '最大连击'),
            ('jp', '日服luck平局怎么比', 'live-luck', '最终'),
            ('intl', '国际服luck平局怎么比', 'live-luck', '英文'),
            ('common', '日服和国际服LUCK区间同分怎么判，英文有区别吗', 'live-luck', '最终激奏分', 'LUCK pt', '实际排名规则相同'),
            ('common', '国际服和日服luck同分规则一样吗', 'live-luck', '英文', '实际排名规则相同'),
            ('jp', '激奏有人点直接开始怎么抽歌', 'live-gekiso', '其他玩家', '全员'),
            ('jp', 'RUSH续抽概率多少', 'on-live-lottery', '90%', '70%', '50%', '30%'),
            ('common', '日服和国际服LUCK初始抽中rush的概率是44%吗', 'on-live-lottery', '44%', '权重'),
            ('intl', 'LUCK有保底吗，几次必出rush', 'on-live-lottery', '保底', '必出'),
            ('jp', '正常打歌要攒多少才抽一次？进 rush 后呢？加的那 10% 是加幸运点还是演出分？',
             'live-rush', '140', '70', '10%', '演出分'),
            ('intl', '国际服教学里那50和35是怎么回事', 'live-rush', '教学', '50', '35'),
            ('jp', 'LUCK里普通tap打P、great、good各涨多少槽', 'on-live-gauge', '7/8/9', '5/6/7', '固定3'),
            ('intl', 'Trace和长条中间点涨多少抽选条', 'on-live-gauge', '2', '中间点'),
            ('common', 'SUPER LUCKY跟LUCKY RUSH单次各给多少pt', 'live-rush', '0/5/10/10', '直接'),
            ('jp', '五人纯LUCK第一到第五的名次加分是多少', 'on-live-ranking', '250/190/160/100/100', '额外'),
            ('intl', '激奏三种区间都有，排名加成多少', 'on-live-ranking', '370/290/250/170/170'),
            ('jp', '激奏两种混合区间第一加多少', 'on-live-ranking', '333/222/111/100/100'),
            ('jp', '打歌基础分公式，谱面等级怎么算', 'live-base', '0.005', '向上取整'),
            ('intl', '空血后回血技能能救回来吗', 'live-life', '普通回血', '0'),
            ('jp', 'JUST获得量阶梯奖励怎么算', 'live-count', '1/1/2/2/2/3'),
            ('intl', '激奏COMBO按哪一帧算倍率', 'live-gekiso-combo', '40 ms'),
            ('jp', '综合HSR和乐队评级的最高奖励档分别是多少', 'on-live-rating', '646000', '129200'),
            ('jp', 'RUSH和支援31各加10%是1.2倍吗', 'live-luck-buffs', '1.21', '相乘'),
            ('jp', '激奏LUCK保底后，有多少概率抽中RUSH？', 'live-luck-support', '29/23/47', '38/62'),
            ('intl', '有保底的情况下rush几率多少', 'live-luck-support', '29/23/47', '38/62'),
            ('jp', '连续几次没出会保底吗 LUCK RUSH', 'on-live-lottery', '必出'),
            ('jp', 'LUCK保底SUPER时出RUSH概率是多少', 'live-luck-support', '38/62', '初始表'),
            ('intl', 'HSR的0档也有奖励吗', 'on-live-rating', '0档无奖励'),
            ('jp', '激奏类型越多第三名的奖励加成越高吗？', 'on-live-ranking', '反而降低', '第四、第五名持平'),
            ('common', '激奏区间类型越多名次加成一定越高吗，第三名呢？', 'live-reward', '120011', '反而降低'),
            ('intl', '激奏匹配范围按评级分几档', 'on-live-match', '115499', '重叠'),
            ('intl', '激奏奖励看个人还是全队', 'live-reward', '全员'),
            ('jp', 'HSR怎么算', 'live-hsr', '舍入'),
            ('intl', '竞技场能刷rating吗', 'live-hsr-modes', '不计入'),
            ('common', '两服High Score Rating公式一样吗', 'live-hsr', '舍入'),
            ('jp', '激奏每场一定有三种区间吗', 'live-gekiso', '三种'),
            ('jp', '判辅会把great变成p吗', 'live-assist-level', '限次'),
            ('intl', '自动调整辅助要连续20个P吗', 'live-assist-level', '未核实'),
            ('jp', 'GOOD判定会断连吗', 'live-clear', '续连'),
            ('jp', 'BAD判定会断连吗', 'live-clear', '清空连击'),
            ('jp', 'great判定可以转成perfect吗', 'live-assist-level', '限次'),
            ('jp', 'JUST判定比PERFECT高吗', 'live-just', '更严格'),
            ('jp', 'MISS判定会掉多少血', 'on-live-grades', '扣100'),
            ('jp', 'P窗粉键多大', 'on-live-timing-5', '前83/后67'),
            ('jp', 'P窗critical tap怎么看', 'on-live-timing-2', '±67'),
        ):
            with self.subTest(question=question):
                scope = KnowledgeScope(server=server)
                hits = self.lookup(question, scope)
                self.assertIn(expected, [chunk.doc_id for chunk in hits])
                found = next(chunk for chunk in hits if chunk.doc_id == expected)
                self.assertTrue(all(fact in found.text for fact in facts))
                for region in scope.servers:
                    path = '/jp/' if region == 'jp' else '/en/'
                    self.assertTrue(any(path in ref.uri and ref.locator for ref in found.source_refs))
                self.assertFalse(found.applicability.matches(KnowledgeScope(server=server, version='0.1'), '2026-12-23'))


class KnowledgeApplicabilityTests(unittest.TestCase):
    def test_agent_aliases_are_bounded_and_do_not_conflate_pickup_or_personal_photos(self):
        from ournotes_bot.query.knowledge_retrieval import chat_search_terms
        for question, phrase in (('国服ライブスキップの報酬', '演出跳过 奖励'),
                                 ('編成シミュレーター 所持カード', '配队工具 我的卡牌'),
                                 ('羽丘配队能指定一张留影吗', '必选留影'),
                                 ('指定一张留影和指定一首乐曲要从什么地方加', '必选留影 选择乐曲'),
                                 ('配隊如何固定成員', '必选成员'),
                                  ('跨赛季能留几枚 Picks', '拨片'),
                                  ('隊伍是全局最佳嗎', '证明最优'),
                                  ('配队里指定谱面', '选择乐曲'),
                                  ('配隊想選歌', '选择乐曲'),
                                  ('网页版和我实际打的怎么差这么多', '配队结果'),
                                  ('想用自有卡', '我的卡牌'),
                                  ('只看活動獎品', '活动奖励'),
                                  ('这张留影必须带，怎么设置', '必选留影'),
                                 ('ＢＡＮＤ ＲＡＮＫ 和成员卡照片', '乐队评价值 留影'),
                                 ('撃奏アリーナのピック', '激奏竞技场 拨片')):
            self.assertEqual(chat_search_terms(question), question+' '+phrase)
        for text in ('ピックアップ', '我的旅游照片', 'スキップ 演出跳过', 'x'*498+'扫荡',
                     '哪种 guitar pick 顺手', 'S2 pick-up 角色', '竞技场 pickup 转蛋', '你这赛季 pick 谁',
                     '我觉得这支队伍最佳',
                     '同名留影固定加分吗', '配队里固定练习时间', '已兌換的券還能用嗎',
                     '我今天实打差了一千分', '这张留影必须带上才安心'):
            self.assertEqual(chat_search_terms(text), text)

    def test_chat_prefers_each_requested_subject_before_repeating_a_manual(self):
        from ournotes_bot.domain.knowledge import Applicability, EvidenceChunkV1
        from ournotes_bot.query.knowledge_retrieval import IndexRow, chat_search_terms, rank

        def row(key, name, body, label):
            chunk = EvidenceChunkV1(key, 'a'*64, 1, name, 'b'*64, body, (),
                                    Applicability('current', None, None, None, ''), 'official', ())
            return IndexRow(chunk, body, (label,))

        rows = (row('overview', 'o', '网站的常用功能', '网站介绍'),
                row('team', 't1', '自己的卡怎么配队', '用自己的卡配队'),
                row('team', 't2', '自己的卡怎么配队，卡牌范围', '用自己的卡配队'))
        query = chat_search_terms('taki介绍一下我们网站有哪些功能，再说自己的卡怎么配队')
        self.assertNotIn('taki', query.lower())
        self.assertIn('我的卡牌', query)
        ranked = rank(query, rows, None, distinct_documents=True)
        self.assertEqual({r.doc_id for r in ranked[:2]}, {'team', 'overview'})
        self.assertEqual(chat_search_terms('立希和爱音的生日'), '立希和爱音的生日')

        photos = (row('rule', 'r', '国际服快照怎么加乐队评价', '留影计入评价'),
                  row('other', 'o', '快照 620 的团数', '快照620'),
                  row('card', 'c', '跨团是谁，关联几个团', '快照62'))
        ranked = rank('国际服快照62图上有几个团，怎么加乐队评价', photos, None, distinct_documents=True)
        self.assertEqual({r.doc_id for r in ranked[:2]}, {'card', 'rule'})

        tickets = (row('prior', 'p', 'S1 券能继续使用，S2 开始后仍有效', 'S1券 使用期限'),
                   row('current', 'c', 'S2 券的日期', 'S2转蛋券 使用期限'),
                   row('lineup', 'l', 'S2 券新增的名单', 'S2必得券 追加卡池'),
                   row('pass', 's', 'S2 通行证的日期', '第二赛季通行证'))
        for question, expected in (
            ('S2 的券使用期限', 'current'), ('S1 券能用到哪天', 'prior'),
            ('S2 券新增哪些池', 'lineup'), ('S2 通行证哪天结束', 'pass'),
        ):
            with self.subTest(question=question):
                ranked = rank(chat_search_terms(question), tickets, None, distinct_documents=True)
                self.assertEqual(ranked[0].doc_id, expected)
        ranked = rank(chat_search_terms('S2 券新增了哪些池，使用期限到哪天'), tickets,
                      None, distinct_documents=True)
        self.assertEqual({r.doc_id for r in ranked[:2]}, {'lineup', 'current'})

        seasons = (row('season', 'a', 'S2 起止日期', '第二赛季通行证'),
                   row('picks', 'b', '拨片还能继续用，S2 的拨片', '拨片跨季'),
                   row('noise', 'c', 'S2 排名奖励', '排名'))
        ranked = rank('S2 从哪天开始，剩下的拨片还能继续用吗', seasons, None, distinct_documents=True)
        self.assertEqual([c.doc_id for c in ranked], ['picks', 'season'])

    def test_game_shorthand_does_not_pull_in_unrequested_comparisons(self):
        from ournotes_bot.domain.knowledge import Applicability, EvidenceChunkV1
        from ournotes_bot.query.knowledge_retrieval import IndexRow, chat_search_terms, rank

        def row(key, label):
            chunk = EvidenceChunkV1(key, '0'*64, 1, key, '1'*64, label, (),
                                    Applicability('current', None, None, None, ''), 'official', ())
            return IndexRow(chunk, label, (label,), (1.0,))

        rows = (row('on', 'ON 的辅助演出和 AP'), row('game-rhythm-maimai', '舞萌 AP+'),
                row('game-rhythm-arcaea', 'Arcaea 的 FR'), row('slang', '混合声部 混FR'))
        def ids(query):
            return [c.doc_id for c in rank(chat_search_terms(query), rows, (1.0,), distinct_documents=True)]
        for text in ('ON 辅助演出 AP', '只有一个 GOOD 能 FC 吗', '音游里的混 FR 是什么意思'):
            self.assertTrue({'game-rhythm-maimai', 'game-rhythm-arcaea'}.isdisjoint(ids(text)))
        self.assertEqual(ids('音游里的混 FR 是什么意思')[0], 'slang')
        self.assertIn('game-rhythm-arcaea', ids('Arcaea 的 FR'))
        self.assertIn('game-rhythm-maimai', ids('舞萌的 AP+'))
        self.assertIn('maimai', chat_search_terms('国际服激奏舞台 AP', question='舞萌人刚来 ON，激奏舞台会掉 AP？'))
        self.assertEqual(chat_search_terms('激奏舞台 AP', question='别拿舞萌比，只问 ON 激奏的 AP'), '激奏舞台 AP')
        self.assertEqual(len(rank('AP', rows, (1.0,))), 4)
        for question in ('ON判定比不比PJSK严格？两边GOOD都断连吗？',
                         'ON 的 GOOD 不比 PJSK 宽松吗？两边都会断连？'):
            self.assertIn('PJSK', chat_search_terms('ON GOOD 断连', question=question))
        self.assertNotIn('PJSK', chat_search_terms('ON GOOD 断连', question='不比PJSK，ON GOOD断连吗？'))
        rewritten = 'ON 队长第六次开 LIVE 技'
        self.assertEqual(chat_search_terms(rewritten, question='玩啤酒烧烤转来ON，队长有第六次吗？'),
                         rewritten+' PJSK')
        for question in ('ON 队长第六次开吗？', '不要拿 PJSK 比，只问 ON 的队长', '邦邦 ON 技能机制'):
            self.assertEqual(chat_search_terms(rewritten, question=question), rewritten)
        self.assertEqual(chat_search_terms('PJSK 技能', question='从 Garupa 转来 ON'), 'PJSK 技能')

    def test_comparison_tags_and_shared_note_names_are_independent_of_article_ids(self):
        from ournotes_bot.domain.knowledge import Applicability, EvidenceChunkV1
        from ournotes_bot.query.knowledge_retrieval import IndexRow, rank
        from ournotes_bot.query.live_notes import NOTES, timing_title, timing_titles

        for key, labels, yes, no in (
                ('renamed', ('对照游戏：maimai', '异作判定'), '舞萌 AP', 'ON 的 AP'),
                ('other', ('对照游戏:ExampleGame', '判定'), 'ExampleGame AP', 'OtherExampleGame AP'),
                ('new-edition', ('Arcaea 的 FR',), 'Arcaea FR', 'ON FR')):
            chunk = EvidenceChunkV1(key, '0'*64, 1, key, '1'*64, labels[-1], (),
                                    Applicability('current', None, None, None, ''), 'official', ())
            row = IndexRow(chunk, labels[-1], labels, (1.0,))
            self.assertTrue(rank(yes, (row,), (1.0,), distinct_documents=True))
            self.assertFalse(rank(no, (row,), (1.0,), distinct_documents=True))
        for query, notes in (
                ('普通和特殊长按起点判定窗', ('10', '15')), ('普通长条起点 vs Critical 判定窗', ('10', '15')),
                ('普通单点对比长条起点的判定窗', ('1', '10')), ('长按起点与终点判定窗', ('10', '11'))):
            self.assertEqual(timing_titles(query, joined_only=True), {timing_title(NOTES[n][0]) for n in notes})

    def test_agent_knowledge_gaps_check_actual_passages_and_separate_deadlines(self):
        from types import SimpleNamespace
        from ournotes_bot.query.knowledge_retrieval import chat_evidence_gaps
        exchange = SimpleNamespace(text='Season 2 赛季中可以继续兑换 S1 券。')
        expiry = SimpleNamespace(text='已兑换的 S1 券可用至指定日期。')
        self.assertEqual(chat_evidence_gaps('S3 什么时候结束？', [exchange]), ['S3'])
        self.assertEqual(chat_evidence_gaps('赛季５兑换截止是哪天？', [exchange]), ['S5'])
        self.assertEqual(chat_evidence_gaps('第2赛季是什么时候？', [exchange]), [])
        self.assertEqual(chat_evidence_gaps('S1 券兑换截止和使用期限一样吗？', [exchange]), ['到手后的使用期限'])
        self.assertEqual(chat_evidence_gaps('S1 券兑换截止和使用期限一样吗？', [exchange, expiry]), [])
        self.assertEqual(chat_evidence_gaps('S2券分解给多少星石？', [exchange]), ['分解', '星石'])
        listing = SimpleNamespace(text='S2 券的名单有变化。S1 券可用至本月底。')
        self.assertEqual(chat_evidence_gaps('S2 券的抽卡最后一天？',[listing]), ['S2券使用期限'])
        self.assertEqual(chat_evidence_gaps('S1 券和 S2 券的使用期限？',[listing]), ['S2券使用期限'])
        self.assertEqual(chat_evidence_gaps('S2 券的使用期限？',[listing,SimpleNamespace(text='S2 券月底失效。')]),[])
        self.assertEqual(chat_evidence_gaps('竞技场第3期开始日期？',[listing]), ['S3'])
        self.assertEqual(chat_evidence_gaps('第3期活动的开始日期？',[listing]), [])
        missed = '國際服第一賽季的通行證期滿，達標忘了領，去哪裡補拿？'
        unrelated = SimpleNamespace(text='赛季任务通行证 Season 1。S2 未领取的奖励进礼物盒。')
        matching = SimpleNamespace(text='国际服 S1 没领取的奖励会送到礼物盒。')
        self.assertEqual(chat_evidence_gaps(missed, [unrelated]), ['S1通行证未领奖励'])
        self.assertEqual(chat_evidence_gaps(missed, [unrelated, matching]), [])
        short = '第一季任务通行证漏领的奖励可以去礼物盒拿吗？'
        for region in ('jp', 'common'):
            self.assertEqual(chat_evidence_gaps(short, [matching], server=region), ['日服S1通行证未领奖励'])
        self.assertEqual(chat_evidence_gaps(short, [matching], server='intl'), [])
        both = SimpleNamespace(text='赛季任务通行证 S2 结束时，未领取的奖励会收到礼物盒。')
        self.assertEqual(chat_evidence_gaps('S2 通行证忘领怎么办？', [both], server='common'), [])
        for wording in ('首季通行证达标没拿奖励', 'S1 通行证奖励忘了点'):
            self.assertEqual(chat_evidence_gaps(wording, [matching], server='jp'), ['日服S1通行证未领奖励'])
        self.assertEqual(chat_evidence_gaps('S2 通行证，不是 S1，忘了领怎么办？', [both], server='jp'), [])
        self.assertEqual(chat_evidence_gaps('跳过是否同步帮我改分？',[listing]), [])
        vague = SimpleNamespace(text='1.2.0 的说明只写着每日次数有限。')
        exact = SimpleNamespace(text='合成数值为每天三次，价格 50 星石，比例 20%。')
        question = '每天能用几次，价格和百分比呢？'
        self.assertEqual(chat_evidence_gaps(question, [vague]), ['比例', '价格', '次数'])
        self.assertEqual(chat_evidence_gaps(question, [exact]), [])
        self.assertFalse(chat_evidence_gaps('好几次都找不到配队入口', [vague]))

    def test_hybrid_chat_preserves_full_passage_match_against_partial_neighbors(self):
        from types import SimpleNamespace
        from ournotes_bot.query.knowledge_retrieval import IndexRow, rank

        def article(key, title, text, similarity):
            chunk = SimpleNamespace(key=key, doc_id=key, chunk_id=key, text=text)
            return IndexRow(chunk, title+' '+text, (title,), (similarity,))

        for query, partial in (
            ('LUCK 英文帮助 最终激奏分 中文 点数 实际排名', 'LUCK 激奏 排名'),
            ('演出券 领取 期限 更正', '演出券 领取'),
        ):
            with self.subTest(query=query):
                neighbors = [article(str(i), '相关资料', partial, .95) for i in range(5)]
                full = article('full', '对照', query.replace('实际排名', '实际 排名'), .01)
                rows = [full, *neighbors]
                self.assertEqual(rank(query, rows, None)[0], full.chunk)
                self.assertNotEqual(rank(query, rows, (1.,))[0], full.chunk)
                self.assertEqual(rank(query, rows, (1.,), distinct_documents=True)[0], full.chunk)
                labels = article('labels', query, partial, .01)
                self.assertNotEqual(rank(query, [labels, *neighbors], (1.,), distinct_documents=True)[0], labels.chunk)

    def test_chat_compaction_keeps_new_terms_corrections_and_semantic_match(self):
        from types import SimpleNamespace
        from ournotes_bot.query.knowledge_retrieval import IndexRow, rank

        def article(key, title, text, similarity):
            chunk = SimpleNamespace(key=key, doc_id=key, chunk_id=key, text=text)
            return IndexRow(chunk, title+' '+text, (title,), (similarity,))

        rows = [article('a', '演出跳过', '演出跳过 跳过 奖励', .95),
                article('b', '巡演', '跳过', .55),
                article('c', '更正', '跳过 奖励', .60),
                article('d', '商店', '拨片', .65),
                article('e', '版本', '回复', 1.0)]
        question = '演出跳过 奖励 拨片'
        self.assertEqual(len(rank(question, rows, (1.,))),5)
        for vector in (None, (1.,)):
            hits = rank(question, rows, vector, distinct_documents=True)
            self.assertEqual({c.key for c in hits}, set('acde') if vector else set('acd'))
            # No label hit on the leader. Keep the full list for paraphrases.
            self.assertEqual(rank('奖励', rows, vector, distinct_documents=True), rank('奖励', rows, vector))

    def test_chat_conditions_require_specific_rule_in_the_read_scope(self):
        from types import SimpleNamespace
        from ournotes_bot.query.knowledge_retrieval import chat_evidence_gaps

        basic = SimpleNamespace(text='有留影可以参与乐队评价。挑战记录每期重置，每天刷新跳过次数。')
        detailed = SimpleNamespace(text='缺少成员时，有留影也生效。跳过次数会在 04:00 刷新。')
        for question in ('留影加评价，没成员卡也算不算', '只有 SNAP，没有对应的成员卡',
                         '国際版でメンバー未所持でもスナップが反映される？'):
            self.assertEqual(chat_evidence_gaps(question, [basic]), ['未持有成员'])
            self.assertEqual(chat_evidence_gaps(question, [basic,detailed]), [])
        self.assertEqual(chat_evidence_gaps('活动有成员和留影吗', [basic]), [])
        self.assertEqual(chat_evidence_gaps('跳过次数几点刷新？', [basic]), ['刷新时间'])
        self.assertEqual(chat_evidence_gaps('跳过次数几点刷新？', [detailed]), [])
        self.assertEqual(chat_evidence_gaps('哪天刷新？', [basic]), [])
        self.assertEqual(chat_evidence_gaps('周一几点刷新次数？', [SimpleNamespace(text='每周一刷新')]), ['刷新时间'])

    def test_chat_marks_missing_controls_and_season_spelled_in_chinese(self):
        from types import SimpleNamespace
        from ournotes_bot.query.knowledge_retrieval import chat_evidence_gaps
        base = SimpleNamespace(text='S2 任务奖励，手动录入卡牌。')
        self.assertEqual(chat_evidence_gaps('第二赛季奖励', [base]), [])
        for question, gap, evidence in (
                ('第三赛季的期限', 'S3', 'S3 结束时间'),
                ('S3 奖励', 'S3', '第三赛季的奖励'),
                ('配队可以分享只读链接吗', '分享链接', '暂不支持分享。'),
                ('能自动从账号读卡吗', '自动读卡', '自动同步卡牌'),
                ('哪天重置次数？', '刷新日期', '每日刷新'),
                ('会自动领取吗？', '自动领取', '到期自动发放'),
                ('贡献系数是多少', '系数', '倍率为一'),
                ('怎么邀请好友一起编辑卡库', '协作编辑', '允许多人编辑'),
                ('榜单几分钟刷新', '刷新间隔', '每 20 分钟刷新'),
                ('跳过会加多少角色羁绊？', '羁绊值', '每次 3 点羁绊'),
                ('每张留影加多少具体评价值？', '乐队评价值', '乐队评价值 + 30'),
                ('给多少经验值', '经验值', '获得 1 EXP')):
            self.assertIn(gap, chat_evidence_gaps(question,[base]))
            self.assertEqual(chat_evidence_gaps(question,[SimpleNamespace(text=evidence)]), [])

    def test_agent_requested_controls_and_actions_need_matching_body_text(self):
        from types import SimpleNamespace
        from ournotes_bot.query.knowledge_retrieval import IndexRow, chat_evidence_gaps, rank
        card = SimpleNamespace(chunk_id='a', text='留影增加乐队评价值。同期活动赠送别的奖励。')
        how = SimpleNamespace(chunk_id='b', text='从必选留影添加。')
        rows = [IndexRow(c, '必选留影 留影', ('必选留影',)) for c in (card,how)]
        self.assertEqual(rank('必选留影', rows, None)[0].chunk_id, 'b')
        self.assertEqual(chat_evidence_gaps('必选留影在哪里', [card]), ['必选留影'])
        self.assertFalse(chat_evidence_gaps('必选留影在哪里', [card,how]))
        for query, label, answer in (('能否同步设置', '同步', '不支持同步'),
                                     ('几率是多少', '概率', '出现率 5%'),
                                     ('券能转赠吗', '转赠', '禁止转赠'),
                                     ('成绩自动上传游戏吗', '自动写入游戏', '不自动写回游戏')):
            self.assertEqual(chat_evidence_gaps(query,[card]),[label])
            self.assertFalse(chat_evidence_gaps(query,[SimpleNamespace(text=answer)]))

    def test_agent_exact_amounts_need_numbers_in_the_requested_unit(self):
        from types import SimpleNamespace
        from ournotes_bot.query.knowledge_retrieval import chat_evidence_gaps
        wrong = SimpleNamespace(text='第 3 首歌开放，自由演出可消耗 5 星石，每日 5 次。')
        exact = SimpleNamespace(text='最多 **三首** 歌，消耗 １０ 点体力，送两张留影，另有拨片 × 50。')
        for prompt, missing in (
                ('配队能同时算多少首歌？', '歌曲数量'), ('要多少体力？', '体力数量'),
                ('赠送几张留影？', '张数'), ('送多少拨片？', '拨片数量')):
            self.assertIn(missing, chat_evidence_gaps(prompt, [wrong]), prompt)
            self.assertEqual(chat_evidence_gaps(prompt, [exact]), [], prompt)
        split = [SimpleNamespace(text='总计 10'), SimpleNamespace(text='张数不详。')]
        self.assertEqual(chat_evidence_gaps('需要几张？', split), ['张数'])
        details = SimpleNamespace(text='LV.15，100 分，2 颗，8 条，通行证共 30 档。')
        noisy = SimpleNamespace(text='第 8 条，第 2 颗，等 10 分钟，三分之一，到第 4 档奖励。'
                                    '通行证更新，券池增加了两档招募的卡。')
        for query, label in (('上限几级', '等级'), ('榜上第十有多少分', '分数'), ('几颗', '颗数'),
                             ('长押有几条', '条数'), ('通行证总共多少档', '通行证档数')):
            self.assertEqual(chat_evidence_gaps(query, [noisy]), [label])
            self.assertEqual(chat_evidence_gaps(query, [details]), [])
        for text in ('我打过哪几首 FC', '有好几张留影了', '上期最高 S 这次跳过给多少档？',
                     '还要几分钟', '要留几分之一', '想看自己能拿多少分，选哪个目标？'):
            self.assertFalse(chat_evidence_gaps(text, [wrong]), text)
        self.assertEqual(chat_evidence_gaps('第十名多少分，还能追吗？', [noisy]), ['分数'])
        self.assertEqual(chat_evidence_gaps('开这一档需要多少分呢？', [noisy]), ['分数'])

    def test_approved_document_server_order_is_preserved_on_each_retrieved_chunk(self):
        from test_platform_boundary import KnowledgeAuthorityTests

        fixture = KnowledgeAuthorityTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        servers = ("intl", "jp")
        fixture.write_fixture(2, server=servers)
        fixture.service.refresh()
        lease = fixture.retrieve(server="common").lease
        self.assertTrue(lease.chunks)
        self.assertEqual([part.servers for part in lease.chunks], [servers] * len(lease.chunks))

    def test_agent_letter_grades_and_numbered_seasons_are_distinct_body_matches(self):
        from ournotes_bot.domain.knowledge import Applicability, EvidenceChunkV1
        from ournotes_bot.query.knowledge_retrieval import IndexRow, rank
        chunk = EvidenceChunkV1('fixture','0'*64,1,'a','1'*64,'竞技场 S1',(),
                                Applicability('current',None,None,None,''),'official',())
        rows = [IndexRow(replace(chunk,chunk_id=ident,text=body),'挑战 S S1 S2',())
                for ident,body in (('a','赛季 S1'),('b','赛季 S2'),('c','挑战评分档 S'))]
        for prompt, expected in (('挑战 S','c'),('赛季Ｓ１','a'),('S2','b')):
            self.assertEqual(rank(prompt,rows,None)[0].chunk_id, expected)

    def test_legacy_evidence_keeps_unknown_servers_and_ranks_split_names(self):
        from ournotes_bot.domain.knowledge import Applicability, EvidenceChunkV1
        from ournotes_bot.query.knowledge_retrieval import IndexRow, evidence_json, rank

        chunk = EvidenceChunkV1(
            "fixture", "a" * 64, 1, "a", "b" * 64, "SSR 50", (),
            Applicability("current", None, None, None, ""), "documented", (),
        )
        self.assertEqual(json.loads(evidence_json([chunk]))["documents"][0]["servers"], [])
        wrong_number = replace(chunk, chunk_id="b", text="SSR 10")
        metadata_only = replace(chunk, chunk_id="c", text="普通条目")
        rows = [
            IndexRow(metadata_only, "SSR 50 普通条目", ()),
            IndexRow(wrong_number, "SSR 10", ()), IndexRow(chunk, "SSR 50", ()),
        ]
        self.assertEqual(rank("SSR50", rows, None), (chunk, wrong_number, metadata_only))

    def test_scope_requires_canonical_calendar_dates(self):
        from ournotes_bot.domain.knowledge import KnowledgeError, KnowledgeScope

        self.assertEqual(KnowledgeScope(date="2024-02-29").date, "2024-02-29")
        for value in ("2024-2-29", "20240229", "2023-02-29", "2024-13-01"):
            with self.subTest(date=value), self.assertRaisesRegex(KnowledgeError, "scope_date"):
                KnowledgeScope(date=value)

    def test_history_requires_matching_version_or_complete_date_range(self):
        from ournotes_bot.domain.knowledge import Applicability, KnowledgeScope

        today = "2026-12-04"
        rule = Applicability("historical", "v1", "2026-01-01", "2026-01-31", "fixture")
        self.assertFalse(rule.matches(KnowledgeScope(), today))
        self.assertTrue(rule.matches(KnowledgeScope(version="v1"), today))
        self.assertFalse(rule.matches(KnowledgeScope(version="v2", date="2026-01-10"), today))
        for date, expected in (("2025-12-31", False), ("2026-01-01", True),
                               ("2026-01-31", True), ("2026-02-01", False)):
            with self.subTest(date=date):
                self.assertEqual(rule.matches(KnowledgeScope(date=date), today), expected)
        for missing in ("valid_from", "valid_to"):
            with self.subTest(missing=missing):
                incomplete = replace(rule, **{missing: None})
                self.assertFalse(incomplete.matches(KnowledgeScope(date="2026-01-10"), today))
                self.assertFalse(incomplete.matches(KnowledgeScope(date="2027-01-10"), today))
        self.assertFalse(replace(rule, game_version=None).matches(KnowledgeScope(version="v1"), today))

    def test_public_query_protects_labeled_short_values_and_opaque_ids_in_the_question(self):
        from ournotes_bot.application.chat_agent import public_search_query

        for label in ("PIN", "密码", "口令", "password", "secret", "token", "验证码"):
            material = (f"{label}：493",)
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "private_search_query"):
                public_search_query("公开公告 493", private_texts=material, public_question="493")
            self.assertEqual(public_search_query("公开公告", private_texts=material), "公开公告")
        material = ("碰头地点定在后门的小仓库，傍晚集合。",)
        with self.assertRaisesRegex(ValueError, "private_search_query"):
            public_search_query("音乐节消息 后门的小仓库，傍晚集合 碰头地点定在后门的小仓库", private_texts=material,
                                public_question="查音乐节公开日程")
        self.assertEqual(public_search_query("音乐节公开日程", private_texts=material), "音乐节公开日程")
        opaque = "identifier-for-fixture-567890"
        for public_question in ("", "请查 " + opaque):
            with self.subTest(question=public_question), self.assertRaisesRegex(ValueError, "private_search_query"):
                public_search_query(opaque, private_texts=("群内编号 " + opaque,), public_question=public_question)

    def test_web_source_title_preserves_64_characters_and_shortens_65(self):
        from ournotes_bot.application.chat_agent import append_web_sources

        for length in (64, 65):
            with self.subTest(length=length):
                title = "曲" * length
                expected = title if length == 64 else title[:63] + "…"
                output = append_web_sources("回答", [{"title": title, "url": "https://example.org/source"}])
                self.assertIn(f"[{expected}](https://example.org/source)", output)


class ChatCapabilityFileTests(unittest.TestCase):
    def test_schema_vision_and_proactive_proofs_require_matching_profile_and_fields(self):
        from types import SimpleNamespace
        from ournotes_bot.application.chat_capabilities import ChatCapabilities
        from ournotes_bot.domain.model_calls import ModelError

        snapshot = SimpleNamespace(profile=replace(native_profile(), provider="openai",
            wire_profile="openai-responses-v1"), fingerprint="a" * 64)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "capabilities.json"
            owner = ChatCapabilities(path)
            first = dict(schema="chat-capabilities/1", config_version=snapshot.profile.config_version,
                         fingerprint=snapshot.fingerprint, web_search=None)
            path.write_text(json.dumps(first), encoding="utf-8")
            self.assertIsNone(owner.vision(snapshot))
            vision = dict(max_image_tokens=128, detail="low", evidence_ref="fixture/vision")
            second = {**first, "schema": "chat-capabilities/2", "vision": vision}
            path.write_text(json.dumps(second), encoding="utf-8")
            self.assertEqual(owner.vision(snapshot).max_image_tokens, 128)
            self.assertFalse(owner.proactive(snapshot, "group"))
            proof = dict(groups=["group"], receive_evidence_ref="fixture/receive", send_evidence_ref="fixture/send")
            third = {**second, "schema": "chat-capabilities/3", "proactive": proof}
            path.write_text(json.dumps(third), encoding="utf-8")
            self.assertTrue(owner.proactive(snapshot, "group"))
            self.assertFalse(owner.proactive(snapshot, "different"))
            self.assertIsNone(owner.vision(SimpleNamespace(profile=snapshot.profile, fingerprint="b" * 64)))
            for missing in proof:
                with self.subTest(missing=missing), self.assertRaisesRegex(ModelError, "chat_capability_configuration"):
                    path.write_text(json.dumps({**third, "proactive": {k:v for k,v in proof.items() if k != missing}}),
                                    encoding="utf-8")
                    owner.proactive(snapshot, "group")


class ChatDeletionJournalTests(unittest.TestCase):
    setUp = test_continuation.ChatMemoryStoreTests.setUp
    begin = test_continuation.ChatMemoryStoreTests.begin
    message = test_continuation.ChatMemoryStoreTests.message

    def test_failed_journal_replace_preserves_readable_source_then_retry_deletes(self):
        self.begin()
        before = self.store.deletion_state()
        with patch("ournotes_bot.application.chat_store.os.replace", side_effect=OSError("fixture disk failure")):
            with self.assertRaisesRegex(OSError, "fixture disk failure"):
                self.store.delete_messages(self.scope, ["u1-message"])
        self.assertEqual(self.store.deletion_state(), before)
        self.assertEqual(self.store.read(self.scope, ["u1-message"])["messages"][0]["text"], self.message()["text"])
        self.store.delete_messages(self.scope, ["u1-message"])
        self.assertEqual(self.store.read(self.scope, ["u1-message"])["messages"], [])
        persisted = self.store.deletions_path.read_text(encoding="utf-8")
        self.assertNotIn(self.message()["text"], persisted)
        self.assertEqual(json.loads(persisted), self.store.deletion_state())

    def test_reopen_merges_database_sidecar_and_explicit_restore(self):
        from ournotes_bot.application.chat_store import ChatStore

        for mid in ("from-db", "from-file", "from-restore", "kept"):
            self.begin(mid, [self.message(mid, mid + " 原文")])
        self.store.delete_messages(self.scope, ["from-db"])
        state = self.store.deletion_state()
        sidecar = self.store.deletions_path
        template = state["messages"][0]
        later = {**template, "deleted_ms": template["deleted_ms"] + 1}
        sidecar.write_text(json.dumps({**state, "messages": [{**later, "message_id": "from-file"}]}), encoding="utf-8")
        self.store.close()
        self.store = ChatStore(self.path, "fixture\0app", clock=lambda: self.now[0],
            restore_state={**state, "messages": [later, {**later, "message_id": "from-restore"}]})
        merged = self.store.deletion_state()
        self.assertEqual([r["message_id"] for r in merged["messages"]], ["from-db", "from-file", "from-restore"])
        self.assertEqual(merged["messages"][0]["deleted_ms"], later["deleted_ms"])
        self.assertEqual(json.loads(sidecar.read_text(encoding="utf-8")), merged)
        self.assertEqual([row["message_id"] for row in self.store.recent(self.scope)], ["kept"])


class ProactiveOpportunityTests(unittest.TestCase):
    def setUp(self):
        from ournotes_bot.application.proactive_chat import ProactiveController, ProactivePolicy

        self.now = 0.0
        self.scope = ('instance', 'app', 'qq', 'group', 'g')
        self.policy = ProactivePolicy(True, 'group-service', 'approval', 6, 3, 1000, 0)
        self.controller = ProactiveController(clock=lambda: self.now)
        self.controller.configure(self.scope, self.policy)

    def observe(self, message_id):
        from ournotes_bot.domain.chat import ChatMessage

        self.assertTrue(self.controller.observe(self.scope, ChatMessage(message_id, 'author', '补充', int(self.now * 1000))))

    def candidate(self):
        return self.controller.candidate(self.scope, reserve_cost_micro=100)

    def test_lightweight_gap_ends_at_five_minutes_and_old_rows_do_not_return(self):
        from ournotes_bot.application.proactive_chat import ProactiveController
        from ournotes_bot.domain.chat import ChatMessage

        for at, expected in ((299.999, 42), (300.000, None)):
            with self.subTest(at=at):
                self.now = -1
                controller = ProactiveController(clock=lambda: self.now)
                controller.configure(self.scope, self.policy)
                controller.observe(self.scope, ChatMessage("old", "u", "老话题", 0))
                self.now = 0
                controller.mark_context_gap(self.scope, 42)
                self.now = 296
                controller.observe(self.scope, ChatMessage("new", "u", "新话题", 296000))
                self.now = at
                candidate = controller.candidate(self.scope, reserve_cost_micro=1, lightweight=True)
                self.assertEqual(candidate.context_gap_ms, expected)
                self.assertEqual([message.message_id for message in candidate.messages], ["new"])

    def test_service_identity_change_and_global_source_eviction_revoke_prepared_send(self):
        from ournotes_bot.application.proactive_chat import ProactiveController
        from ournotes_bot.domain.chat import ChatMessage

        for cause in ("identity", "eviction"):
            with self.subTest(cause=cause):
                now = 0
                controller = ProactiveController(clock=lambda: now, group_bytes=500, max_bytes=500)
                controller.configure(self.scope, self.policy)
                controller.observe(self.scope, ChatMessage("original", "a", "原" * 100, 0))
                now += 1.5
                draft = controller.candidate(self.scope, reserve_cost_micro=10)
                self.assertTrue(controller.decide(draft, "reply", actual_cost_micro=1))
                self.assertTrue(controller.can_send(draft))
                if cause == "identity":
                    controller.configure(self.scope, replace(self.policy, service_subject_id="new-subject"))
                else:
                    other = (*self.scope[:-1], "other")
                    controller.configure(other, self.policy)
                    controller.observe(other, ChatMessage("new", "b", "另" * 100, 1500))
                    self.assertEqual(controller.status(self.scope)["buffered_messages"], 0)
                self.assertFalse(controller.valid(draft))
                self.assertFalse(controller.can_send(draft))

    def test_controller_handles_observation_through_receipt_without_external_io(self):
        from ournotes_bot.domain.chat import ChatMessage

        with patch("socket.socket") as sockets, patch("sqlite3.connect") as database, patch("builtins.open") as files:
            self.observe("local-only")
            self.now += 1.5
            draft = self.candidate()
            self.assertTrue(self.controller.decide(draft, "reply", actual_cost_micro=1))
            self.assertTrue(self.controller.can_send(draft))
            self.assertTrue(self.controller.delivered(draft))
            other = (*self.scope[:-1], "other-group")
            self.controller.configure(other, self.policy)
            self.controller.observe(other, ChatMessage("new", "author", "别群的对话", 1500))
            self.now += 1.5
            candidate = self.controller.candidate(other, reserve_cost_micro=10)
            self.assertEqual([m.message_id for m in candidate.messages], ["new"])
            sockets.assert_not_called()
            database.assert_not_called()
            files.assert_not_called()

    def test_success_receipt_and_started_send_do_not_authorize_replacement(self):
        self.observe("first")
        self.now += 1.5
        first = self.candidate()
        self.assertTrue(self.controller.decide(first, "reply", actual_cost_micro=5))
        self.controller.mark_send_started(first)
        self.observe("second")
        self.now += 1.5
        self.assertIsNone(self.candidate())
        self.assertFalse(self.controller.can_send(first))
        self.assertTrue(self.controller.delivered(first))
        self.assertFalse(self.controller.can_send(first))
        self.assertFalse(self.controller.delivered(first))

    def test_nearby_echo_checks_six_messages_and_requires_a_visible_subject(self):
        from types import SimpleNamespace
        from ournotes_bot.application.chat_proactive_runtime import _echo_key, _recent_text_echo

        source = "这段鼓架垫薄橡胶就不响了"
        request = SimpleNamespace(message_id="current", body="鼓架垫薄橡胶还是会打滑")
        def item(mid, text):
            return dict(role="user", content=json.dumps(dict(message_id=mid, role="user", text=text)))
        def repeated(history):
            work = SimpleNamespace(request=request, participating_history=history)
            return _recent_text_echo(work, _echo_key(source + "！"))
        surrounding = [item(str(i), "插话") for i in range(4)]
        window = [item("old", source), *surrounding, item("current", request.body)]
        self.assertTrue(repeated(window))
        self.assertFalse(repeated([*window[:-1], item("extra", "插话"), window[-1]]))
        self.assertFalse(repeated([window[0], item("shift", "换个话题"), window[-1]]))
        request.body = "今天的天气很好"
        self.assertFalse(repeated(window))

    def test_pointed_background_keeps_only_contiguous_sources_younger_than_sixty_seconds(self):
        self.observe('old')
        self.now = 0.010
        self.observe('second')
        self.now = 0.020
        self.observe('third')

        def background(timestamp, ids):
            return [m.message_id for m in self.controller.addressed_background(self.scope, timestamp, source_ids=ids)]

        sources = ('old', 'second', 'third')
        self.assertEqual(background(60_009, sources), ['second', 'third'])
        self.assertEqual(background(60_010, sources), ['third'])
        self.assertEqual(background(60_019, sources), ['third'])
        self.assertEqual(background(60_020, sources), [])
        self.assertEqual(background(30, ('second', 'missing')), [])

    def test_candidate_waits_for_quiet_interval_and_freezes_its_source(self):
        from dataclasses import FrozenInstanceError

        self.observe('first')
        self.now = 1.499
        self.assertIsNone(self.candidate())
        self.now = 1.5
        first = self.candidate()
        self.assertEqual((first.created_at, first.expires_at, first.evaluation, first.deferred), (1.5, 61.5, 1, False))
        self.assertEqual(first.service_subject_id, 'group-service')
        with self.assertRaises(FrozenInstanceError):
            first.service_subject_id = 'replacement'
        self.assertIsNone(self.candidate())
        self.observe('second')
        self.assertEqual([(m.message_id, m.speaker_id) for m in first.messages], [('first', 'author')])
        self.assertFalse(self.controller.can_send(first))

    def test_replacement_keeps_deadline_three_evaluations_and_eight_tool_calls(self):
        from ournotes_bot.domain.chat import TurnBudget

        self.assertEqual((TurnBudget().model_calls, TurnBudget().tool_calls), (6, 8))
        self.observe('first')
        self.now = 1.5
        first = self.candidate()
        for _ in range(4):
            self.assertTrue(self.controller.take_tool(first, TurnBudget().tool_calls))
        self.controller.settle(first, actual_cost_micro=17)
        self.observe('second')
        self.now += 1.5
        second = self.candidate()
        self.assertEqual((second.opportunity_id, second.expires_at, second.reserved_cost_micro),
                         (first.opportunity_id, first.expires_at, 83))
        for _ in range(4):
            self.assertTrue(self.controller.take_tool(second, TurnBudget().tool_calls))
        self.assertFalse(self.controller.take_tool(second, TurnBudget().tool_calls))
        self.controller.settle(second, actual_cost_micro=10)
        self.observe('third')
        self.now += 1.5
        third = self.candidate()
        self.assertEqual((third.expires_at, third.reserved_cost_micro), (first.expires_at, 73))
        self.controller.settle(third, actual_cost_micro=5)
        self.observe('fourth')
        self.now += 1.5
        self.assertEqual(self.controller.start_delay(self.scope), 0)
        self.assertLess(self.now, first.expires_at)
        self.assertIsNone(self.candidate())

    def test_cancel_and_expiry_prevent_sending_a_prepared_reply(self):
        self.observe('one')
        self.now += 1.5
        first = self.candidate()
        self.assertTrue(self.controller.decide(first, 'reply', actual_cost_micro=1))
        self.assertTrue(self.controller.can_send(first))
        self.controller.cancel(self.scope)
        self.assertFalse(self.controller.valid(first))
        self.assertFalse(self.controller.can_send(first))
        self.observe('two')
        self.now += 1.5
        second = self.candidate()
        self.assertTrue(self.controller.decide(second, 'reply', actual_cost_micro=1))
        self.now = second.expires_at - .001
        self.assertTrue(self.controller.can_send(second))
        self.now = second.expires_at
        self.assertFalse(self.controller.can_send(second))


class PersistedUsageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "usage.sqlite3"
        self.now = 1800000000
        self.profile = native_profile()
        self.ledger = self.reopen()
        self.addCleanup(lambda: self.ledger.close())

    def reopen(self):
        return UsageLedger(self.path, "fixture", clock=lambda: self.now)

    def test_crash_recovery_uses_recorded_bounds_or_historical_supported_maxima(self):
        for mid in ("legacy", "current"):
            self.ledger.reserve(mid, mid, mid, mid, self.profile, 100)
            self.ledger.start(mid, self.profile)
        with self.ledger.db:
            self.ledger.db.execute("DELETE FROM attempt_bounds WHERE attempt='legacy'")
        self.ledger.close()
        self.now += 301
        self.ledger = self.reopen()
        for mid, hold in (("legacy", 65536 + 2 * 8192), ("current", 100 + 2 * self.profile.max_output_tokens)):
            row = self.ledger.get(mid)
            self.assertEqual((row["state"], row["billing_incomplete"], row["reserved"]), ("settled", 1, str(hold)))

    def test_reopen_adds_action_audit_without_changing_base_schema_or_ordinary_requests(self):
        self.ledger.reserve("text", "text", "u", "g", self.profile, 20)
        self.ledger.start("text", self.profile)
        self.ledger.settle("text", Usage(10, 0, 5, None, 15, "known"))
        self.ledger.reserve("web", "web", "u", "g", self.profile, 20, action_budget=(("web_search", 1, 10),))
        self.ledger.start("web", self.profile)
        db = self.ledger.db
        self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM expected_actions")], [("web", "web_search")])

        def base_snapshot():
            db = self.ledger.db
            schema = [(r["name"], r["type"]) for r in db.execute("PRAGMA table_info(attempts)")]
            return schema, dict(db.execute("SELECT * FROM meta")), self.ledger.get("text")

        before = base_snapshot()
        db.executescript("DROP TRIGGER detect_missing_action; DROP TABLE expected_actions; DROP TABLE unbounded_actions;")
        self.ledger.close()
        self.ledger = self.reopen()
        self.assertEqual(base_snapshot(), before)
        db = self.ledger.db
        self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM expected_actions")], [("web", "web_search")])
        with db:
            db.execute("DELETE FROM attempt_actions WHERE attempt='web'")
        self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM unbounded_actions")], [("web", "web_search", None)])
        self.assertEqual(self.ledger.get("web")["billing_incomplete"], 1)
        self.assertEqual(self.ledger.get("text")["billing_incomplete"], 0)

    def test_rollover_and_late_receipt_are_atomic_with_adjustment_records(self):
        from datetime import datetime, timedelta, timezone

        self.now = datetime(2026, 10, 27, 23, 59, 59, tzinfo=timezone(timedelta(hours=8))).timestamp()
        prior = self.now
        self.ledger.reserve("r", "a", "u", "g", self.profile, 20)
        self.now += 2
        db = self.ledger.db
        db.execute("""CREATE TRIGGER fail_start BEFORE UPDATE OF started ON attempts
                      BEGIN SELECT RAISE(ABORT, 'fixture start failed'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture start failed"):
            self.ledger.start("a", self.profile, admit_rollover=lambda *_: None)
        self.assertEqual((self.ledger.get("a")["state"], self.ledger.get("a")["created"]), ("reserved", prior))
        self.assertEqual(db.execute("SELECT count(*) FROM attempt_adjustments").fetchone()[0], 0)
        db.execute("DROP TRIGGER fail_start")
        self.ledger.start("a", self.profile, admit_rollover=lambda *_: None)
        changed = self.ledger.get("a")
        self.assertEqual((changed["day"], changed["created"]), (day(self.now), self.now))
        adjustment = db.execute("SELECT before, after FROM attempt_adjustments WHERE kind='billing_day'").fetchone()
        self.assertEqual(json.loads(adjustment["before"]), {"day": day(prior), "created": prior})
        self.assertEqual(json.loads(adjustment["after"]), {"day": day(self.now), "created": self.now})

        self.ledger.settle("a", Usage())
        before = self.ledger.get("a")
        db.execute("""CREATE TRIGGER fail_receipt BEFORE INSERT ON attempt_adjustments
                      BEGIN SELECT RAISE(ABORT, 'fixture receipt failed'); END""")
        usage = Usage(10, 0, 5, None, 15, "known")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture receipt failed"):
            self.ledger.settle("a", usage, evidence_ref="fixture/receipt")
        self.assertEqual(self.ledger.get("a"), before)
        db.execute("DROP TRIGGER fail_receipt")
        self.assertTrue(self.ledger.settle("a", usage, evidence_ref="fixture/receipt"))
        receipt = db.execute("SELECT after FROM attempt_adjustments WHERE evidence_ref='fixture/receipt'").fetchone()
        self.assertEqual(json.loads(receipt["after"])["charged"], self.ledger.get("a")["charged"])


class ExemptCostTests(unittest.TestCase):
    def test_exemption_config_keeps_attempts_attributed_and_rate_and_unknown_cost_limits_active(self):
        from ournotes_bot.config import Settings

        with patch.dict(os.environ, {"OURNOTES_AI_QUOTA_EXEMPT_SUBJECTS": "fixture-1, fixture-2,  "}):
            subjects = Settings.from_env().ai_quota_exempt_subjects
        self.assertEqual(subjects, ("fixture-1", "fixture-2"))
        with patch.dict(os.environ, {"OURNOTES_AI_QUOTA_EXEMPT_SUBJECTS": ""}):
            self.assertEqual(Settings.from_env().ai_quota_exempt_subjects, ())
        profile = replace(native_profile(), provider="openai", wire_profile="openai-responses-v1",
                          user_daily_limit=1, group_daily_limit=1, user_rate_requests=1)
        stamp = 1800000000
        with TemporaryDirectory() as folder, closing(UsageLedger(
            Path(folder) / "usage.sqlite3", "fixture", clock=lambda: stamp,
            primary_daily_usd="0", exempt_subjects=subjects,
        )) as ledger:
            user = ledger.key("user", subjects[0])
            group = ledger.key("group", "g")
            with self.assertRaisesRegex(ModelError, "primary_budget_exceeded"):
                ledger.reserve("regular", "regular", ledger.key("user", "regular"), group, profile, 100)
            ledger.reserve("web", "a", user, group, profile, 100, action_budget=(("web_search", 1, 10),))
            ledger.start("a", profile)
            ledger.settle("a", Usage(80, 0, 10, None, 90, "known"))
            row = ledger.get("a")
            self.assertEqual((row["user_key"], row["group_key"]), (user, group))
            self.assertGreater(Fraction(row["cost"]), 0)
            self.assertEqual(json.loads(row["usage"])["input_total"], 80)
            self.assertEqual(ledger.primary_spent(day(stamp)), 0)
            with self.assertRaisesRegex(ModelError, "model_rate_limited"):
                ledger.reserve("second", "second", user, group, profile, 100)
            stamp += profile.rate_window_seconds + 1
            with ledger.db:
                ledger.db.execute("DELETE FROM attempt_actions WHERE attempt='a'")
            self.assertEqual(ledger.get("a")["billing_incomplete"], 1)
            with self.assertRaisesRegex(ModelError, "usage_unavailable"):
                ledger.reserve("third", "third", user, group, profile, 100)
            with self.assertRaisesRegex(ModelError, "unknown_attempt"):
                ledger.get("third")

    def test_primary_cost_survives_groups_profile_versions_and_restart_while_deepseek_stays_separate(self):
        now = 1800000000
        primary = replace(native_profile(), provider="openai", wire_profile="openai-responses-v1")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "usd.sqlite3"
            with closing(UsageLedger(path, "fixture", clock=lambda: now)) as ledger:
                for attempt, group, profile in (("known", "a", primary),
                                                ("unknown", "b", replace(primary, config_version="v2")),
                                                ("paid-deepseek", "a", native_profile())):
                    ledger.reserve(attempt, attempt, attempt, group, profile, 100)
                    ledger.start(attempt, profile)
                    ledger.settle(attempt, Usage() if attempt == "unknown" else Usage(80, 0, 10, None, 90, "known"))
                ledger.reserve("flight", "flight", "flight", "c", primary, 100)
                ledger.start("flight", primary)
                known = Fraction(ledger.get("known")["cost"])
                unknown = Fraction(ledger.get("unknown")["reserved"])
                flight = Fraction(ledger.get("flight")["reserved"])
                self.assertGreater(min(known, unknown, flight, Fraction(ledger.get("paid-deepseek")["cost"])), 0)
                expected = known + (unknown + flight) * primary.price.reference_rate / 1_000_000
                self.assertEqual(ledger.primary_spent(day(now)), expected)
            with closing(UsageLedger(path, "fixture", clock=lambda: now)) as reopened:
                self.assertEqual(reopened.primary_spent(day(now)), expected)
                self.assertEqual(Fraction(reopened.costs()["primary_spent_and_reserved_micro"]), expected)
            cny = replace(native_profile(), price=replace(primary.price, currency="CNY"))
            with closing(UsageLedger(Path(folder) / "cny.sqlite3", "fixture", clock=lambda: now,
                                     primary_daily_usd="0")) as ledger:
                ledger.reserve("proactive", "cny", "service-subject", "a", cny, 100)
                ledger.start("cny", cny)
                ledger.settle("cny", Usage(80, 0, 10, None, 90, "known"))
                item, = ledger.costs()["items"]
                self.assertEqual((item["provider"], item["currency"]), ("deepseek", "CNY"))
                self.assertGreater(Fraction(item["cost"]), 0)
                self.assertEqual(ledger.primary_spent(day(now)), 0)
                self.assertGreater(ledger.spent(day(now), "a", group=True), 0)
                with self.assertRaisesRegex(ModelError, "primary_budget_currency"):
                    ledger.reserve("wrong", "wrong", "u", "b", replace(primary, price=cny.price), 100)

    def test_reopening_with_and_without_exemption_reprojects_old_costs(self):
        profile = replace(native_profile(), provider="openai", wire_profile="openai-responses-v1")
        stamp = 1800000000
        today = day(stamp)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "usage.sqlite3"

            def ledger(subjects=()):
                return closing(UsageLedger(path, "fixture", clock=lambda: stamp, exempt_subjects=subjects))

            with ledger() as original:
                who = original.key("user", "verified-fixture-subject")
                group = original.key("group", "same-group")
                original.reserve("named", "attempt", who, group, profile, 100)
                original.start("attempt", profile)
                original.settle("attempt", Usage(80, 0, 10, None, 90, "known"))
                saved = original.get("attempt")
                self.assertGreater(Fraction(saved["cost"]), 0)
            for subjects in (("verified-fixture-subject",), ()):
                with self.subTest(subjects=subjects), ledger(subjects) as current:
                    self.assertEqual(current.get("attempt"), saved)
                    self.assertEqual(current.spent(today, group, group=True),
                                     0 if subjects else Fraction(saved["charged"]))
                    self.assertEqual(current.primary_spent(today), 0 if subjects else Fraction(saved["cost"]))
                    self.assertEqual(current.primary_spent(today, include_exempt=True), Fraction(saved["cost"]))
                    projection = current.costs()
                    self.assertEqual(Fraction(projection["exempt_primary_spent_and_reserved_micro"]),
                                     Fraction(saved["cost"]) if subjects else 0)


class CalculatorEvaluatorTests(unittest.TestCase):
    def test_language_subset_result_extraction_and_json_normalization(self):
        from ournotes_bot.domain.calculator import run_calculation

        # Control flow, unpacking, closures, recursion, comprehensions, generators, f-strings.
        code = """
def make_adder(base, step=1):
    def add(x):
        return base + x * step
    return add

def fact_rec(n):
    return 1 if n <= 1 else n * fact_rec(n - 1)

add10 = make_adder(10, step=2)
a, *mid, b = [1, 2, 3, 4, 5]
counts = {"hit": 0}
for i in range(1, 6):
    if i == 3:
        continue
    if 0 < i < 10:
        counts["hit"] += i
else:
    loop_clean = True

k = 0
while k < 3:
    k += 1
    if k == 2:
        break
else:
    loop_clean = False

sq_sum = sum(x * x for x in range(1, 5))
evens = [x for x in range(6) if x % 2 == 0]
dcomp = {str(x): x * 2 for x in range(3)}
scomp = {x % 2 for x in range(4)}
del dcomp["0"]
pairs = sorted([(3, "c"), (1, "a"), (2, "b")], key=lambda p: p[0])
exact = Fraction(1, 3) + Fraction(1, 6)
dec = Decimal("0.1") + Decimal("0.2")
print(f"sum={sq_sum}, exact={exact}, pct={0.25:.1%}")
result = {
    "adder": add10(5),
    "fact5": fact_rec(5),
    "unpack": [a, mid, b],
    "hits": counts["hit"],
    "loop_clean": loop_clean,
    "sq_sum": sq_sum,
    "evens": evens,
    "dcomp": dcomp,
    "scomp": scomp,
    "first_pair": pairs[0],
    "float_clean": 0.1 + 0.2,
    "fraction": exact,
    "decimal": dec,
}
"""
        res = run_calculation(code)
        self.assertEqual(res.status, "ok", res.error)
        self.assertEqual(res.stdout, "sum=30, exact=1/2, pct=25.0%\n")
        self.assertEqual(res.result["adder"], 20)
        self.assertEqual(res.result["fact5"], 120)
        self.assertEqual(res.result["unpack"], [1, [2, 3, 4], 5])
        self.assertEqual(res.result["hits"], 12)
        self.assertTrue(res.result["loop_clean"])
        self.assertEqual(res.result["sq_sum"], 30)
        self.assertEqual(res.result["evens"], [0, 2, 4])
        self.assertEqual(res.result["dcomp"], {"1": 2, "2": 4})
        self.assertEqual(res.result["scomp"], [0, 1])
        self.assertEqual(res.result["first_pair"], [1, "a"])
        self.assertEqual(res.result["float_clean"], 0.3)
        self.assertEqual(res.result["fraction"], "1/2")
        self.assertEqual(res.result["decimal"], "0.3")
        payload = res.to_dict()
        self.assertEqual(payload["status"], "ok")
        self.assertIn("stdout", payload)
        # Strict JSON serialization (no NaN/Infinity/non-JSON types).
        roundtrip = json.loads(json.dumps(payload, allow_nan=False))
        self.assertEqual(roundtrip["result"]["float_clean"], 0.3)

        # Result extraction fallback order: last expression -> compact bindings -> None.
        self.assertEqual(run_calculation("x = 7\ny = 6\nx * y").result, 42)
        compact = run_calculation("big = list(range(500))\n_tmp = 9\nalpha = 3\nbeta = 4")
        self.assertEqual(compact.status, "ok")
        self.assertEqual(compact.result, {"alpha": 3, "beta": 4})
        self.assertNotIn("stdout", compact.to_dict())
        self.assertIsNone(run_calculation("pass").result)

    def test_whitelisted_methods_math_stats_and_probability_helpers(self):
        import math
        from ournotes_bot.domain.calculator import (
            at_least_one,
            binom_cdf,
            binom_pmf,
            discrete_convolve,
            mean,
            median,
            quantile,
            quantiles,
            run_calculation,
            stdev,
        )

        # Direct helper accuracy checks.
        self.assertAlmostEqual(mean([1, 2, 3, 4]), 2.5)
        self.assertAlmostEqual(median([10, 2, 8, 4]), 6.0)
        self.assertAlmostEqual(stdev([2, 4, 4, 4, 5, 5, 7, 9]), math.sqrt(32 / 7))
        self.assertAlmostEqual(quantile([10, 20, 30, 40], 0.5), 25.0)
        self.assertEqual(quantiles([10, 20, 30, 40], [0.0, 0.25, 0.5, 1.0]), [10.0, 17.5, 25.0, 40.0])
        self.assertAlmostEqual(binom_pmf(10, 3, 0.5), 120 / 1024, places=12)
        self.assertAlmostEqual(binom_cdf(10, 3, 0.5), (1 + 10 + 45 + 120) / 1024, places=12)
        # Large-n log-space & tail-recurrence accuracy (X ~ Bin(100_000, 0.01) => mode=1000).
        self.assertAlmostEqual(binom_cdf(100_000, 1000, 0.01), 0.50840947, places=6)
        self.assertAlmostEqual(
            binom_cdf(100_000, 999, 0.01) + binom_pmf(100_000, 1000, 0.01),
            binom_cdf(100_000, 1000, 0.01),
            places=8,
        )
        self.assertGreater(binom_pmf(100_000, 1000, 0.01), 0.01)
        # High-precision at_least_one without catastrophic cancellation for tiny p.
        self.assertAlmostEqual(at_least_one(10, 1e-9), 1e-8, places=15)
        self.assertEqual(at_least_one(0, 0.5), 0.0)
        self.assertEqual(at_least_one(5, 1.0), 1.0)
        # Exact convolution of two fair 6-sided dice (sequence and dict forms).
        die = {i: 1 / 6 for i in range(1, 7)}
        two_dice = discrete_convolve(die, die)
        self.assertAlmostEqual(two_dice[7], 6 / 36, places=12)
        self.assertAlmostEqual(sum(two_dice.values()), 1.0, places=12)
        coin_sum = discrete_convolve([0.5, 0.5], [0.5, 0.5])
        self.assertEqual(coin_sum, {0: 0.25, 1: 0.5, 2: 0.25})

        # Whitelisted built-in methods + math namespace + deterministic rng inside evaluator.
        code = """
xs = [3, 1, 2]
xs.append(4)
xs.extend([0])
popped = xs.pop()
xs.sort()
xs.reverse()
xs_copy = xs.copy()

d = {"a": 1}
d.update({"b": 2})
d.setdefault("c", 3)
got = d.get("b")
popped_d = d.pop("c")
d_keys = sorted(d.keys())

s = {1, 2}
s.add(3)
s.discard(2)
s_u = s.union({4})
s_i = s_u.intersection({1, 4})
s_diff = s_u.difference({1})

txt = "  Hello,World  ".strip().lower().replace(",", "-")
parts = txt.split("-")
joined = "_".join(parts)

r1 = rng(123)
r2 = rng(123)
draws1 = [r1.randint(1, 100), round(r1.uniform(0, 1), 6), r1.choice(["x", "y", "z"])]
draws2 = [r2.randint(1, 100), round(r2.uniform(0, 1), 6), r2.choice(["x", "y", "z"])]
deck = [1, 2, 3, 4]
r1.shuffle(deck)

result = {
    "xs": xs_copy,
    "popped": popped,
    "got": got,
    "popped_d": popped_d,
    "d_keys": d_keys,
    "s_i": s_i,
    "s_diff": s_diff,
    "joined": joined,
    "starts": joined.startswith("hello"),
    "ends": joined.endswith("world"),
    "rng_match": draws1 == draws2,
    "deck_sorted": sorted(deck),
    "math_ns": [math.ceil(1.2), math.floor(1.8), math.comb(10, 3), math.factorial(6), math.gcd(12, 18), math.lcm(4, 6)],
    "direct_math": [ceil(1.2), comb(10, 3), round(at_least_one(100, 0.01), 6)],
    "stats": [mean([1, 2, 3]), median([1, 2, 3]), round(binom_pmf(10, 2, 0.2), 6)],
    "conv_keys": sorted(discrete_convolve([0.5, 0.5], [0.5, 0.5]).keys()),
}
"""
        res = run_calculation(code)
        self.assertEqual(res.status, "ok", res.error)
        self.assertEqual(res.result["xs"], [4, 3, 2, 1])
        self.assertEqual(res.result["popped"], 0)
        self.assertEqual(res.result["got"], 2)
        self.assertEqual(res.result["popped_d"], 3)
        self.assertEqual(res.result["d_keys"], ["a", "b"])
        self.assertEqual(res.result["s_i"], [1, 4])
        self.assertEqual(res.result["s_diff"], [3, 4])
        self.assertEqual(res.result["joined"], "hello_world")
        self.assertTrue(res.result["starts"] and res.result["ends"] and res.result["rng_match"])
        self.assertEqual(res.result["deck_sorted"], [1, 2, 3, 4])
        self.assertEqual(res.result["math_ns"], [2, 1, 120, 720, 6, 12])
        self.assertEqual(res.result["direct_math"][:2], [2, 120])

        # Stdout truncation cap at 2000 chars.
        noisy = run_calculation("for i in range(400):\n    print('abcdefghij')\nresult = 1")
        self.assertEqual(noisy.status, "ok")
        self.assertEqual(noisy.result, 1)
        self.assertLessEqual(len(noisy.stdout), 2000)
        self.assertTrue(noisy.stdout.endswith("... [truncated]"))

    def test_sandbox_rejects_disallowed_syntax_escapes_and_resource_bombs(self):
        import ast
        from ournotes_bot.domain import calculator as calc_mod
        from ournotes_bot.domain.calculator import MAX_CODE_CHARS, run_calculation

        # Static contract: zero eval/exec/compile/__import__/getattr in domain/calculator.py.
        tree = ast.parse(Path(calc_mod.__file__).read_text(encoding="utf-8"))
        forbidden = {"eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr", "open"}
        found = [
            n.func.id for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in forbidden
        ]
        self.assertEqual(found, [])

        blocked_cases = [
            ("import", "import os"),
            ("from_import", "from math import sqrt"),
            ("class_def", "class A:\n    pass"),
            ("async_def", "async def f():\n    return 1"),
            ("yield", "def g():\n    yield 1"),
            ("with_stmt", "with x:\n    pass"),
            ("try_stmt", "try:\n    x = 1\nexcept:\n    pass"),
            ("raise_stmt", "raise ValueError('x')"),
            ("global_stmt", "def f():\n    global x\n    x = 1"),
            ("nonlocal_stmt", "def f():\n    x = 1\n    def g():\n        nonlocal x\n        x = 2"),
            ("decorator", "@abs\ndef f(x):\n    return x"),
            ("dunder_attr", "().__class__"),
            ("lambda_globals", "(lambda: 1).__globals__"),
            ("math_dunder", "math.__dict__"),
            ("disallowed_str_format", "'{} '.format(1)"),
            ("disallowed_int_method", "(10).bit_length()"),
            ("disallowed_rng_seed", "r = rng(1)\nr.seed(2)"),
            ("pow_bit_limit", "2 ** 256"),
            ("pow_builtin_limit", "pow(2, 256)"),
            ("lshift_bit_limit", "1 << 256"),
            ("list_mult_bomb", "[0] * (10 ** 9)"),
            ("str_mult_bomb", "'a' * (10 ** 9)"),
            ("range_bomb", "range(10 ** 9)"),
            ("format_width_bomb", "f'{1:1000000d}'"),
            ("factorial_limit", "factorial(1001)"),
            ("infinite_loop", "while True:\n    pass"),
            ("recursion_limit", "def f(n):\n    return f(n + 1)\nf(0)"),
            ("cyclic_result", "a = []\na.append(a)\nresult = a"),
            ("oversized_code", "x = 1\n" * (MAX_CODE_CHARS // 5)),
            ("oversized_result", "result = list(range(5000))"),
        ]
        for label, snippet in blocked_cases:
            with self.subTest(label=label):
                res = run_calculation(snippet, max_ops=5000, timeout_seconds=0.5, max_output_chars=1000)
                self.assertEqual(res.status, "calculation_error", f"{label} unexpectedly succeeded: {res}")
                self.assertTrue(res.error)
                self.assertEqual(res.to_dict()["status"], "calculation_error")

        # 2 ** 255 and 1 << 255 fit exactly in 256 bits and must succeed.
        ok_edge = run_calculation("2 ** 255")
        self.assertEqual(ok_edge.status, "ok", ok_edge.error)
        self.assertEqual(ok_edge.result, 2 ** 255)
        ok_shift = run_calculation("1 << 255")
        self.assertEqual(ok_shift.status, "ok", ok_shift.error)
        self.assertEqual(ok_shift.result, 1 << 255)


class GachaSimulatorTests(unittest.TestCase):
    def test_censored_completion_is_separate_from_capped_spend(self):
        from ournotes_bot.domain.calculator import simulate_gacha

        def run(rate, cap, free=0, copies=1):
            return simulate_gacha({
                "targets": [{"name": "A", "rate": rate, "copies": copies}],
                "strategy": "direct_only", "max_pulls": cap, "free_pulls": free,
                "trials": 10_000, "seed": 7, "stars_per_pull": 250,
            })

        impossible = run(0, 10, free=20)
        self.assertEqual(impossible["completion_rate"], 0)
        self.assertEqual(impossible["completed_trials"], 0)
        self.assertIsNone(impossible["total_pulls"]["mean"])
        self.assertIsNone(impossible["total_pulls"]["p95"])
        self.assertIsNone(impossible["paid_stars"]["p95"])
        self.assertEqual(impossible["spend_within_cap"], {
            "mean_total_pulls": 10, "mean_paid_pulls": 0, "mean_paid_stars": 0,
        })

        partial = run(.1, 10)
        self.assertAlmostEqual(partial["completion_rate"], 1 - .9 ** 10, delta=.02)
        self.assertIsNotNone(partial["total_pulls"]["p50"])
        self.assertIsNone(partial["total_pulls"]["p95"])
        self.assertLess(partial["spend_within_cap"]["mean_total_pulls"], 10)

        paid = run(.5, 4, free=1)
        self.assertEqual(paid["total_pulls"]["p90"], 4)
        self.assertEqual(paid["paid_pulls"]["p90"], 3)
        self.assertEqual(paid["paid_stars"]["p90"], 750)
        self.assertIsNone(paid["paid_pulls"]["p95"])

        free = run(.5, 5, free=5)
        self.assertEqual(free["total_pulls"]["p95"], 5)
        self.assertEqual(free["paid_stars"]["p95"], 0)
        self.assertIsNone(free["paid_stars"]["mean"])
        self.assertIsNone(free["paid_pulls"]["p99"])

        at_cap = run(1, 10, free=4, copies=10)
        self.assertEqual(at_cap["completed_trials"], at_cap["trials"])
        self.assertEqual(at_cap["total_pulls"]["p95"], 10)
        self.assertEqual(at_cap["paid_stars"]["p95"], 1500)

    def test_completion_stars_mean_matches_stopped_spend_when_every_trial_finishes(self):
        from ournotes_bot.domain.calculator import simulate_gacha

        for trials in (103, 107):
            with self.subTest(trials=trials):
                result = simulate_gacha({
                    "targets": [{"name": "A", "rate": .5}], "strategy": "direct_only",
                    "max_pulls": 100, "trials": trials, "seed": 7, "stars_per_pull": 250,
                })
                self.assertEqual(result["completed_trials"], trials)
                self.assertEqual(result["paid_stars"]["mean"], result["spend_within_cap"]["mean_paid_stars"])

    def test_completion_percentile_uses_integer_rank_across_all_trials(self):
        from ournotes_bot.domain.calculator import _completion_stats

        stats = _completion_stats([1] * 18 + [2], 20, full=True)
        self.assertEqual(stats["p90"], 1)
        self.assertEqual(stats["p95"], 2)
        self.assertIsNone(stats["p99"])
        self.assertIsNone(stats["mean"])

    def test_single_target_matches_analytical_geometric_guaranteed_and_pity_math(self):
        import math
        from ournotes_bot.domain.calculator import simulate_gacha

        # 1. Pure geometric distribution: mean = 1/p, P95 = ceil(log(0.05)/log(1-p)).
        p = 0.01
        geo = simulate_gacha({
            "targets": [{"name": "ssr", "rate": p, "copies": 1, "exchangeable": False}],
            "strategy": "direct_only",
            "trials": 20_000,
            "seed": 42,
            "max_pulls": 5000,
        })
        self.assertEqual(geo["capped_rate"], 0.0)
        self.assertNotIn("paid_stars", geo)
        self.assertAlmostEqual(geo["total_pulls"]["mean"], 1.0 / p, delta=2.5)
        expected_p95 = math.ceil(math.log(0.05) / math.log(1.0 - p))
        self.assertAlmostEqual(geo["total_pulls"]["p95"], expected_p95, delta=8.0)

        # Deterministic reproducibility with same seed.
        geo_repeat = simulate_gacha({
            "targets": [{"name": "ssr", "rate": p, "copies": 1, "exchangeable": False}],
            "strategy": "direct_only",
            "trials": 20_000,
            "seed": 42,
            "max_pulls": 5000,
        })
        self.assertEqual(geo, geo_repeat)

        # 2. 10th-slot boosted guaranteed rate vs analytical expectation.
        p1, p10 = 0.01, 0.10
        surv = 1.0
        exact_g_mean = 0.0
        for pull in range(1, 5001):
            exact_g_mean += surv
            surv *= 1.0 - (p10 if pull % 10 == 0 else p1)
        g_sim = simulate_gacha({
            "targets": [{"name": "ssr", "rate": p1, "guaranteed_rate": p10, "copies": 1, "exchangeable": False}],
            "guaranteed_every": 10,
            "strategy": "direct_only",
            "trials": 20_000,
            "seed": 42,
        })
        self.assertAlmostEqual(g_sim["total_pulls"]["mean"], exact_g_mean, delta=1.5)

        # guaranteed_every == 1 uses guaranteed_rate on every pull.
        g1 = simulate_gacha({
            "targets": [{"name": "ssr", "rate": 0.01, "guaranteed_rate": 1.0, "copies": 1, "exchangeable": False}],
            "guaranteed_every": 1,
            "trials": 100,
            "seed": 1,
        })
        self.assertEqual((g1["total_pulls"]["min"], g1["total_pulls"]["max"]), (1, 1))

        # 3. Free pulls + hard pity (exchange_cost=200): free_pulls_grant_points False vs True.
        for grant_pts, expected_max in ((False, 230), (True, 200)):
            with self.subTest(free_pulls_grant_points=grant_pts):
                exact_mean = sum((1.0 - 0.005) ** k for k in range(expected_max))
                sim = simulate_gacha({
                    "targets": [{"name": "up", "rate": 0.005, "copies": 1, "exchangeable": True}],
                    "free_pulls": 30,
                    "free_pulls_grant_points": grant_pts,
                    "points_per_pull": 1.0,
                    "exchange_cost": 200,
                    "stars_per_pull": 250,
                    "trials": 15_000,
                    "seed": 42,
                })
                self.assertEqual(sim["total_pulls"]["max"], expected_max)
                self.assertAlmostEqual(sim["total_pulls"]["mean"], exact_mean, delta=2.0)
                self.assertAlmostEqual(sim["paid_stars"]["mean"], sim["paid_pulls"]["mean"] * 250, delta=0.5)

        # Already-owned copies satisfy target in 0 pulls.
        done = simulate_gacha({
            "targets": [{"name": "up", "rate": 0.01, "copies": 5, "already_owned": 5}],
            "trials": 100,
            "seed": 1,
        })
        self.assertEqual((done["total_pulls"]["mean"], done["capped_rate"]), (0.0, 0.0))

    def test_case1_multi_target_strategy_ordering_sp_policies_and_speed(self):
        from ournotes_bot.domain.calculator import run_calculation, simulate_gacha

        case1 = {
            "targets": [
                {
                    "name": "up_char_1",
                    "rate": 0.0075,
                    "guaranteed_rate": 0.015,
                    "copies": 5,
                    "exchangeable": True,
                    "sp_exchangeable": True,
                    "fragment_cost_per_copy": 500,
                    "fragment_max_copies": 4,
                    "dupe_fragments": 100,
                },
                {
                    "name": "up_char_2",
                    "rate": 0.0075,
                    "guaranteed_rate": 0.015,
                    "copies": 5,
                    "exchangeable": True,
                    "sp_exchangeable": True,
                    "fragment_cost_per_copy": 500,
                    "fragment_max_copies": 4,
                    "dupe_fragments": 100,
                },
                {
                    "name": "up_snapshot",
                    "rate": 0.0075,
                    "guaranteed_rate": 0.015,
                    "copies": 5,
                    "exchangeable": True,
                    "sp_exchangeable": False,
                    "fragment_cost_per_copy": 0,
                    "fragment_max_copies": 0,
                    "dupe_fragments": 0,
                },
            ],
            "off_banner_ssr_rate": 0.0075,
            "guaranteed_off_banner_ssr_rate": 0.015,
            "off_banner_ssr_fragments": 100,
            "guaranteed_every": 10,
            "free_pulls": 30,
            "free_pulls_grant_points": False,
            "free_pulls_grant_sp": False,
            "points_per_pull": 1.0,
            "exchange_cost": 200,
            "sp_per_pull": 1.0,
            "sp_offers": [
                {"kind": "random_pool", "cost": 100, "pool": {"up_char_1": 1, "up_char_2": 1, "__off_banner__": 0.5}, "limit": 2},
                {"kind": "pick", "cost": 150, "targets": ["up_char_1", "up_char_2"], "limit": 2},
            ],
            "stars_per_pull": 250,
            "trials": 10_000,
            "seed": 42,
            "max_pulls": 5000,
        }

        opt = simulate_gacha({**case1, "strategy": "optimal_finish"})
        eag = simulate_gacha({**case1, "strategy": "eager_exchange"})
        no_fr = simulate_gacha({**case1, "strategy": "no_fragments"})
        no_sp = simulate_gacha({**case1, "strategy": "no_sp"})
        direct = simulate_gacha({**case1, "strategy": "direct_only"})
        end_sp = simulate_gacha({**case1, "strategy": "optimal_finish", "use_sp_policy": "end"})

        self.assertEqual(opt["capped_rate"], 0.0)
        # Optimal finish must strictly beat eager exchange on multi-target max-LB.
        self.assertLess(opt["total_pulls"]["mean"], eag["total_pulls"]["mean"])
        self.assertLessEqual(opt["total_pulls"]["mean"], no_fr["total_pulls"]["mean"])
        self.assertLessEqual(opt["total_pulls"]["mean"], no_sp["total_pulls"]["mean"])
        self.assertLess(no_fr["total_pulls"]["mean"], direct["total_pulls"]["mean"])
        self.assertLess(no_sp["total_pulls"]["mean"], direct["total_pulls"]["mean"])
        self.assertEqual(no_fr["avg_used"]["fragment_copies_bought"], 0.0)
        self.assertEqual(no_sp["avg_used"]["sp_offers_used"], 0.0)
        self.assertEqual(direct["avg_used"]["point_exchanges"], 0.0)
        self.assertGreater(end_sp["avg_used"]["sp_offers_used"], 0.0)

        # End-to-end through run_calculation completes well inside default 1.5s budget.
        res = run_calculation(f"result = simulate_gacha({case1!r})", timeout_seconds=1.5)
        self.assertEqual(res.status, "ok", res.error)
        self.assertEqual(res.result["total_pulls"]["mean"], opt["total_pulls"]["mean"])

        # Small max_pulls triggers accurate capped_rate > 0 and respects exchange_limit.
        capped = simulate_gacha({
            "targets": [{"name": "a", "rate": 0.001, "copies": 3, "exchangeable": True}],
            "exchange_cost": 50,
            "exchange_limit": 1,
            "trials": 500,
            "seed": 7,
            "max_pulls": 120,
        })
        self.assertGreater(capped["capped_rate"], 0.9)
        self.assertLessEqual(capped["avg_used"]["point_exchanges"], 1.0)

    def test_invalid_gacha_configs_fail_cleanly(self):
        from ournotes_bot.domain.calculator import CalculatorError, run_calculation, simulate_gacha

        bad_configs = [
            {},
            {"targets": []},
            {"targets": [{"name": "a", "rate": 0.6, "copies": 1}, {"name": "b", "rate": 0.5, "copies": 1}]},
            {"targets": [{"name": "a", "rate": 0.1, "copies": 1}, {"name": "a", "rate": 0.1, "copies": 1}]},
            {"targets": [{"name": "a", "rate": 0.1, "copies": 1}], "strategy": "unknown"},
            {"targets": [{"name": "a", "rate": 0.1, "copies": 1}], "trials": 50_001},
            {"targets": [{"name": "a", "rate": 0.1, "copies": 1}], "max_pulls": 5_001},
            {"targets": [{"name": "a", "rate": 0.1, "copies": 1}], "sp_offers": [{"kind": "pick", "cost": 50, "targets": ["missing"]}]},
        ]
        for bad in bad_configs:
            with self.subTest(bad=bad):
                with self.assertRaises(CalculatorError):
                    simulate_gacha(bad)
                res = run_calculation(f"simulate_gacha({bad!r})")
                self.assertEqual(res.status, "calculation_error")

    def test_sp_pick_prioritizes_unfunded_non_exchangeable_target_and_huge_decimal_guards(self):
        import time
        from ournotes_bot.domain.calculator import run_calculation, simulate_gacha

        # Regression #1: non-exchangeable target with frag_max >= rem but 0 frags must
        # still receive the SP pick so point exchange can finish the exchangeable target.
        res = simulate_gacha({
            "targets": [
                {
                    "name": "nonex",
                    "rate": 0.0,
                    "copies": 1,
                    "exchangeable": False,
                    "fragment_cost_per_copy": 100,
                    "fragment_max_copies": 1,
                },
                {
                    "name": "ex",
                    "rate": 0.0,
                    "copies": 1,
                    "exchangeable": True,
                },
            ],
            "points_per_pull": 1.0,
            "exchange_cost": 10,
            "sp_per_pull": 1.0,
            "sp_offers": [
                {"kind": "pick", "cost": 10, "targets": ["nonex", "ex"], "limit": 1},
            ],
            "max_pulls": 50,
            "trials": 50,
            "seed": 1,
        })
        self.assertEqual(res["total_pulls"]["mean"], 10.0)
        self.assertEqual(res["capped_rate"], 0.0)

        # Regression #2/#3: huge Decimal/Fraction conversions fail fast instead of stalling
        # or raising unhandled ValueError in str().
        for expr in (
            'int(Decimal("1e1000000"))',
            'Fraction(Decimal("1e1000000"))',
            'Fraction("1e1000000")',
            'Decimal("1e1000000")',
            'Fraction(10**3900, 3)',
        ):
            with self.subTest(expr=expr):
                t0 = time.monotonic()
                out = run_calculation(f"result = {expr}", timeout_seconds=0.5)
                self.assertEqual(out.status, "calculation_error")
                self.assertLess(time.monotonic() - t0, 0.5)

        tiny = run_calculation('result = int(Decimal("1e-1000000"))', timeout_seconds=0.5)
        self.assertEqual((tiny.status, tiny.result), ("ok", 0))
