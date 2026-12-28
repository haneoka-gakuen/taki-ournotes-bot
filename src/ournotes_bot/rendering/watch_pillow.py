# L3
# Input: The same complete, asset-resolved personal ranking model as the browser.
# Output: A night-theme image on installations without the HTML renderer.
# Pos: Rendering / Personal standings Pillow path.
# Effects: Decodes supplied local bytes and encodes one image within the query image budget.
from datetime import datetime, timedelta, timezone
from io import BytesIO

from PIL import Image

from ..domain.watch_records import rank_text
from .ranking_intro import bonus_rows, draw_bonuses, intro
from .image_output import canvas_budget, reclaim_after_render
from .night_board import CYAN, DIM, DOWN, INK, MUTED, RAIL, ROW, UP, Sheet, number


def _personal_height(row):
    if not row['player']:
        return 100
    h = 370 + row.get('insightHeight', 0) + (66 if row['gains'] else 0) + (160 if row['metrics'] else 0)
    n = row['recent']
    if n is None:
        return h + sum(96*len(t)+18 for t in row['tables']) + (312 if row['plot'] else 0)
    table = 0 if not n and not row['metrics'] and row.get('insights') else 76 + 89*n
    if _single_observation(row):
        return h + table
    return h + (max(388, table) if n and n == len(row['records']) else 388 + table)


def _change_height(record):
    if record['initial']:
        return 189
    n = len(record['changes'] or ())
    return 78 if not n else 224 if n <= 3 else 449


def _single_observation(row):
    return not row['points'] or sum(r is not None for _, r in row['points']) <= 1


def _section_height(row, full):
    return _base_height(row, full) + row.get('insightHeight', 0)


def _base_height(row, full):
    extra = (65 + sum(map(_change_height, row['records'])) if full
             else 0 if _single_observation(row) and not row['records'] else 388)
    if row.get('tables') or row.get('plot'):
        extra = (136 if row['metrics'] else 0) + (290 if row['plot'] else 0)
        extra += sum(76 * len(table) + 18 for table in row['tables'])
        return 124 + (222 if row['player'] else 0) + extra
    return 124 + (222 + extra + (136 if row.get('metrics') else 0) if row['player'] else 0)


def _term_height(period, dual):
    if not dual and not period['banner'] and not period.get('boosters'):
        return max(146, 40 + len(period['rows'])*78)
    if period['outside']:
        return 195 if dual else 122
    boost = 66*len(bonus_rows(period))
    return (175 + boost if dual else 48) + max(0 if dual else 287 + boost, len(period['rows']) * 78)


def _groups(group, dual):
    if group.get('insights'):
        yield (), group['insightHeight']
    periods = group['periods']
    step = 2 if dual else 1
    for i in range(0, len(periods), step):
        terms = periods[i:i + step]
        yield terms, max(_term_height(p, len(terms) > 1) for p in terms)


def _heading(page):
    return page.get('heading') or {'main': '个人战绩', 'records': '变更记录', 'history': '历届战绩'}[page['kind']]


def _season_header(page, c=None):
    from .night_board import measure, wrap
    event = page['event']
    filters = wrap(page['filter'], 1584, 40)
    height = 226 + len(filters)*72
    if c is not None:
        c.rig(220)
        name = _heading(page)
        if page['pages']:
            name += '  ' + page['pages']
        left = 48
        if not page.get('eventPoints'):
            c.text(48, 74, event['title'], 48, INK, True)
            left = 84 + measure(event['title'], 48, True)
        c.text(left, 74, name, 68, INK, True)
        c.text(left+34+measure(name, 68, True), 74, f"活动 #{event['id']}" if page.get('eventPoints') else f"第 {event['id']} 赛季", 48, UP, True)
        state = ''
        if event.get('start') and event.get('end'):
            state = '尚未开始' if page['now'] < event['start'] else '已结束' if page['now'] > event['end'] else '进行中'
        c.text(1632, 74, '  '.join(filter(None, (page['region'], page['timezone'], state))), 42, MUTED, align='right')
        zone = timezone(timedelta(hours=page['zone']))
        for key, label in (('start', '赛季开始'), ('end', '赛季结束')):
            if not event.get(key):
                continue
            value = datetime.fromtimestamp(event[key]/1000, zone).strftime('%Y/%m/%d %H:%M')
            x = 48 if key == 'start' else 1632-measure(value, 42, True)-176
            if page.get('eventPoints'):
                label = label.replace('赛季', '活动')
            c.text(x, 166, label, 40, MUTED)
            c.text(x+176, 166, value, 42, INK, True)
        for i, line in enumerate(filters):
            c.text(48, 238+i*72, line, 40, UP)
    return height


