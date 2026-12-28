"""Synthetic skill forms: complete authored readings, not unreleased card data."""
from dataclasses import replace
import re
import unittest
from unittest.mock import patch

from PIL import ImageDraw

from ournotes_bot.data import Card, Skill
from ournotes_bot.rendering.card_detail_layout import render as render_pillow

from ournotes_bot.domain.skill_facts import SkillFact
from ournotes_bot.rendering.member_html.skills import (
    contextual_clauses, gekisou_duration, original_effects, sections, signed_text,
)
from ournotes_bot.rendering.member_html.sheet import make
from ournotes_bot.rendering.support_detail_html import _detail_rows


def skill_sheet_model(band):
    """Self-contained model: no design-gallery or release-archive dependencies."""
    names = ("MyGO!!!!!", "Ave Mujica", "梦限大MewType", "millsage", "一家Dumb Rock!")
    stats = [dict(label=label, initial=100, max=200, color=color)
             for label, color in zip(("表演", "技巧", "形象"), ("#FF8899", "#77BBDD", "#FFDD88"))]
    keys = ("performance", "technique", "visual")
    growth = dict(maxLevel=2, trainingStage=2, awakeningStage=2,
                  trainingBonus=60, awakeningBonus=60, total=720,
                  trainingRateBp=1000, awakeningRateBp=1000,
                  stats=[dict(key=key, initial=100, base=200, trainingBonus=20,
                              awakeningBonus=20, full=240) for key in keys])
    return dict(id=900+band, characterId=(band-1)*5+1, bandId=band,
                title="测试卡", jpTitle="テストカード", character="测试角色",
                band=names[band-1], bandColor="#3388BB", category="常驻",
                maxLevel=2, stats=stats, cultivation=growth,
                levelCurve={key: [100, 200] for key in keys},
                portrait="portrait-test.png", frame="frame-test.png", rarityIcon="rarity-test.png",
                attributeIcon="attr-test.png", attributeName="测试属性", rarityLabel="SSR",
                logo="wordmark-test.png", emblem="band-test.png",
                relations=dict(events=[], gachas=[]), skills=[
                    dict(role=role, kind=kind, name=role+"测试", icon="icon_skill_test.png",
                         skillId=ident, clauses=[])
                    for ident, (role, kind) in enumerate((
                        ("队长", "leader"), ("演出", "live"), ("激奏", "gekisou")), 1)])


