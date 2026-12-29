"""Shared card milestones, activity rewards, stickers and limited exchange."""
import logging

from ..domain.activity_guide import (
    IMMERSIVE_HOME, ITEM, MEMBER, STAMP, SUPPORT, event_special_rewards,
    event_special_rewards_pending, guide_achievements, limited_shop,
)
from ..domain.activity_infographic import ITEM_LABELS, exchange_summary, source_name
from ..domain.attributes import ATTRIBUTE_NAMES
from .guide_canvas import GOLD, LEFT, MINT, PANEL, RIGHT, STRIPE, WIDTH
from .haneoka_theme import font, prepared_render_assets
from .song_art import NIGHT, SOFT, TEXT, fit, wash

logger = logging.getLogger(__name__)

_BANDS = ('MyGO!!!!!', 'Ave Mujica', '梦限大MewType', 'millsage', '一家Dumb Rock!')
_ITEMS = {**ITEM_LABELS, 1: '星钻', 33: '希望棱晶', 57: 'SR 成员兑换券', 2000002: '常规招募券',
          **{n: band+' 棱晶' for n, band in enumerate(_BANDS, 28)},
          **{7+group*3+size: f'{ATTRIBUTE_NAMES[group+1]}碎片（{label}）'
             for group in range(5) for size, label in enumerate('小中大')}}
_PRIORITY = (2000002, 36, 23, 22, 33, 27, 26, *range(28, 33), 24, 25, 3, *range(21, 6, -1), 5, 6)


def _label(item):
    kind, key = item['resourceType'], item['resourceId']
    if kind == STAMP:
        return '活动表情'
    if kind in (MEMBER, SUPPORT):
        return ('成员卡' if kind == MEMBER else '留影卡') + f' #{key}'
    if kind == ITEM and key in _ITEMS:
        return _ITEMS[key]
    return source_name(item['name']) or f'#{key}'


def _amount(value):
    if value < 10000:
        return f'{value:,}'
    return f'{value / 10000:,.4f}'.rstrip('0').rstrip('.')+'万'