def _height(page, dual):
    if page['histories']:
        return sum(240 + sum(h for _, h in _groups(group, dual)) for group in page['histories'])
    header = _season_header(page) if page['arena'] else intro(page, 1680, heading=_heading(page))
    return header + sum(_section_height(row, page['kind'] == 'records') for row in page['sections'])


@reclaim_after_render
def render(sheet):
    model = sheet.model
    single = (226 + sum(map(_personal_height, model['sections'])) if model.get('personal')
              else _height(model, False))
    dual = bool(model['histories'] and single > sheet.width * 3 and _height(model, True) <= single * .8)
    height = _height(model, True) if dual else single
    with canvas_budget(sheet.width, height):
        canvas = Sheet(height, width=sheet.width)
        try:
            _draw(canvas, sheet, dual)
            return canvas.encode()
        finally:
            canvas.image.close()


def _draw(c, sheet, dual):
    page = sheet.model
    zone = timezone(timedelta(hours=page['zone']))
    unit = 'PT' if page.get('eventPoints') else 'AP'
    suffix = ' ' + unit if page['arena'] else ''
    title = page['heading']
    scope = '  '.join(s for s in (page['region'], page['timezone'], page['filter'], page['pages']) if s)

    def at(stamp, fmt='%m/%d %H:%M'):
        return datetime.fromtimestamp(stamp / 1000, zone).strftime(fmt) if stamp else '—'

    def art(key, x, y, w, h):
        if key and key in sheet.assets:
            with Image.open(BytesIO(sheet.assets[key])) as img:
                c.paste(img, x, y, w, h)

    def card(meta, x, y, w, h):
        if not meta:
            return
        if meta.get('art'):
            art(meta['art'], x, y, w, h)
        else:
            c.text(x + w/2, y + h/2, f"#{meta['id']}", 24, DIM, align='center', width=w)

    def pair(item, x, y):
        card(item['member'], x + 11, y, 76, 101)
        card(item['support'], x, y + 105, 98, 55)

    def deck(items, x, y):
        for index, item in enumerate(items):
            pair(item, x + index * 107, y)

    def identity(player, x, y):
        card(player['favorite'], x, y, 85, 104)
        c.text(x + 101, y + 27, player['name'], 39, INK, True, width=286)
        c.text(x + 101, y + 78, 'ID ' + player['id'], 30, MUTED, width=286)
        traits = ([f"等级 {player['level']}"] if player['level'] else [])
        if player['power']:
            traits.append(f"综合力 {player['power']:,}")
        c.text(x, y + 134, '  '.join(traits), 30, MUTED, width=382)
        art(player['thumbnail'], x + 398, y, 304, 171)

    def records(row, x, y, full):
        wide = full and any(r['changes'] is None or r['changes'] or r['initial'] for r in row['records'])
        width = 895 if not full and x > 25 else 945 if wide else 1625
        step = width / 4
        for i, label in enumerate(['观测时间', unit+' 变化' if suffix else '涨分', unit if suffix else '成绩', '名次变化']):
            c.text(x + step*(i+.5), y + 27, label, 31, MUTED, align='center')
        if wide:
            c.text(1304, y + 27, '卡位变化', 31, MUTED, align='center')
        y += 54
        for index, rec in enumerate(row['records']):
            h = _change_height(rec) if full else 66
            if index % 2 == 0:
                c.rect(x, y, 1653, y+h, ROW)
            cy = y+h/2
            before = '榜外' if rec['crossed'] else rank_text(rec['previous']) if rec['previous'] and rec['previous'] != rec['rank'] else ''
            movement = (before + ' → ' if before else '') + rank_text(rec['rank'])
            diff = None if rec['delta'] is None else int(rec['delta'])
            delta = '首次观测' if rec['first'] else '—' if diff is None else f'{diff:+,}' if diff else '0'
            for col, val in enumerate((at(rec['stamp']), delta, number(int(rec['score'])), movement)):
                color = (UP if diff > 0 else DOWN) if col == 1 and diff else INK
                c.text(x + step*(col+.5), cy, val, 34, color, col in (1, 2), 'center', step-11)
            if full and rec['initial']:
                deck(rec['initial'], 1045, y+14)
            elif full and rec['changes'] is None:
                c.text(1304, cy, '未知', 31, MUTED, align='center')
            elif full and rec['changes']:
                cols = 2 if len(rec['changes']) == 4 else 3
                for i, change in enumerate(rec['changes']):
                    left, top = 990 + i % cols * 217, y + 10 + i // cols * 222
                    c.text(left + 105, top + 16, f"{change['slot']} 号位", 25, MUTED, align='center')
                    c.text(left + 105, top + 111, '→', 25, MUTED, align='center')
                    for off, side in [(0, 'before'), (117, 'after')]:
                        if change['member']:
                            card(change[side]['member'], left+off+10, top+38, 75, 100)
                        if change['support']:
                            card(change[side]['support'], left+off, top+141, 94, 54)
            y += h

    def grade(row, y, x=982):
        changes = [int(n) if n is not None else None for _, n in row['gains']]
        values = [n for n in changes if n is not None]
        c.text(x, y + (52 if values else 88), number(int(row['score']))+suffix,
               43, INK, True, 'center', 240)
        if not values:
            return
        high, low = max(0, max(values)), min(0, min(values))
        scale = 62 / max(1, high - low)
        baseline = y + 100 + high*scale
        step = 240 / len(changes)
        for i, diff in enumerate(changes):
            if diff is None:
                continue
            left, end = x-121+i*step, baseline-diff*scale
            c.rect(left, min(end, baseline), left+step*.78, max(end, baseline)+2,
                   UP if diff > 0 else DOWN if diff < 0 else DIM)

    def tone(value):
        return UP if value.startswith('+') else DOWN if value.startswith('-') else MUTED if value == '暂无' else INK

    def measurements(row, y):
        cells = row['metrics']
        personal = page.get('personal')
        if cells:
            if personal:
                c.line(32, y, 1648)
            else:
                c.rect(25, y, 1655, y + 120, ROW)
            step = 1630 / len(cells)
            for i, (label, value) in enumerate(cells):
                x = 25 + (i + .5) * step
                c.text(x, y + (44 if personal else 32), label, 42 if personal else 38, MUTED, align='center')
                c.text(x, y + (104 if personal else 85), value, 52 if personal else 44, tone(value), True, 'center', step-14)
            y += 160 if personal else 136
        if personal and row.get('insights'):
            art(row['insights'], 0, y, 1680, row['insightHeight'])
            y += row['insightHeight']
        if personal:
            for table in row['tables']:
                for i, cells in enumerate(table):
                    if i % 2:
                        c.rect(25, y, 1655, y+96, ROW)
                    c.text(48, y+48, cells[0], 48 if i else 44, INK if i else MUTED, width=398)
                    for x, value in zip((855, 1460), cells[1:]):
                        c.text(x, y+48, value, 53 if i else 44, INK if i else MUTED, bool(i), 'center')
                    y += 96
                y += 18
        if plot := row['plot']:
            size = 41 if personal else 36
            left = plot.get('left', 230)
            width = 1540 - left
            for label, height in ((plot['high'], 0), (plot['low'], 1)):
                c.text(left-19, y+34+180*height, label, size, MUTED, align='right', width=left-28)
                c.line(left, y+34+180*height, 1540)
            if 'zero' in plot:
                c.line(left, y+34+180*plot['zero'], 1540, DIM, 2)
            for path in plot.get('paths', ()):
                c.draw.line([c.xy(left+dx*width, y+34+dy*180) for dx, dy in path], UP, c.px(5))
            for i, label in enumerate(plot['ticks']):
                c.text(left + width*i/(len(plot['ticks'])-1), y+256, label, size, MUTED, align='center')
            for dx, dy, up in plot.get('dots', ()):
                x, cy = left + dx*width, y+34 + dy*180
                c.draw.ellipse(c.xy(x-8, cy-8, x+8, cy+8), UP if up else DOWN)
            y += 290
        if personal:
            return
        for table in row['tables']:
            width = 380 if page['kind'] == 'speed' else 630
            step = (1630-width) / (len(table[0])-1)
            for i, cells in enumerate(table):
                if i % 2:
                    c.rect(25, y, 1655, y+76, ROW)
                c.text(48, y+38, cells[0], 38, MUTED if not i else INK, width=width-28)
                for j, value in enumerate(cells[1:]):
                    c.text(25+width+(j+.5)*step, y+38, value, 38 if not i else 39,
                           tone(value) if i else MUTED, bool(i), 'center', step-8)
                y += 76
            y += 18
        if row.get('insights'):
            art(row['insights'], 0, y, 1680, row['insightHeight'])

    def trend(row, y):
        points = row['points']
        ranks = [r for _, r in points if r is not None]
        lo, hi = min(ranks), max(ranks)
        hi = max(lo+1, hi)
        personal = page.get('personal')
        left = points[0][0] if personal else min(points[0][0], page['event']['start'] or points[0][0])
        end = max(points[-1][0], min(row['observed'], page['event']['end'] or row['observed']))
        width = 585 if row['records'] and (not personal or row['recent'] == len(row['records'])) else 1460
        c.text(40, y+26, '名次走势', 42 if personal else 31, MUTED)
        for rank, h in [(lo, y+90), (hi, y+292)]:
            c.text(100, h, rank_text(rank), 34 if personal else 28, MUTED if personal else DIM, align='right', width=95)
            c.line(115, h, 115+width)
        if personal:
            labels = row['rankTicks']
            for i, label in enumerate(labels):
                align = ('left' if not i else 'right' if i == len(labels)-1 else 'center') if len(label)>5 else 'center'
                c.text(115+width*i/(len(labels)-1), y+342, label, 38, MUTED, align=align)
        else:
            c.text(115, y+332, at(left, '%m/%d'), 28, DIM)
            c.text(115+width, y+332, at(end, '%m/%d'), 28, DIM, align='right')
        breaks = set(row.get('rankBreaks', ()))
        prev, exited = None, False
        for stamp, rank in points:
            if rank is None:
                exited = True
                continue
            x = 115 + width*(stamp-left)/max(1, end-left)
            cy = y + 90 + 202*(rank-lo)/(hi-lo)
            if prev and stamp not in breaks and not (personal and exited):
                a, b = prev
                if exited:
                    for i in range(0, 20, 2):
                        c.draw.line(c.xy(a+(x-a)*i/20, b+(cy-b)*i/20, a+(x-a)*(i+1)/20, b+(cy-b)*(i+1)/20), DIM, 3)
                else:
                    c.draw.line(c.xy(a, b, x, cy), UP, 4)
            if exited:
                c.text(((prev[0] if prev else 115)+x)/2, y+192, '榜外', 27, MUTED, align='center')
            c.draw.ellipse(c.xy(x-7, cy-7, x+7, cy+7), UP)
            prev, exited = (x, cy), False
        if personal and prev:
            x, cy = prev
            c.draw.ellipse(c.xy(x-9, cy-9, x+9, cy+9), '#ffd681')
        if exited:
            c.text((prev[0]+115+width)/2, y+192, '榜外', 27, MUTED, align='center')

    def personal_row(row, y):
        c.rect(0, y, 1680, y+(166 if row['gains'] else 100), RAIL)
        art(row['cover'], 27, y+4, 92, 92)
        c.text(140 if row['cover'] else 48, y+50, row['title'], 44, INK, True, width=635)
        if row['priorStamp'] and not row['state']:
            c.text(48 if row['gains'] else 474, y+(116 if row['gains'] else 50), '名次对比 '+at(row['priorStamp']), 39, MUTED)
        if row['gains']:
            c.text(1632, y+116, '每日变化 '+at(row['gains'][0][0], '%m/%d')+'–'+at(row['gains'][-1][0], '%m/%d'),
                   39, MUTED, align='right')
        c.text(1632, y+50, row.get('observedLabel') or row['state'], 39, MUTED, align='right')
        if not (player := row['player']):
            return
        if row['gains']:
            y += 66
        if row['state']:
            c.text(70, y+200, row['state'], 39, INK, True, 'center', 141)
        else:
            if row['rank'] in (1, 2, 3):
                c.place(70, y+200, row['rank'], row['rank'], INK, size=46)
            else:
                c.text(70, y+200, rank_text(row['rank']), 46, INK, True, 'center', 145)
            if row['prior'] and row['rank']:
                diff = row['prior'] - row['rank']
                movement = ('↑' if diff > 0 else '↓') + str(abs(diff)) if diff else '→'
                c.text(70, y+269, movement, 33, UP if diff > 0 else DOWN if diff else MUTED, align='center')
            elif row['marker']:
                c.text(70, y+269, row['marker'], 33, UP, align='center')
        previous = '末次 ' + rank_text(row['rank']) if row['state'] else (
            '原 ' + rank_text(row['prior']) if row['prior'] else '')
        best = '最高 ' + rank_text(row['best']) if row['best'] else ''
        comparison = '    '.join(v for v in (previous, best) if v)
        compact = not player['cards'] and not player['thumbnail']
        if compact:
            card(player['favorite'], 170, y+160, 85, 104)
            x = 282 if player['favorite'] else 194
            c.text(x, y+185, player['name'], 51, INK, True, width=660-x)
            c.text(x, y+259, 'ID '+player['id'], 38, MUTED, width=660-x)
            traits = [f"等级 {player['level']}"] if player['level'] else []
            if player['power']:
                traits.append(f"综合力 {player['power']:,}")
            c.text(717, y+188, '  '.join(traits), 38, MUTED, width=493)
            c.text(717, y+257, comparison, 38, MUTED, width=493)
        else:
            identity(player, 132, y+131)
            c.text(132, y+315, comparison, 31, MUTED, width=374)
            deck(player['cards'], 1120, y+150)
        if row['gains']:
            grade(row, y+138, 975 if player['cards'] else 1495)
        else:
            daily = row.get('daily')
            x = 975 if player['cards'] else 1632
            align = 'center' if player['cards'] else 'right'
            c.text(x, y+(181 if daily else 225), number(int(row['score']))+suffix,
                   47 if player['cards'] else 58, INK, True, align, 248 if player['cards'] else 416)
            if daily:
                date, value = daily
                value = int(value)
                c.text(x, y+250, f'{date}  {value:+,} {unit}' if value else f'{date}  0 {unit}', 36 if player['cards'] else 42,
                       UP if value > 0 else DOWN if value < 0 else MUTED,
                       align=align, width=253 if player['cards'] else 416)
        y += 370
        measurements(row, y)
        if row['recent'] is None:
            return
        y += (160 if row['metrics'] else 0) + row.get('insightHeight', 0)
        n = row['recent']
        records = row['records']
        beside = n and n == len(records) and not _single_observation(row)
        if not _single_observation(row):
            trend(row, y)
            if not beside:
                y += 388
        if not n:
            if row['metrics'] or not row.get('insights'):
                c.text(40, y+38, unit+' 变化　暂无', 44, MUTED)
            return
        for j in range(0, len(records), n):
            x = 885 if j or beside else 40
            right = 795 if x == 40 and n < len(records) else 1640
            c.text(x+22, y+38, '观测时间', 44, MUTED)
            c.text(right-22, y+38, unit+' 变化', 44, MUTED, align='right')
            for k, rec in enumerate(records[j:j+n]):
                top = y+76+k*89
                if k % 2 == 0:
                    c.rect(x, top, right, top+89, ROW)
                c.text(x+22, top+44, at(rec['stamp']), 52, INK)
                delta = f"{int(rec['delta']):+,}"
                c.text(right-22, top+44, delta, 52, tone(delta), True, 'right')

    if page.get('personal'):
        from .night_board import measure
        c.rig(220)
        x = 48
        if not page.get('eventPoints'):
            c.text(48, 74, page['event']['title'], 48, INK, True)
            x = 84 + measure(page['event']['title'], 48, True)
        c.text(x, 74, title, 68, INK, True)
        c.text(x+34+measure(title, 68, True), 74, f"活动 #{page['event']['id']}" if page.get('eventPoints') else f"第 {page['event']['id']} 赛季", 48, UP, True)
        c.text(1632, 74, '  '.join(filter(None, (page['region'], page['timezone'], page['filter']))),
               42, MUTED, align='right')
        for key, value in page['labels']:
            x = 48 if key in ('赛季开始', '活动开始') else 1632-measure(value, 42, True)-176
            c.text(x, 166, key, 40, MUTED)
            c.text(x+176, 166, value, 42, INK, True)
        y = 226
        for row in page['sections']:
            personal_row(row, y)
            y += _personal_height(row)
        return

    if page['histories']:
        y = 0
        for group in page['histories']:
            c.rect(0, y, 1680, y+240, RAIL)
            identity(group['player'], 45, y+34)
            for num, origin in enumerate(group['origins']):
                c.text(800, y+47+num*40, origin, 32, MUTED, width=445)
            c.text(1635, y+85, title, 54, INK, True, 'right')
            c.text(1635, y+161, scope, 34, MUTED, align='right', width=370 if group['origins'] else 780)
            y += 240
            for index, (values, h) in enumerate(_groups(group, dual)):
                if not values:
                    art(group['insights'], 0, y, 1680, h)
                    y += h
                    continue
                if index % 2:
                    c.rect(0, y, 1680, y+h, ROW)
                for col, term in enumerate(values):
                    two = len(values) == 2
                    x = 30 + col * 840
                    art(term['banner'], x, y+15, 265 if two else 200 if term['outside'] else 405,
                        114 if two else 85 if term['outside'] else 174)
                    tx = x + (286 if two else 221 if term['outside'] else 0)
                    ty = y + (40 if two or term['outside'] or not term['banner'] else 225)
                    fmt = '%Y/%m/%d' if any(t and int(at(t, '%Y')) != page['year'] for t in
                                           (term['start'], term['end'])) else '%m/%d'
                    c.text(tx, ty, f"#{term['id']}  {at(term['start'], fmt)}–{at(term['end'], fmt)}", 31, CYAN, width=464)
                    c.text(tx, ty+46, term['title'], 36, INK, True, width=470)
                    bonuses = bonus_rows(term) if not term['outside'] else []
                    if bonuses:
                        draw_bonuses(c, art, bonuses, x, y + (137 if two else 299), .56)
                    right = x + (774 if two else 1615)
                    if term['outside']:
                        c.text(right, y+h-36, '全部榜外', 31, DIM, align='right')
                        continue
                    for j, row in enumerate(term['rows']):
                        ry = y + (190 + 66*len(bonuses) if two else 62) + j*78
                        start = x if two else x + 493
                        art(row['cover'], start, ry-32, 64, 64)
                        c.text(start+79, ry, row['title'], 33, INK, width=321 if two else 610)
                        if row['score'] is None:
                            c.text(right, ry, row['state'], 30, MUTED, align='right')
                        else:
                            c.text(right-244, ry, rank_text(row['rank']), 34, UP, True, 'right', 132)
                            c.text(right, ry, number(int(row['score']))+suffix, 35, INK, True, 'right', 222)
                y += h
        return
    y = _season_header(page, c) if page['arena'] else intro(page, sheet.width, c=c, art=art, heading=title)
    for row in page['sections']:
        c.rect(0, y, 1680, y+114, RAIL)
        art(row['cover'], 27, y+10, 94, 94)
        c.text(145 if row['cover'] else 35, y+57, row['title'], 44, INK, True, width=920)
        if page['kind'] in ('speed', 'periods'):
            c.text(1640, y+57, '观测于 ' + at(row['observed'], '%m/%d %H:%M:%S'), 34, MUTED, align='right')
            measurements(row, y+124)
        else:
            c.text(1640, y+57, ('最后上榜 ' if row['state'] else '观测于 ') + at(row['visible'])
                   if row['player'] else row['state'], 34, MUTED, align='right')
        full = page['kind'] == 'records'
        if row['player']:
            c.text(74, y+213, row['state'] or rank_text(row['rank']), 39, INK, True, 'center', 132)
            identity(row['player'], 149, y+133)
            previous = '末次 ' + rank_text(row['rank']) if row['state'] else (
                '原 ' + rank_text(row['prior']) if row['prior'] else '')
            best = '最高 ' + rank_text(row['best']) if row['best'] else ''
            c.text(149, y+313, '    '.join(v for v in (previous, best) if v), 29, DIM, width=367)
            if not row['state']:
                if row['rank'] and row['prior'] and row['rank'] != row['prior']:
                    movement = row['prior'] - row['rank']
                    c.text(74, y+263, ('↑' if movement > 0 else '↓') + str(abs(movement)), 32,
                           UP if movement > 0 else DOWN, align='center', width=117)
                elif row['rank'] and row['rank'] == row['prior']:
                    c.text(74, y+263, '→', 32, MUTED, align='center')
                elif row['marker']:
                    c.text(74, y+263, row['marker'], 31, UP, align='center')
            grade(row, y+133)
            deck(row['player']['cards'], 1120, y+144)
            top = y + 341
            if row['metrics'] or row.get('insights'):
                measurements(row, top)
                top += 136
            chart = page['kind'] == 'main' and not _single_observation(row)
            if chart:
                trend(row, top)
            if row['records']:
                records(row, 755 if chart else 25, top, full)
        y += _section_height(row, full)
