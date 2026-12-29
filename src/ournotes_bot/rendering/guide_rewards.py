"""Shared card milestones, activity rewards, stickers and limited exchange."""
import logging

from ..domain.activity_guide import (
    IMMERSIVE_HOME, ITEM, MEMBER, STAMP, STICKER, SUPPORT, event_special_rewards,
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
                label = '新年任务' if c.data.event.get('id') == '10' else '特别任务'
                c.text(206, cy-22, label, 32, TEXT, True)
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


def _collectibles(c, rows):
    stamps, scenes = {}, []
    for item, total, levels in rows:
        if item['resourceType'] == STAMP:
            stamps.setdefault(levels[-1], []).append(item)
        elif item['resourceType'] == IMMERSIVE_HOME:
            scenes.append((levels[-1], item))
    for goal, items in stamps.items():
        for start in range(0, len(items), 5):
            group = items[start:start+5]
            c.reserve(145)
            c.text(LEFT+10, c.y+72, '活动表情', 35, TEXT, True)
            for n, item in enumerate(group):
                cx = round(222+597*(n+.5)/len(group))
                c.art(item['image'], cx-59, c.y+9, 118, 126)
            c.text(RIGHT-10, c.y+72, _amount(goal)+' PT', 36, MINT, True, 'right')
            c.y += 145
            c.rule()
    if scenes:
        scenes.sort(key=lambda row: row[0])
        c.section('沉浸式背景', until=650)
        c.text(RIGHT, c.y-42, _amount(scenes[-1][0])+' PT 集齐', 36, MINT, True, 'right')
        for start in range(0, len(scenes), 3):
            c.reserve(239)
            for j, (points, item) in enumerate(scenes[start:start+3]):
                x = LEFT+339*j
                c.art(item['image'], x, c.y, 322, 181)
                c.text(x+161, c.y+209, _amount(points)+' PT', 34, TEXT, True, 'center')
            c.y += 243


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
        _thresholds(c, [r for r in rows if r[0]['resourceType'] == ITEM])
        _collectibles(c, rows)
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


def _global_rows(c, rows):
    groups = {}
    for points, item in rows:
        groups.setdefault((item.resource_type, item.id, item.count), []).append((points, item))
    for i, group in enumerate(groups.values()):
        for start in range(0, len(group), 4):
            part = group[start:start+4]
            item = part[0][1]
            c.reserve(92)
            if not i%2:
                c.box((LEFT, c.y, RIGHT, c.y+90), PANEL, 0)
            for j, (goal, _) in enumerate(part):
                fit(c, LEFT+81+156*j, c.y+46, _global_target(goal), 152, 35, TEXT, True, 'center')
            c.text(685, c.y+46, '每档', 31, SOFT)
            c.art(item.image, 767, c.y+10, 72, 72, fallback=_ITEMS.get(item.id, item.name))
            c.text(861, c.y+46, f'×{item.count:,}', 37, MINT, True)
            c.y += 92
    c.rule()


def special_rewards(c):
    try:
        global_rows, rank_rows = event_special_rewards(c.data.event, region=c.region.code)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        logger.warning('Activity special rewards pending type=%s', type(exc).__name__)
        return
    if global_rows:
        _global_summary(c, global_rows)
        _global_rows(c, global_rows)
    ranking = getattr(getattr(c.data, 'extras', None), 'ranking', None)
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


def _mission_tickets(c, extra):
    ticket = extra.mission_tickets
    c.section('活动任务', until=448)
    total = sum(n for _, n in ticket.goals)
    c.art(ticket.image, 527, c.y-83, 92, 82)
    c.text(RIGHT, c.y-43, f'道具招募券共 {total} 张', 37, MINT, True, 'right')
    c.reserve(338)
    if extra.prizes:
        source, usage = '每完成 1 项得 1 张', f'用于道具奖池 #{ticket.pool_id}'
    else:
        source, usage = f'奖池 #{ticket.pool_id}　每项 1 张', '用券至 '+c.stamp(ticket.expires)
    c.text(LEFT+16, c.y+32, source, 34, TEXT, True)
    c.text(RIGHT-16, c.y+32, usage, 33, SOFT, align='right')
    c.y += 74
    for i, (label, count) in enumerate(ticket.goals):
        x, y = LEFT+(i%2)*512, c.y+(i//2)*70
        if not (i//2)%2:
            c.box((x, y, x+487, y+68), PANEL, 0)
        c.text(x+14, y+34, label, 32, SOFT)
        c.text(x+471, y+34, f'上限 {count} 张', 33, MINT, True, 'right')
    c.y += 14+70*((len(ticket.goals)+1)//2)
    c.rule()


def _campaign(c, campaign):
    c.section('新年特别任务' if c.data.event['id'] == '10' else '限时特别任务', until=488)
    c.text(RIGHT, c.y-42, '截止 '+c.stamp(campaign.closes), 33, SOFT, align='right')
    c.reserve(840)
    c.text(LEFT+16, c.y+55, f'{len(campaign.days)} 天解锁，每天 9 项', 35, TEXT, True)
    card = c.data.master['members'][str(campaign.member)]
    c.draw_card(card, 690, c.y+7, 72, 96, f'#{campaign.member}')
    c.text(795, c.y+55, '每档 1 张', 35, MINT, True)
    c.y += 113
    for x, label in ((175, '解锁时间'), (465, '指定乐队'), (748, '累计登录'), (942, '累计完成')):
        c.text(x, c.y+30, label, 32, SOFT, align='center')
    c.y += 62
    for i, day in enumerate(campaign.days):
        if not i%2:
            c.box((LEFT, c.y, RIGHT, c.y+94), PANEL, 0)
        cy = c.y+48
        c.text(175, cy, c.date(day.unlock)[5:16].replace('-', '/'), 35, TEXT, True, 'center')
        logo = c.data.master['bands'][str(day.band)].get('logo')
        c.art(logo, 336, c.y+4, 258, 88, fallback=_BANDS[day.band-1])
        c.text(748, cy, f'{i+1} 天', 35, TEXT, True, 'center')
        c.text(942, cy, f'{day.completed} 项', 35, MINT, True, 'center')
        c.y += 96
    c.text(LEFT+16, c.y+41, f'指定乐队歌曲通关 1～{campaign.clears} 次，每次完成 1 项', 33, TEXT)
    c.text(LEFT+16, c.y+95, f'多人演出仅编入指定乐队成员，评级 {campaign.grade} 以上', 33, TEXT)
    c.y += 139
    c.rule()


def missions(c):
    extra = c.data.extras
    if extra.mission_tickets:
        _mission_tickets(c, extra)
    if extra.campaign:
        _campaign(c, extra.campaign)
    if extra.starter:
        c.section('起跑冲刺任务')
        c.reserve(160)
        for i, (goal, item, count) in enumerate(extra.starter):
            cx = LEFT+166+334*i
            c.text(cx, c.y+30, f'演出 {goal} 次', 34, SOFT, align='center')
            c.art(extra.starter_icons.get(item), cx-103, c.y+54, 118, 95)
            c.text(cx+26, c.y+102, f'×{count}', 40, MINT, True)
        c.y += 158
        c.rule()
    if extra.prizes and extra.mission_tickets:
        _item_pool(c, extra)


def _item_pool(c, extra):
    ticket = extra.mission_tickets
    key = ticket.pool_id
    c.reserve(242)
    banner = extra.banners.get((key, c.region.code), extra.banners[key, 'default'])
    c.art(banner, RIGHT-464, c.y+29, 464, 199)
    c.y += 27
    c.section(f'道具奖池 #{key}', until=530)
    c.text(LEFT, c.y+30, '截止 '+c.stamp(ticket.expires), 34, SOFT)
    c.y += 105
    groups, items = {}, {}
    for prize in extra.prizes:
        if prize.kind == STICKER:
            groups.setdefault((prize.rare, prize.count), []).append(prize)
        else:
            items[prize.id] = prize
    has_rare = any(rare for rare, count in groups)
    for (rare, count), stickers in sorted(groups.items(), reverse=True):
        title = '稀有贴纸' if rare else '普通贴纸' if has_rare else '贴纸'
        c.reserve(60)
        c.text(LEFT+10, c.y+31, title, 34, TEXT, True)
        c.text(RIGHT-12, c.y+31, f'每款 ×{count:,}', 33, MINT, True, 'right')
        c.y += 60
        for start in range(0, len(stickers), 8):
            row = stickers[start:start+8]
            width = min(200, WIDTH//len(row))
            left = LEFT+(WIDTH-len(row)*width)//2
            c.reserve(width)
            for n, prize in enumerate(row):
                c.art(prize.image, left+width*n+4, c.y, width-8, width-8)
            c.y += width
        c.rule()
    if not items:
        return
    c.reserve(68)
    title = '养成素材' if items.keys() <= {3, 5, 6, *range(7, 22)} else '道具'
    c.text(LEFT+10, c.y+35, title, 34, TEXT, True)
    c.text(RIGHT-12, c.y+35, '单次获得数量', 31, SOFT, align='right')
    c.y += 68
    for i, size in enumerate('大中小'):
        ids = range(9-i, 22, 3)
        if not all(key in items and items[key].count < 1000 for key in ids):
            continue
        c.reserve(81)
        if not i%2:
            c.box((LEFT, c.y, RIGHT, c.y+79), PANEL, 0)
        c.text(LEFT+12, c.y+40, f'{size}碎片', 33, TEXT, True)
        for j, key in enumerate(ids):
            prize = items.pop(key)
            x = 224+j*163
            c.art(prize.image, x, c.y+7, 66, 66)
            fit(c, x+67, c.y+40, f'×{prize.count}', 94, 32, MINT, True)
        c.y += 81
    other = sorted(items.values(), key=lambda r: (r.id not in (5, 6), r.id))
    for start in range(0, len(other), 3):
        c.reserve(110)
        for j, prize in enumerate(other[start:start+3]):
            x = LEFT+338*j
            c.art(prize.image, x+10, c.y+15, 78, 78)
            fit(c, x+100, c.y+32, _ITEMS.get(prize.id, prize.name), 222, 32, TEXT, True)
            fit(c, x+100, c.y+77, f'×{prize.count:,}', 222, 34, MINT, True)
        c.y += 110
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
    c.section('徽章兑换', until=535)
    total_cost = sum(row[2] for row in rows)
    c.text(RIGHT, c.y-42, f'搬空需 {_amount(total_cost)} 徽章', 36, MINT, True, 'right')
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
    groups = []
    items = {item['resourceId']: (item, count, price) for item, count, price in rows if item['resourceType'] == ITEM}
    for label, ids, unit in [('乐队棱晶', range(28, 33), '每团'),
                             *((size+'碎片', range(9-i, 22, 3), '每属性') for i, size in enumerate('大中小'))]:
        if all(key in items for key in ids) and len({items[key][1:] for key in ids}) == 1:
            groups.append((label, [items[k][0] for k in ids], unit, *items[ids[0]][1:]))
    combined = {item['resourceId'] for _, group, *_ in groups for item in group}
    rows = [r for r in rows if r[0]['resourceType'] != ITEM or r[0]['resourceId'] not in combined]
    for start in range(0, len(rows), 3):
        c.reserve(107)
        for col, (item, quantity, price) in enumerate(rows[start:start+3]):
            x = LEFT+338*col
            if (start+col)%2:
                c.box((x, c.y, x+323, c.y+106), PANEL, 0)
            c.art(item.get('image'), x+4, c.y+19, 68, 68)
            fit(c, x+79, c.y+29, _label(item), 242, 31, TEXT, True)
            fit(c, x+79, c.y+76, '×'+_amount(quantity), 99, 29, MINT, True)
            c.art(image, x+184, c.y+60, 32, 32, fallback='徽章')
            fit(c, x+220, c.y+76, _amount(price), 100, 30, TEXT, True)
        c.y += 107
    for n, (label, group, unit, count, cost) in enumerate(groups):
        c.reserve(90)
        if not n%2:
            c.box((LEFT, c.y, RIGHT, c.y+88), PANEL, 0)
        cy = c.y+45
        c.text(LEFT+10, cy, label, 33, TEXT, True)
        for j, item in enumerate(group):
            c.art(item['image'], 203+j*73, cy-33, 66, 66)
        c.text(584, cy, unit, 31, SOFT)
        c.text(819, cy, '×'+_amount(count), 33, MINT, True, 'right')
        c.art(image, 851, cy-21, 42, 42)
        c.text(RIGHT-12, cy, _amount(cost), 34, TEXT, True, 'right')
        c.y += 90
    c.rule()
