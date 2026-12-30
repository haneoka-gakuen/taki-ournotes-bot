"""Ranking report identity rows keep the song-rank presentation and fixed numeric rails."""
from unittest import TestCase
from unittest.mock import Mock, patch

from ournotes_bot.domain.player_watch import Entry
from ournotes_bot.domain.ranking_insights import Block, Occupant, clock
from ournotes_bot.domain.watch_activity import Measurement
from ournotes_bot.domain.watch_records import Board, Period, Standing, WatchAnswer
from ournotes_bot.rendering.player_watch import build_watch
from ournotes_bot.rendering.night_board import Sheet
from ournotes_bot.rendering.ranking_identity import identity_layout, record_fields
from ournotes_bot.rendering.ranking_insights import draw, layout


NOW = 1798081200000


def person(position, name, *, rank=None, stamp=NOW):
    return Occupant(f'1100000{position:04}', Entry(position, rank or position, position*10000, name), stamp)


def draw_calls(blocks, *, observed=NOW):
    target = Mock()
    draw(target, layout(blocks), 0, art=Mock(), region='jp', unit='AP', observed=observed)
    return target


class RankingVisualRailsTests(TestCase):
    def test_identity_uses_canonical_song_labels_and_missing_portrait_slot(self):
        row = dict(name='星灯', profileId='11000000001', playerLevel=12, totalPower=0,
                   favorite={'id': 93})
        self.assertEqual(record_fields(row), ('星灯', 'ID 11000000001', ('等级 12', '综合力 0')))
        self.assertGreater(identity_layout(row, 910, size=52)[1], 0)
        labels = [line[0] for line in identity_layout(row, 910, size=52, separate_uid=True)[4]]
        self.assertEqual(labels, ['星灯', 'ID 11000000001', '等级 12  综合力 0'])

    def test_player_speed_metrics_keep_same_right_edges_for_long_values_and_missing(self):
        p1 = person(1, '星灯')
        p2 = person(2, '长名字需要换行测试', rank=1)
        block = Block('近一小时', ('位置', '昵称', '当前 AP', '净增 AP', '时速 AP/h'),
                      (('T1', p1.entry.name, '10,000', '+1', '0'),
                       ('T2', p2.entry.name, '20,000', '+123,456', '—')), players=((p1,), (p2,)))
        target = draw_calls((block,))
        labels = [call.args for call in target.text.call_args_list]
        left = next(c[0] for c in labels if c[2] == '+1')
        right = next(c[0] for c in labels if c[2] == '0')
        self.assertEqual(left, next(c[0] for c in labels if c[2] == '+123,456'))
        self.assertEqual(right, next(c[0] for c in labels if c[2] == '—'))
        self.assertEqual([c.args[2:4] for c in target.place.call_args_list], [(1, 1), (2, 1)])
        self.assertNotIn(clock(NOW, 'jp', '%m/%d %H:%M'), [c[2] for c in labels])

    def test_tied_position_is_never_replaced_by_non_podium_badge(self):
        # Pretend actual rank art succeeds; the report must still display T5.
        p = person(5, '并列玩家', rank=4)
        block = Block('近一小时', ('位置', '昵称', '当前 AP', '净增 AP'),
                      (('T5', p.entry.name, '50,000', '+12'),), players=((p,),))
        podium = person(3, '前三并列', rank=2)
        block = Block(block.title, block.columns, block.rows + (('T3', podium.entry.name, '30,000', '+4'),),
                      players=(block.players[0], (podium,)))
        sections = layout((block,))
        canvas = Sheet(sum(s[-1] for s in sections), width=1680)
        try:
            with patch.object(canvas, 'mark', return_value=True) as mark, patch.object(
                    canvas, 'text', wraps=canvas.text) as text:
                draw(canvas, sections, 0, art=Mock(), region='jp', unit='AP', observed=NOW)
                self.assertEqual([c.args[0] for c in mark.call_args_list],
                                 ['arena-rank/assets/ImageRanking2ng.png'])
                labels = [call.args[2] for call in text.call_args_list]
                self.assertIn('T5', labels)
                self.assertIn('并列 4', labels)
                self.assertIn('T3', labels)
        finally:
            canvas.image.close()

    def test_fixed_league_matrix_precedes_profiles_and_duplicate_times_are_omitted(self):
        p1 = person(1, '甲')
        p2 = person(2, '乙', stamp=NOW-60_000)
        p3 = person(3, '丙', stamp=NOW-120_000)
        rates = Block('档线时速 AP/h', ('乐队', 'T1', 'T2'),
                      (('MyGO', '+15', '0'), ('Ave Mujica', '—', '+12')),
                      players=((p1,), (p2, p3)))
        stamps = Block('各团观测', ('乐队', '末次观测'),
                       (('MyGO', clock(NOW, 'jp', '%m/%d %H:%M:%S')),
                        ('Ave Mujica', clock(NOW-60_000, 'jp', '%m/%d %H:%M:%S'))))
        target = draw_calls((rates, stamps))
        calls = target.mock_calls
        rate = next(i for i, c in enumerate(calls) if c[0] == 'paragraph' and ('+12',) in c.args)
        first_avatar = next(i for i, c in enumerate(calls) if c[0] == 'place')
        self.assertLess(rate, first_avatar)
        rendered = [c.args[2] for c in target.text.call_args_list]
        self.assertNotIn(clock(NOW, 'jp', '%m/%d %H:%M'), rendered)
        self.assertNotIn(clock(NOW-60_000, 'jp', '%m/%d %H:%M'), rendered)
        self.assertIn(clock(NOW-120_000, 'jp', '%m/%d %H:%M'), rendered)

    def test_rest_filter_without_threshold_preserves_metric_name_and_date(self):
        period = Period(10, '测试期', NOW-500_000, NOW+60_000)
        row = Standing(Board('累计 PT'), '11000000001', NOW, Entry(1, 1, 100, '星灯'),
                       measurement=Measurement(metrics=(('未变时段', '0'), ('累计时长', '0:00:00'))))
        for filter_label, expected in [('12月24日', ('未变时段', '0 段')),
                                       ('12月24日　PT 持平超过 25 分钟', ('PT 持平超过 25 分钟', '0 段'))]:
            answer = WatchAnswer('jp', True, 'rest', period=period, sections=(row,),
                                 filter_label=filter_label, points=True)
            sheet = build_watch(answer, catalogs=({}, {}), assets={}, load=None, thumbnails={})
            self.assertEqual(sheet.model['sections'][0]['metrics'][0], expected)
            self.assertIn('12月24日', sheet.model['filter'])
