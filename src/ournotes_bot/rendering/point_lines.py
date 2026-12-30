"""Native Taki canvas for fixed PT tiers. The same image serves both reply paths."""
from dataclasses import asdict
from datetime import datetime
from math import hypot, log10, ceil, floor

from ..domain.point_lines import HOUR, DAY
from ..domain.regions import REGIONS
from .haneoka_theme import lines
from .night_board import Sheet, measure
from .ranking_identity import draw_identity, identity_layout
from .ranking_pillow import _Artwork
from .html_sheet import HtmlSheet
from .image_output import canvas_budget, encode_image, reclaim_after_render
from .song_art import wash

WIDTH = 1200
BASE, STRIPE, HEAD = '#191b32', '#22253f', '#283456'
WHITE, MUTED, GOLD, MINT = '#fcfcff', '#c3cce7', '#ffda8d', '#92edda'
PALETTE = ('#ff928d', '#fdd267', '#93e8cd', '#86cbff', '#c8adff', '#ff99cf',
           '#65ddd6', '#ffa977', '#a9db84')


def point_sheet(event, tiers, players, files):
    model = dict(server=event.server, id=event.event_id, title=event.title, start=event.start_ms,
                 end=event.end_ms, rows=[dict(asdict(row), **players[row.position]) for row in tiers])
    return HtmlSheet('point-lines', model, files, WIDTH)


def _stamp(region, t, fmt='%m/%d %H:%M'):
    return datetime.fromtimestamp(t/1000, region.tz).strftime(fmt)


def _dashes(c, path, color):
    phase = 0
    for (x, y), (xx, yy) in zip(path, path[1:]):
        length = hypot(xx-x, yy-y)
        at = 0
        while at < length:
            step = min(length-at, (22 if phase < 22 else 36)-phase)
            if phase < 22:
                segment = [(x+(xx-x)*d/length, y+(yy-y)*d/length) for d in (at, at+step)]
                c.draw.line(segment, fill=color, width=6)
            at += step
            phase = (phase+step) % 36


def _curve(c, samples, xy, tint, *, estimate=False, end=None):
    def draw(points):
        if not points:
            return
        if estimate:
            _dashes(c, points, tint)
        elif len(points) > 1:
            c.draw.line(points, fill=tint, width=7, joint='curve')
        x, y = points[-1]
        c.draw.ellipse((x-8, y-8, x+8, y+8), tint, BASE, 2)

    if not estimate:
        # Connect measured points in time order without synthesizing samples.
        draw([xy(t, v) for t, v in samples if v is not None])
        return

    path, prev = [], None
    for t, v in samples:
        if v is None or (prev is not None and t-prev > HOUR):
            draw(path)
            path = []
        if v is not None:
            path.append(xy(t, v))
        prev = t
    if path and end > prev:
        path.append(xy(end, samples[-1][1]))
    draw(path)


def _plot(c, top, rows, region, finish):
    values = [v for row in rows for _, v in (*row['samples'], *row['estimates']) if v is not None]
    times = [t for row in rows for t, v in row['samples'] if v is not None]
    first, last = min(times), max(times)
    if any(r['estimates'] for r in rows):
        last = finish
    span = last-first
    low, high = min(values), max(values)
    raw = max(1, (high-low)/4)
    power = 10**floor(log10(raw))
    unit = next(n*power for n in (1, 2, 2.5, 5, 10) if n*power >= raw and int(n*power) == n*power)
    unit = int(unit)
    low, high = floor(low/unit)*unit, ceil(high/unit)*unit
    if high == low:
        high += unit
    left, right = 180, WIDTH-96
    height = 346
    for i, r in enumerate(rows):
        x = 45 + (WIDTH-60)*i//max(3, len(rows))
        c.draw.line((x, top+48, x+63, top+48), fill=r['color'], width=9)
        c.text(x+85, top+48, 'T'+str(r['position']), 41, WHITE, True)
    def xy(t, v):
        return (left+(right-left)*(t-first)/max(1, span),
                top+103+height*(high-v)/(high-low))
    for tick in range(low, high+1, unit):
        y = xy(first, tick)[1]
        c.line(left, y, right, '#505570')
        label = f'{tick/10000:g}万' if tick and high >= 10000 and unit >= 100 else f'{tick:,}'
        c.text(left-24, y, label, 34, MUTED, align='right')
    fmt = '%m/%d' if span >= 4*DAY else '%m/%d %H:%M' if span >= DAY else '%H:%M'
    count = 3 if span < 4*DAY else 4
    for i in range(count+1):
        t = first + (span*i)//count
        c.text(xy(t, 0)[0], top+499, _stamp(region, t, fmt), 34, MUTED, align='center')
    for r in rows:
        _curve(c, r['samples'], xy, r['color'])
        _curve(c, r['estimates'], xy, r['color'], estimate=True, end=finish)


def _number(n):
    return f'{n:,}' if n is not None else '—'


def _metrics(row, separate, region):
    fields = []
    if row['forecast'] is not None:
        fields.append((f"预测终榜 PT  {row['forecast']:,}", GOLD))
    if row['gain'] is not None:
        fields.append((f"日增  {row['gain']:+,}", MINT))
    if row['speed'] is not None:
        fields.append((f"时速  {row['speed']:+,}", MUTED))
    if separate and row['observed']:
        fields.append(('更新  '+_stamp(region, row['observed']), MUTED))
    out = []
    while fields:
        label, color = fields.pop(0)
        if fields and measure(label, 40, True)+measure(fields[0][0], 40, True)+32 <= 1100:
            out.append([(label, color, False), (*fields.pop(0), True)])
        else:
            out.append([(label, color, True)])
    return out