class MemberSkillDetailsTests(unittest.TestCase):
    def setUp(self):
        self.leader = [f'每编入1名除自身外的测试团成员，\n全体成员的全部能力值提升{a}%\n(最高{b}%) 并且翡翠成员的全部能力值提升{c}%'
                       for a, b, c in zip(('2.1','3.2','4.3','5.4','6.5'), ('8.4','13.0','17.2','21.6','26.0'), ('1.0','1.0','1.0','1.0','1.0'))]
        self.live = [f'[简单]3.0秒内得分提升{i}.0%\n仅由「测试团」成员编队时，得分提升{i+20}.0%' for i in range(10, 15)]
        effect = 'JUST获得量提升2\n队伍中仅编入「测试团」成员时，JUST获得量提升4'
        self.rush = [f'JUST激奏开始后{i}秒内，{effect}' for i in range(1, 5)] + ['JUST激奏期间，'+effect]

    def test_teammate_cap_and_color_effect_do_not_share_a_row(self):
        first, cap, extra = contextual_clauses(self.leader, 'leader')
        self.assertEqual(first['values'], ['2.1%','3.2%','4.3%','5.4%','6.5%'])
        self.assertEqual(cap['values'], ['8.4%','13.0%','17.2%','21.6%','26.0%'])
        self.assertEqual(cap['condition'], '最高')
        self.assertEqual(extra['values'], [])
        self.assertIn('翡翠成员的全部能力值提升1.0%', extra['condition'])
        changing = [t.replace('1.0%', f'{level}.0%') for level,t in enumerate(self.leader, 1)]
        self.assertEqual(contextual_clauses(changing, 'leader')[-1]['values'], [f'{i}.0%' for i in range(1, 6)])
        inconsistent = list(self.leader); inconsistent[2] = inconsistent[2].replace('翡翠', '紫苑')
        self.assertIsNone(contextual_clauses(inconsistent, 'leader'))

    def test_decimal_is_not_split_across_a_line(self):
        self.assertIn('<span class="keep">1.25%</span>', signed_text('得分提升1.25%'))
        self.assertIn('<span class="keep">3.5秒</span>', signed_text('3.5秒内'))
        self.assertIn('<br>', signed_text('条件\n效果'))

    def test_normal_and_pure_band_live_are_separate(self):
        normal, pure = contextual_clauses(self.live, 'live')
        self.assertEqual(normal['rowLabel'], '通常'); self.assertEqual(pure['rowLabel'], '纯团')
        self.assertEqual(normal['values'][-1], '14.0%'); self.assertEqual(pure['values'][-1], '34.0%')
        self.assertIn('仅由「测试团」成员编队时', pure['condition'])
        self.assertIsNone(contextual_clauses([*self.live[:-1],self.live[-1]+'且不可叠加'], 'live'))

    def test_rush_window_matches_comma_or_newline_and_retains_conditions(self):
        result=gekisou_duration(self.rush)
        self.assertEqual(result['values'], ['1秒','2秒','3秒','4秒','全程'])
        self.assertEqual(result['effect'], self.rush[-1].split('，',1)[1])
        self.assertEqual(gekisou_duration([t.replace('内，','内\n').replace('期间，','期间\n') for t in self.rush]),result)
        different=list(self.rush);different[-1]=different[-1].replace('提升4','提升7')
        self.assertIsNone(gekisou_duration(different))

    def test_fallback_no_diagnostic_label_no_empty_tier_cells(self):
        markup=original_effects({'groups':sections(self.rush)})
        self.assertNotIn('原文',markup);self.assertNotIn('<mark',markup)
        self.assertIn('Lv.1–4',markup);self.assertIn('Lv.5',markup)
        self.assertNotRegex(markup, r'class="level"[^>]*></span>')
        self.assertIn('JUST获得量提升4',markup)
        self.assertIn('<br>队伍中仅编入',markup)
        whole=original_effects({'groups':sections([f'单独效果{i}%' for i in range(1,6)])})
        self.assertNotIn('source-level',whole)

    def test_all_five_themes_share_new_contextual_rows(self):
        for band in range(1, 6):
            with self.subTest(theme=band):
                model=skill_sheet_model(band)
                for skill, source in zip(model['skills'],(self.leader,self.live,self.rush)):
                    skill['sourceTexts']=source;skill['clauses']=[];skill.pop('annotation',None)
                sheet=make(model)
                markup=sheet['markup']
                visible=re.sub(r'<[^>]+>','',markup)
                self.assertNotIn('原文',visible)
                self.assertNotIn('<mark class="source-reading">',markup)
                for value in ('3.2%', '13.0%', '翡翠成员的全部能力值提升1.0%', '34.0%', '全程'):
                    # Ave's later JS uses duration facts; the Python markup is
                    # also independently required not to lose a contextual row.
                    if value == '全程' and model['bandId'] == 2:
                        self.assertEqual(sheet['articles'][2]['duration']['values'][-1],value)
                    else:
                        self.assertIn(value,visible)
                self.assertNotRegex(markup, r'class="level"[^>]*></span>')
                self.assertIn('data-level="5"', markup)
                if model['bandId']==2:
                    self.assertTrue(sheet['articles'][0]['contextual'])
                    self.assertTrue(sheet['articles'][1]['contextual'])
                    # Old renderer JS ignores contextual, rebuilding from groups.
                    for source,article in zip((self.leader,self.live),sheet['articles']):
                        self.assertTrue(article['groups'])
                        first=1
                        for group in article['groups']:
                            for level in range(first,group['sample']+1):
                                reconstructed='\n'.join(p['before']+(p['values'][level-1] if p['values'] else p['reading'])+p['after'] for p in group['parts'])
                                self.assertEqual(reconstructed,source[level-1])
                            first=group['sample']+1
                        self.assertEqual(first,6)

    def test_mew_partial_group_is_safe_with_older_filter_js(self):
        model=skill_sheet_model(3)
        skill=model['skills'][1]
        texts=['普通得分提升11%','普通得分提升12%','普通得分提升13%',
               '特定条件得分提升14%','特定条件得分提升15%']
        skill.update(sourceTexts=texts,clauses=[])
        model['skills']=[skill]
        markup=make(model)['markup']
        self.assertEqual(markup.count('class="source-group"'),5)
        self.assertNotIn('class="sequence"',markup)
        for level,text in enumerate(texts,1):
            self.assertIn(f'Lv.{level}',markup)
            self.assertIn(text,markup)

    def test_pillow_actual_paint_retains_contextual_readings(self):
        source=(self.leader,self.live,self.rush)
        skills=tuple(Skill(kind, title, text[-1]) for kind,title,text in zip(
            ('leaderSkill','liveSkill','gekisouSkill'), ('队长测试','演出测试','激奏测试'), source))
        card=Card(900,900,'测试卡','测试角色','测试团',4,1,100,100,100,'','','','',
                  skills=skills,catalog={'skill_levels':[[{'zh':t} for t in texts] for texts in source]})
        painted=[]
        original=ImageDraw.ImageDraw.text

        def capture(draw,xy,value,*args,**kwargs):
            painted.append(str(value))
            return original(draw,xy,value,*args,**kwargs)

        with patch.object(ImageDraw.ImageDraw,'text',capture):
            render_pillow(card,load=lambda *args,**kwargs:None)
        for value in ('每名队友','叠加上限','3.2%','13.0%','通常','纯团',
                      '10.0%','30.0%','14.0%','34.0%','持续时间',
                      '1秒','2秒','3秒','4秒','全程'):
            self.assertIn(value,painted)
        joined=''.join(painted)
        self.assertIn('翡翠成员的全部能力值提升1.0%',joined)
        self.assertIn('队伍中仅编入「测试团」成员时',joined)
        self.assertNotIn('3.25%',joined)
        self.assertNotIn('原文',joined)

    def test_pillow_unknown_team_stack_wording_never_divides_the_cap(self):
        descriptions=[t.replace('并且','此外') for t in self.leader]
        self.assertIsNone(contextual_clauses(descriptions,'leader'))
        levels=tuple(SkillFact('leaderSkill',900,'全能力值提升',cap,cap+1,
                              stats=('All',), targets=(('同团',1),),teammate_limit=4)
                     for cap in (8.4,13.0,17.2,21.6,26.0))
        card=Card(901,901,'测试卡','测试角色','测试团',4,1,100,100,100,'','','','',
                  skills=(Skill('leaderSkill','队长测试',descriptions[-1]),),
                  catalog={'skill_levels':[[{'zh':t} for t in descriptions]],
                           'skill_evidence':[{'kind':'leaderSkill','id':900,'fact':levels[-1]}],
                           'conditional_skill_levels':{'leaderSkill':levels}})
        painted=[]
        original=ImageDraw.ImageDraw.text

        def capture(draw,xy,value,*args,**kwargs):
            painted.append(str(value))
            return original(draw,xy,value,*args,**kwargs)

        with patch.object(ImageDraw.ImageDraw,'text',capture):
            render_pillow(card,load=lambda *args,**kwargs:None)
        self.assertIn('3.2%',painted)
        self.assertIn('13.0%',painted)
        self.assertNotIn('3.25%',''.join(painted))

    def test_support_song_band_uses_verified_readings_not_card_band(self):
        fact=SkillFact('supportSkill', 900, '延长', 5, 8, unit='秒', targets=(('歌曲', 2),),band_id=2)
        levels=tuple(replace(fact,base=i,maximum=i+3) for i in range(1,6))
        meta={'conditional_skill_levels':{'supportSkill':levels}}
        text=[f'演出技能延长{i}秒，若为「测试团」歌曲延长{i+3}秒' for i in range(1,6)]
        rows=_detail_rows(meta, {'fact':fact},text,[1])
        self.assertEqual([r['label'] for r in rows],['其他曲','指定曲'])
        self.assertEqual(rows[-1]['values'],[f'{i}秒' for i in range(4,9)])
        self.assertIsNone(_detail_rows({}, {'fact':fact},text,[1]))


if __name__=='__main__':
    unittest.main()