def _milestones(c, cards):
    if not cards:
        return
    count = max(len(levels) for _, levels, _ in cards)
    for start in range(0, count, 5):
        width = 700/min(5, count-start)
        centers = [round(340+(i+.5)*width) for i in range(min(5, count-start))]
        c.reserve(60)
        for i, x in enumerate(centers, start+1):
            c.text(x, c.y+27, f'{i} 张', 30, MINT if i == count else SOFT, False, 'center')
        c.y += 58
        c.rule()
        for item, levels, source in cards:
            if start >= len(levels):
                continue
            member = item['resourceType'] == MEMBER
            h = 148 if member else 105
            c.reserve(h)
            cy = c.y+h//2
            wash(c, (LEFT, c.y+1, WIDTH, h-2), ('#28304c' if member else '#312745', NIGHT))
            if len(levels) <= start+5:
                c.box((RIGHT-round(width), c.y+1, RIGHT, c.y+h-1), PANEL, 0)
            w, height = (86, 116) if member else (134, 75)
            c.draw_card(item, 117-w//2, cy-height//2, w, height, f"#{item['resourceId']}")
            if source == 'exchange':
                c.text(206, cy, '消耗', 32, TEXT, True)
                c.art(c.data.event['eventItem']['image'], 277, cy-18, 36, 36, fallback='徽章')
            elif source == 'campaign':
                c.text(206, cy-22, '新年任务', 32, TEXT, True)
                c.text(206, cy+22, '累计完成', 32, TEXT, True)
            else:
                c.text(206, cy, '累计 PT', 32, TEXT, True)
            for i, (x, amount) in enumerate(zip(centers, levels[start:start+5]), start+1):
                value = f'{amount} 项' if source == 'campaign' else _amount(amount)
                fit(c, x, cy, value, width-7, 38, MINT if i == len(levels) else TEXT, True, 'center')
            c.y += h
            c.rule()


def _thresholds(c, rows):
    if not rows:
        return
    rows.sort(key=lambda entry: (entry[0]['resourceType'] != ITEM or entry[0]['resourceId'] != 1, entry[2][-1]))
    star = rows[0][0]['resourceType'] == ITEM and rows[0][0]['resourceId'] == 1
    c.reserve(105)
    c.text(48, c.y+50, '奖励领齐门槛（PT）', 34, TEXT, True)
    if star:
        item, total, levels = rows.pop(0)
        c.art(item.get('image'), 562, c.y+16, 71, 71)
        c.text(648, c.y+50, _label(item), 33, TEXT)
        fit(c, 730, c.y+50, '×'+_amount(total), 130, 32, MINT, True)
        fit(c, 1026, c.y+50, _amount(levels[-1]), 161, 39, TEXT, True, 'right')
    c.y += 105
    c.rule()
    for start in range(0, len(rows), 2):
        c.reserve(106)
        for col, (item, total, levels) in enumerate(rows[start:start+2]):
            x = LEFT+512*col
            if start%4 == 0:
                c.box((x, c.y+1, x+487, c.y+104), PANEL, 0)
            c.art(item.get('image'), x+4, c.y+13, 80, 80)
            fit(c, x+94, c.y+(32 if total > 1 else 52), _label(item), 252, 32, TEXT, True)
            if total > 1:
                fit(c, x+94, c.y+75, '×'+_amount(total), 170, 32, MINT, True)
            threshold = _amount(levels[-1])
            fit(c, x+473, c.y+53, threshold, 122, 37, TEXT, True, 'right')
        c.y += 106
    c.rule()


def _ticket(c, ticket):
    c.reserve(170)
    wash(c, (LEFT, c.y, WIDTH, 170), (STRIPE, NIGHT))
    c.art(ticket.image, LEFT+5, c.y+40, 102, 88)
    first, last = ticket.levels
    count = last-first+1+len(ticket.scores)
    c.text(162, c.y+38, f'活动招募券 ×{count}', 34, TEXT, True)
    fit(c, 450, c.y+38, f'卡池 #{ticket.pool}', 186, 30, '#a4e1ff', True)
    fit(c, 1032, c.y+38, '用券至 '+c.stamp(ticket.until), 412, 30, SOFT, align='right')
    c.text(162, c.y+87, f'试炼 Lv.{first}–{last}', 30, SOFT)
    c.text(1032, c.y+87, '每级 1 张', 30, TEXT, align='right')
    values = '、'.join(f'{n/10000:g}' for n in ticket.scores)
    fit(c, 162, c.y+133, f'三曲总分　{values} 万', 658, 30, SOFT)
    c.text(1032, c.y+133, '每档 1 张', 30, TEXT, align='right')
    c.y += 170


def rewards(c):
    event = c.data.event
    awards, loops = guide_achievements(event)
    cards, rows = [], []
    for item, total, levels in awards:
        kind, key = item['resourceType'], item['resourceId']
        if kind in (MEMBER, SUPPORT):
            cards.append((item, levels, 'pt'))
        elif kind in (STAMP, IMMERSIVE_HOME) or (kind == ITEM and (key in (1, 57) or 22 <= key <= 33)):
            rows.append((item, total, levels))
    if c.data.exchange:
        shop = limited_shop(c.data.exchange, event)
        for target in shop.support_targets:
            card = next(row['reward'] for row in c.data.exchange['products']
                        if row['reward']['resourceType'] == SUPPORT and row['reward']['resourceId'] == target.reward.id)
            cards.append((card, target.thresholds, 'exchange'))
    campaign = getattr(c.data.extras, 'campaign', None)
    if campaign:
        member = c.data.master['members'][str(campaign.member)]
        card = dict(member, resourceType=MEMBER, resourceId=campaign.member)
        cards.append((card, tuple(day.completed for day in campaign.days), 'campaign'))
    ticket = c.data.extras.ticket
    if cards or rows or ticket:
        c.section('活动奖励')
        _milestones(c, cards)
        _thresholds(c, rows)
        if ticket:
            _ticket(c, ticket)
    return awards, loops



def _global_target(points):
    whole, fraction = divmod(points, 100000000)
    if not fraction:
        return f'{whole:,} 亿' if whole else '0'
    if whole and fraction % 10000000 == 0:
        return f'{whole:,}.{fraction//10000000} 亿'
    return _amount(points)


def _global_summary(c, rows):
    minimum = c.data.event.get('globalRewardMinimumPoints')
    if type(minimum) is int and minimum > 0:
        c.section('全服累计 PT', until=536)
        fit(c, RIGHT, c.y-42, f'个人达到 {minimum:,} PT 后可领', 465, 34, MINT, True, 'right')
    else:
        c.section('全服累计 PT')
    totals = {}
    for _, item in rows:
        if item.resource_type != ITEM or item.id not in (1, 2000002):
            return
        totals[item.id] = totals.get(item.id, 0)+item.count
    if len(totals) == 2 and not event_special_rewards_pending(c.data.event, region=c.region.code):
        c.reserve(78)
        c.text(LEFT+16, c.y+36, '全服达标合计', 33, TEXT, True)
        c.text(548, c.y+36, f'星钻 ×{totals[1]:,}', 36, MINT, True, 'right')
        c.text(RIGHT-16, c.y+36, f'常规招募券 ×{totals[2000002]:,}', 36, MINT, True, 'right')
        c.y += 78


def _ranking_summary(c, ranking):
    boards = ranking.songs+2
    c.section('排名奖励', until=500)
    fit(c, RIGHT, c.y-42, f'{boards} 个榜单　{ranking.stickers} 款贴纸', 520, 38, MINT, True, 'right')
    c.reserve(140)
    c.text(LEFT+16, c.y+31, f'{ranking.songs} 个单曲榜各取最高分', 33, TEXT, True)
    c.text(RIGHT-16, c.y+31, f'综合榜取 {ranking.songs} 曲最高分之和', 33, TEXT, True, 'right')
    if ranking.cutoff:
        c.text(LEFT+16, c.y+97, f'各榜前 {ranking.cutoff:,} 名按最终名次领 1 张', 33, SOFT)
        c.text(RIGHT-16, c.y+97, f'最多 {boards} 张', 35, MINT, True, 'right')
        c.y += 66
    c.y += 74


def _prism_rewards(c, tiers):
    if not tiers:
        return
    c.section('单曲榜棱晶', until=530)
    c.text(RIGHT, c.y-42, '每首歌分别结算', 33, SOFT, align='right')
    half = (len(tiers)+1)//2
    c.reserve(76+half*68)
    for start, x in ((0, LEFT), (half, LEFT+512)):
        if start >= len(tiers):
            break
        c.text(x+14, c.y+31, '名次', 32, SOFT)
        c.text(x+309, c.y+31, '希望', 32, SOFT, align='right')
        c.text(x+473, c.y+31, '对应乐队', 32, SOFT, align='right')
        for i, (first, last, hope, band) in enumerate(tiers[start:start+half]):
            y = c.y+70+i*68
            if not i%2:
                c.box((x, y, x+487, y+66), PANEL, 0)
            label = f'{first:,}' if first == last else f'{first:,}–{last:,}'
            fit(c, x+14, y+34, label, 228, 32, TEXT, True)
            c.text(x+309, y+34, str(hope), 34, MINT, True, 'right')
            c.text(x+473, y+34, str(band), 34, TEXT, True, 'right')
    c.y += 76+half*68
    c.rule()


def special_rewards(c):
    try:
        global_rows, rank_rows = event_special_rewards(c.data.event, region=c.region.code)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        logger.warning('Activity special rewards pending type=%s', type(exc).__name__)
        return
    if global_rows:
        _global_summary(c, global_rows)
        for i in range(0, len(global_rows), 2):
            c.reserve(98)
            for j, (points, item) in enumerate(global_rows[i:i+2]):
                x = LEFT+512*j
                if i % 4 == 0:
                    c.box((x, c.y, x+487, c.y+96), PANEL, 0)
                fit(c, x+20, c.y+49, _global_target(points), 190, 38, TEXT, True)
                c.art(item.image, x+223, c.y+16, 66, 66)
                label = _ITEMS.get(item.id, item.name)
                fit(c, x+302, c.y+28, label, 171, 32, SOFT)
                fit(c, x+302, c.y+70, f'×{item.count:,}', 171, 37, MINT, True)
            c.y += 98
        c.rule()
    ranking = getattr(getattr(c.data, 'extras', None), 'ranking', None)
    if ranking:
        _ranking_summary(c, ranking)
    if rank_rows:
        c.section('个人累计 PT 榜贴纸' if ranking else '活动 PT 排名贴纸')
        for i in range(0, len(rank_rows), 4):
            rows = rank_rows[i:i+4]
            width = WIDTH/len(rows)
            urls = [c.data.image(item['image']) if item.get('image') else '' for _, _, item in rows]
            with prepared_render_assets([(url, (160, 160)) for url in urls if url], c.load) as assets:
                arts = [assets[url, (160, 160)] if url else None for url in urls]
                height = 220 if any(art is not None for art in arts) else 90
                c.reserve(height)
                for j, ((first, last, _), art) in enumerate(zip(rows, arts)):
                    cx = round(LEFT+width*(j+.5))
                    if art is not None:
                        c.paste(art, cx-80, c.y+5, 160, 160, contain=True)
                    else:
                        c.text(cx, c.y+(85 if height == 220 else 25), '暂无', 32, SOFT, align='center')
                    label = f'{first:,}' if first == last else f'{first:,}–{last:,}'
                    fit(c, cx, c.y+height-29, label, width-15, 32, TEXT, True, 'center')
                c.y += height
        c.rule()


def stickers(c, tracks):
    extra = c.data.extras
    if not (extra.ranks or extra.stickers or extra.pass_stickers):
        return
    c.y += 16
    single = len(extra.pass_stickers) == 1
    if extra.ranks or extra.stickers or single:
        c.section('综合榜和单曲榜贴纸' if extra.ranking else '奖励贴纸', until=684 if single else RIGHT)
    if single:
        c.reserve(8)
        c.text(927, c.y-43, '高级任务通行证', 31, TEXT, align='right')
        c.art(extra.pass_stickers[0][1], 947, c.y-88, 86, 86, fallback='—')
    c.y += 9
    for start in range(0, len(extra.stickers), 4):
        section = extra.stickers[start:start+4]
        c.reserve(250)
        width = WIDTH / (len(section)+.54)
        for col, (title, path) in enumerate(section):
            cx = round(LEFT+width*(col+.5+(.27 if col == len(section)-1 else 0)))
            c.art(path, cx-99, c.y+6, 198, 198, fallback='补图中')
            fit(c, cx, c.y+224, title, (1.52 if col == len(section)-1 else .97)*width, 34, TEXT, True, 'center')
        c.y += 250
    ranks = sorted({rank for _, rank in extra.ranks})
    for start in range(0, len(ranks), 8):
        columns = ranks[start:start+8]
        centers = [round(148+(i+.5)*892/len(columns)) for i in range(len(columns))]
        c.reserve(69)
        for cx, rank in zip(centers, columns):
            value = f'第 {rank}' if rank <= 3 else f'T{rank}'
            color = {1: GOLD, 2: '#c5cbea', 3: '#ffc4a5'}.get(rank, TEXT)
            fit(c, cx, c.y+36, value, 108, 30, color, True, 'center')
        c.y += 66
        for index, track in enumerate((None, *tracks)):
            ident = track.id if track else 0
            if not any((ident, rank) in extra.ranks for rank in columns):
                continue
            c.reserve(120)
            if not index%2:
                c.box((LEFT, c.y, RIGHT, c.y+118), PANEL, 0)
            if track:
                c.art(track.image, 52, c.y+18, 84, 84, fallback=f'#{ident}')
            else:
                c.text(94, c.y+60, '综合', 33, TEXT, True, 'center')
            for cx, rank in zip(centers, columns):
                c.art(extra.ranks.get((ident, rank)), cx-51, c.y+9, 102, 102, fallback='—')
            c.y += 120
            c.rule()
    if len(extra.pass_stickers) > 1:
        c.section('高级任务通行证贴纸')
        for start in range(0, len(extra.pass_stickers), 3):
            row = extra.pass_stickers[start:start+3]
            height = 240 if any(band for band, _ in row) else 184
            c.reserve(height)
            for i, (band, path) in enumerate(row):
                cx = round(LEFT+(i+.5)*WIDTH/len(row))
                c.art(path, cx-89, c.y+3, 178, 178, fallback='—')
                if band:
                    c.text(cx, c.y+207, _BANDS[band-1], 34, TEXT, True, 'center')
            c.y += height
            c.rule()
    if extra.ranking:
        _prism_rewards(c, extra.ranking.prisms)


def _mission_tickets(c, ticket):
    c.section('活动任务', until=448)
    total = sum(n for _, n in ticket.goals)
    c.art(ticket.image, 527, c.y-83, 92, 82)
    c.text(RIGHT, c.y-43, f'道具招募券共 {total} 张', 37, MINT, True, 'right')
    c.reserve(338)
    c.text(LEFT+16, c.y+32, f'卡池 #{ticket.pool_id}　各项每次 1 张', 34, TEXT, True)
    c.text(RIGHT-16, c.y+32, '用券至 '+c.stamp(ticket.expires), 33, TEXT, True, 'right')
    c.y += 74
    for i, (label, count) in enumerate(ticket.goals):
        x, y = LEFT+(i%2)*512, c.y+(i//2)*70
        if not (i//2)%2:
            c.box((x, y, x+487, y+68), PANEL, 0)
        c.text(x+14, y+34, label, 31, SOFT)
        c.text(x+471, y+34, f'最多 {count} 张', 34, TEXT, True, 'right')
    c.y += 224
    c.rule()


def _campaign(c, campaign):
    c.section('新年特别任务', until=488)
    c.text(RIGHT, c.y-42, '截止 '+c.stamp(campaign.closes), 33, SOFT, align='right')
    c.reserve(672)
    c.text(LEFT+16, c.y+32, f'分 {len(campaign.days)} 天解锁，每天 9 项', 34, TEXT, True)
    label = f'SR {campaign.character}  #{campaign.member}　每档 1 张'
    fit(c, RIGHT-16, c.y+32, label, 600, 34, MINT, True, 'right')
    c.y += 78
    for x, label in ((LEFT+16, '解锁时间'), (366, '指定乐队'), (732, '累计登录'), (895, '累计完成')):
        c.text(x, c.y+30, label, 31, SOFT)
    c.y += 64
    for i, day in enumerate(campaign.days):
        if not i%2:
            c.box((LEFT, c.y, RIGHT, c.y+67), PANEL, 0)
        # The campaign crosses the calendar year. Use the same month/day
        # format on both sides of midnight, in the requested game region.
        stamp = c.date(day.unlock)[5:16].replace('-', '/')
        c.text(LEFT+16, c.y+34, stamp, 34, TEXT, True)
        c.text(366, c.y+34, _BANDS[day.band-1], 32, TEXT, True)
        c.text(793, c.y+34, f'{i+1} 天', 33, TEXT, True, 'center')
        c.text(958, c.y+34, f'{day.completed} 项', 34, MINT, True, 'center')
        c.y += 69
    c.text(LEFT+16, c.y+44, f'通关指定乐队歌曲 1 至 {campaign.clears} 次，每次达成 1 项', 33, TEXT)
    c.text(LEFT+16, c.y+101, f'多人演出只编入该团成员，得分评级达到 {campaign.grade} 或以上', 33, TEXT)
    c.y += 151
    c.rule()


def missions(c):
    extra = c.data.extras
    if extra.mission_tickets:
        _mission_tickets(c, extra.mission_tickets)
    if extra.campaign:
        _campaign(c, extra.campaign)
    if extra.starter:
        c.section('起跑冲刺任务')
        c.reserve(155)
        for i, (goal, item, count) in enumerate(extra.starter):
            cx = (163, 426, 798)[i]
            c.text(cx, c.y+31, f'演出 {goal} 次', 32, SOFT, align='center')
            name = '常规招募券' if item == 2000002 else '开服纪念 SSR 成员必得券'
            c.text(cx, c.y+93, f'{name} ×{count}', 33, TEXT, True, 'center')
        c.y += 144
        c.rule()


def _exchange_order(row):
    item, _, _ = row
    if item['resourceType'] == SUPPORT:
        return -1
    key = item['resourceId']
    return _PRIORITY.index(key) if key in _PRIORITY else len(_PRIORITY)


def shop(c, awards, loops):
    rows = sorted(exchange_summary(c.data.exchange), key=_exchange_order)
    if not rows:
        return
    c.section('徽章兑换')
    currency = c.data.event['eventItem']
    image, key = currency['image'], currency['resourceId']
    for loop in loops:
        if loop.reward.resource_type != ITEM or loop.reward.id != key:
            continue
        total = sum(n for item, n, levels in awards if item['resourceType'] == ITEM
                    and item['resourceId'] == key and levels[-1] <= loop.first_pt-loop.interval_pt)
        c.reserve(70)
        wash(c, (LEFT, c.y, WIDTH, 69), ('#303557', STRIPE))
        for i, (tag, points, count) in enumerate((('累计', loop.first_pt-loop.interval_pt, total),
                                                   ('之后每', loop.interval_pt, loop.reward.count))):
            x = LEFT+500*i
            fit(c, x+297, c.y+35, tag+' '+_amount(points)+' PT →', 283, 32, TEXT, align='right')
            c.art(image, x+312, c.y+15, 40, 40, fallback='徽章')
            fit(c, x+365, c.y+35, _amount(count), 128, 34, MINT, True)
        c.y += 70
    c.y += 3
    for start in range(0, len(rows)+1, 3):
        c.reserve(107)
        for col in range(3):
            i = start+col
            x = LEFT+338*col
            if i == len(rows):
                c.box((x, c.y, x+323, c.y+106), '#2e3551', 0)
                c.text(x+162, c.y+30, '限购合计', 31, TEXT, True, 'center')
                c.art(image, x+62, c.y+53, 39, 39, fallback='徽章')
                fit(c, x+110, c.y+75, _amount(sum(row[2] for row in rows)), 200, 37, MINT, True)
                break
            if i%2:
                c.box((x, c.y, x+323, c.y+106), PANEL, 0)
            item, quantity, price = rows[i]
            c.art(item.get('image'), x+4, c.y+19, 68, 68)
            fit(c, x+79, c.y+29, _label(item), 242, 31, TEXT, True)
            fit(c, x+79, c.y+76, '×'+_amount(quantity), 99, 29, MINT, True)
            c.art(image, x+184, c.y+60, 32, 32, fallback='徽章')
            fit(c, x+220, c.y+76, _amount(price), 100, 30, TEXT, True)
        c.y += 107
    c.rule()