@reclaim_after_render
def render_lines(model, files=None):
    region = REGIONS[model['server']]
    rows = [dict(row, color=PALETTE[i % len(PALETTE)]) for i, row in enumerate(model['rows'])]
    single = len(rows) == 1
    prediction = any(r['forecast'] is not None for r in rows)
    times = {r['observed'] for r in rows if r['observed'] is not None}
    historical = not times
    separate = len(times) > 1
    title = lines(model['title'], WIDTH-100, 45, True)
    header = 298 + 60*len(title)
    art = _Artwork(files or {}, {})
    rank_width = max(170, *(max(measure('T'+str(r['position']), 47, True),
                                 measure('并列 '+str(r.get('rank') or ''), 36))+20 for r in rows))
    x = 70 + rank_width
    score_width = max(350, *(measure(_number(r['score']), 61, True)+24 for r in rows))
    available = 1153-x-score_width
    wide = available < 375 or any(
        measure('ID '+row['profileId'], 39)+12 > available
        for row in rows if row.get('profileId'))
    right = 1153 if wide else 1153-score_width
    for row in rows:
        row['stats'] = _metrics(row, separate, region)
        if historical:
            row['height'] = 113
            continue
        row['body'] = identity_layout(row if wide else dict(row, thumbnail=None), right-x)
        row['content'] = max(row['body'][0], 226 if row.get('thumbnail') and not wide else 0)
        row['height'] = row['content'] + 58*len(row['stats']) + (78 if wide else 0) + 36
    charted = [r for r in rows if sum(v is not None for _, v in r['samples']) >= 2]
    groups = [[r for r in rows[i:i+4] if r in charted] for i in range(0, len(rows), 4)]
    groups = [g for g in groups if g]
    height = header + sum(r['height'] for r in rows) + (118+558*len(groups) if groups else 0) + 20
    with canvas_budget(WIDTH, height):
        sheet = Sheet(height)
        c = sheet.canvas
        try:
            c.box((0, 0, WIDTH, height), BASE, 0)
            wash(c, (0, 0, WIDTH, header-82), (HEAD, '#343856', '#242941'))
            label = f"T{rows[0]['position']}  PT 档线" if single else '累计 PT 档线'
            c.text(45, 62, label, 59, WHITE, True)
            c.text(1154, 62, f"#{model['id']}   {region.label}  {region.zone_label}", 40, MINT, True, 'right')
            for i, line in enumerate(title):
                c.text(47, 150+i*60, line, 45, WHITE, True)
            y = header-134
            if len(times) == 1:
                c.text(47, y, '更新  '+_stamp(region, next(iter(times))), 40, MUTED)
            else:
                c.text(47, y, '开始  '+_stamp(region, model['start']), 40, MUTED)
            c.text(1153, y, '截止  '+_stamp(region, model['end']), 40, MUTED, align='right')
            c.text(47, header-42, '档位', 41, MUTED, True)
            c.text(x, header-42, '观测时间' if historical else '玩家', 41, MUTED, True)
            c.text(1153, header-42, '历史 PT' if historical else '当前 PT', 41, WHITE, True, 'right')
            y = header
            for i, row in enumerate(rows):
                h = row['height']
                c.box((0, y, WIDTH, y+h-1), STRIPE if i%2 == 0 else '#1e2039', 0)
                c.box((38, y+22, 51, y+h-22), row['color'], 6)
                if historical:
                    c.text(70, y+54, 'T'+str(row['position']), 47, WHITE, True)
                    last = next(((t, v) for t, v in reversed(row['samples']) if v is not None), None)
                    if last:
                        c.text(x, y+54, _stamp(region, last[0]), 43, MUTED)
                    c.text(1153, y+54, _number(last[1] if last else None), 61, WHITE, True, 'right')
                    y += h
                    continue
                body = row['content']
                cy = y + 15 + body/2
                p, rank = row['position'], row.get('rank')
                if p <= 100 and rank == p:
                    sheet.place(65+rank_width/2, cy, p, rank, WHITE, width=150, size=45)
                else:
                    tied = rank and rank != p
                    c.text(70, cy-23 if tied else cy, 'T'+str(p), 47, WHITE, True)
                    if tied:
                        c.text(70, cy+32, f'并列 {rank}', 36, MUTED)
                draw_identity(sheet, art, row, row['body'], x, right, cy)
                bottom = y + 15 + body
                score_y = bottom+34 if wide else cy
                if row.get('thumbnail') and not wide:
                    score_y = cy-74
                    art.paste(sheet, row['thumbnail'], 895, cy-30, 258, 145)
                c.text(1153, score_y, _number(row['score']), 61, WHITE, True, 'right')
                bottom += 78 if wide else 0
                for fields in row['stats']:
                    for label, color, anchor in fields:
                        c.text(1153 if anchor else 70, bottom+27, label, 40, color, True, 'right' if anchor else 'left')
                    bottom += 58
                y += h
            if groups:
                c.text(46, y+65, '档线走势', 48, WHITE, True)
                if prediction:
                    c.draw.line((463, y+65, 533, y+65), fill=MUTED, width=6)
                    c.text(556, y+65, '实测', 40, MUTED, True)
                    _dashes(c, [(703, y+65), (789, y+65)], GOLD)
                    c.text(808, y+65, '预测终榜', 39, GOLD, True)
                for i, group in enumerate(groups):
                    top = y+118+558*i
                    c.line(43, top, 1157, '#505570')
                    _plot(c, top, group, region, model['end'])
            return encode_image(c.image, strategy='sheet-private')
        finally:
            c.image.close()
