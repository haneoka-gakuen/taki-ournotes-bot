"""Member detail contracts with synthetic art and facts; no live services."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from PIL import Image, ImageDraw

from ournotes_bot.data import Card, Skill, SupportCard
from ournotes_bot.domain.info_catalog import CardRef, GachaInfo, GachaPrize
from ournotes_bot.rendering.card_visuals import detail
from ournotes_bot.rendering.member_detail_visuals import render, _time
from ournotes_bot.rendering.member_list_visuals import _frame
from ournotes_bot.visuals import _background


class MemberDetailVisualTests(unittest.TestCase):
    def setUp(self):
        self.card = Card(60, 60, "测试标题", "测试角色", "测试乐队", 4, 3, 1, 2, 3,
                         "2026-01-01T00:00:00+00:00", "", "full", "thumbnail",
                         skills=tuple(Skill(kind, "技能名字", "完整技能条件与数值132%和18%。末尾")
                                      for kind in ("leaderSkill", "liveSkill", "gekisouSkill")),
                         catalog={"stats_level1": [10, 20, 30], "detail_stale": True})

    def test_member_detail_skips_preview_events_before_reading_bonus_values(self):
        from ournotes_bot.application.member_facts import _event, relates

        # An upcoming public event can expose target-only effects, even for
        # cards unrelated to the requested member.
        preview = {'__contentPreview': True, 'effects': [{'targets': {}}]}
        raw = {'_resourceTypeConstraint': 2, '_memberCardId': 1, '_characterId': 0,
               '_bandId': 0, '_cardType': 0, '_tagId': 0, '_eventBonusType': 0,
               **{f'_rank{rank}EffectValue': 100 * rank for rank in range(1, 6)}}
        event = {'title': ['公开活动'], 'eventType': 1, 'startAt': [1000000], 'endAt': [2000000],
                 'effects': [{'raw': raw}], 'rewards': []}
        card = {'type': 'permanent', 'cardType': 1, 'characterId': 1}
        doc = {'events': {'1': event, '10': preview}, 'cards': {'1': card}}
        snapshot = {'documents': {'jp': doc, 'intl': {'events': {}}}, 'identities': {'jp': {'server': 'jp'}}}
        catalog = SimpleNamespace(source_snapshot=snapshot, gachas=())

        def details(key):
            links = [{'kind': '相关活动', 'id': k} for k in ('10', '1')] if key == '1' else []
            member = replace(self.card, id=int(key), catalog={'server': 'jp', 'relations': links})
            return relates(member, 1, catalog, lambda name, _: name, 'zh')

        with patch('ournotes_bot.application.member_facts.event_banner_path', return_value='banner') as banner:
            self.assertEqual(details('2')['events'], [])
            result = details('1')['events']
            self.assertEqual([row['id'] for row in result], [1])
            self.assertEqual(result[0]['cardBonuses']['rows'][0]['values'], [1, 2, 3, 4, 5])
            self.assertEqual(banner.call_count, 1)
            doc['events']['10'] = dict(event, __contentPreview=False)
            self.assertEqual([row['id'] for row in details('1')['events']], [1, 10])
            doc['events']['10'] = {'effects': [{'targets': {}}]}
            with self.assertRaises(KeyError):
                _event('10', 1, 1, doc, {}, 'zh', {'server': 'jp'})
            with self.assertLogs('ournotes_bot.application.member_facts', 'WARNING') as log:
                self.assertEqual([row['id'] for row in details('1')['events']], [1])
            self.assertIn('card=1 event=10 error=KeyError', log.output[0])

    def test_member_detail_only_loads_related_banners_and_keeps_other_pools(self):
        from ournotes_bot.application.member_facts import relates

        ref = CardRef(2, 60)
        reward = GachaPrize(ref, 4, None)
        pool = GachaInfo(1, '精选', {}, featured_cards=(ref,))
        ticket = GachaInfo(3, '限定券', {}, prizes=(reward,), limited_member_ticket=True)
        pools = (ticket, replace(pool, id=2), pool, replace(ticket, id=4, limited_member_ticket=False))
        doc = {'gacha': {str(k): {'title': [str(k)], 'image': str(k)} for k in (1, 2, 3)}}
        snapshot = {'documents': {'jp': doc, 'intl': {'gacha': {}}}, 'identities': {'jp': {'server': 'jp'}}}
        catalog = SimpleNamespace(source_snapshot=snapshot, gachas=pools)
        member = replace(self.card, catalog={'server': 'jp', 'acquisition': 'limited', 'relations': []})

        def asset(name, path):
            if path == '2':
                raise OSError('unavailable')
            return name

        with self.assertLogs('ournotes_bot.application.member_facts', 'WARNING') as log:
            result = relates(member, 1, catalog, asset, 'zh')
        self.assertEqual([r['id'] for r in result['gachas']], [1, 3])
        self.assertEqual(len(log.output), 1)
        self.assertIn('card=60 gacha=2 error=OSError', log.output[0])

    def test_full_art_corners_survive_containment_and_frame(self):
        art = Image.new("RGBA", (400, 800), "red")
        d = ImageDraw.Draw(art)
        d.rectangle((200, 0, 399, 399), fill="green")
        d.rectangle((0, 400, 199, 799), fill="blue")
        d.rectangle((200, 400, 399, 799), fill="yellow")
        from ournotes_bot.rendering.card_visuals import _paste
        with patch("ournotes_bot.visuals._asset", side_effect=lambda url, size, **kw: art if url == "full" else None) as asset, \
             patch("ournotes_bot.rendering.member_detail_visuals._paste", wraps=_paste) as paste, \
             patch("ournotes_bot.visuals._bytes", side_effect=lambda image: image):
            picture = render(self.card)
        asset.assert_any_call("full", (1520, 2040), contain=True)
        self.assertFalse(any(call.args[0] == "thumbnail" for call in asset.call_args_list))
        x, y, width, height = paste.call_args.args[2]
        self.assertEqual(width / height, art.width / art.height)
        for px, py in ((10, 10), (390, 10), (10, 790), (390, 790)):
            self.assertEqual(picture.getpixel((2*x + px, 2*y + py)), art.getpixel((px, py))[:3])

    def test_complete_skills_state_and_missing_values(self):
        texts = []
        original = ImageDraw.ImageDraw.text
        def capture(draw, xy, value, **kwargs):
            texts.append(value)
            return original(draw, xy, value, **kwargs)
        with patch("ournotes_bot.visuals._asset", return_value=None), patch.object(ImageDraw.ImageDraw, "text", capture):
            render(self.card)
        joined = "".join(texts)
        self.assertEqual(joined.count("完整技能条件与数值132%和18%。末尾"), 3)
        for value in ("队长技能", "演出技能", "激奏技能", "Lv.1 / Rank 1 / 觉醒0次", "综合力  60"):
            self.assertIn(value, joined)
        self.assertNotIn("上次有效缓存", joined)
        texts.clear()
        with patch("ournotes_bot.visuals._asset", return_value=None), patch.object(ImageDraw.ImageDraw, "text", capture):
            render(replace(self.card, catalog={"stats_level1": [float("nan"), 2, 3]}, skills=()))
        self.assertNotIn("综合力", "".join(texts))
        self.assertEqual("".join(texts).count("详情未获取"), 3)
        self.assertIn("培养数值：—", "".join(texts))
        self.assertNotIn("不代表无技能", "".join(texts))

    def test_resizing_shared_frame_preserves_rarity_colors_and_leaves_interior(self):
        for rarity in (2, 3, 4, 20):
            image, draw = _background(500, 500, 2)
            center = image.getpixel((400, 400))
            _frame(image, draw, 20, 20, rarity, 400, 440)
            self.assertEqual(image.getpixel((400, 400)), center)
            upper, lower = image.getpixel((44, 150)), image.getpixel((44, 650))
            if rarity in (4, 20):
                self.assertNotEqual(upper, lower)
            else:
                self.assertEqual(upper, lower)

    def test_snap_keeps_its_existing_renderer_and_time_requires_zone(self):
        support = SupportCard(1, "SNAP", "角色", (), 4, 1, 1, 1, 1, "", "", "", catalog={})
        with patch("ournotes_bot.visuals._asset", return_value=None), \
             patch("ournotes_bot.rendering.member_detail_visuals.render", side_effect=AssertionError("member only")):
            self.assertTrue(detail(support))
        self.assertEqual(_time("2026-01-01T00:00:00Z"), "2026-01-01 09:00（日本时间）")
        self.assertEqual(_time("2026-01-01T00:00:00"), "时间未确认")


if __name__ == "__main__":
    unittest.main()
