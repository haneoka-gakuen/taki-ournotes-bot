"""Native Taki canvas for fixed PT tiers. The same image serves both reply paths."""
from dataclasses import asdict
from datetime import datetime
from math import hypot, log10, ceil, floor

from ..domain.point_lines import HOUR, DAY
from ..domain.regions import REGIONS
from .haneoka_theme import Canvas, lines
from .html_sheet import HtmlSheet
from .image_output import canvas_budget, encode_image, reclaim_after_render
from .song_art import wash

WIDTH = 1200
BASE, STRIPE, HEAD = '#191b32', '#22253f', '#283456'
WHITE, MUTED, GOLD, MINT = '#fcfcff', '#c3cce7', '#ffda8d', '#92edda'
PALETTE = ('#ff928d', '#fdd267', '#93e8cd', '#86cbff', '#c8adff', '#ff99cf',
           '#65ddd6', '#ffa977', '#a9db84')


def point_sheet(event, tiers):
    model = dict(server=event.server, id=event.event_id, title=event.title, start=event.start_ms,
                 end=event.end_ms, rows=[asdict(row) for row in tiers])
    return HtmlSheet('point-lines', model, {}, WIDTH)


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


@reclaim_after_render
def render_lines(model):
    region = REGIONS[model['server']]
    rows = [dict(row, color=PALETTE[i % len(PALETTE)]) for i, row in enumerate(model['rows'])]
    single = len(rows) == 1
    prediction = any(r['forecast'] is not None for r in rows)
    times = {r['observed'] for r in rows if r['observed'] is not None}
    historical = not times
    separate = len(times) > 1
    title = lines(model['title'], WIDTH-100, 45, True)
    header = 298 + 60*len(title)
    daily = any(r['gain'] is not None for r in rows)
    hourly = any(r['speed'] is not None for r in rows)
    second = prediction or daily or hourly
    details = prediction or (daily and hourly)
    row_height = (154 if details else 113) + (49 if separate else 0)
    current_x = 652 if second else 1153
    charted = [r for r in rows if sum(v is not None for _, v in r['samples']) >= 2]
    groups = [[r for r in rows[i:i+4] if r in charted] for i in range(0, len(rows), 4)]
    groups = [g for g in groups if g]
    height = header + len(rows)*row_height + (118+558*len(groups) if groups else 0) + 20
    with canvas_budget(WIDTH, height):
        c = Canvas(WIDTH, height)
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
            if historical:
                c.text(370, header-42, '观测时间', 41, MUTED, True)
            c.text(current_x, header-42, '历史 PT' if historical else '当前 PT', 41, WHITE, True, 'right')
            if second:
                label = '预测终榜 PT' if prediction else '近 24h 增量' if daily else '时速 PT/h'
                c.text(1153, header-42, label, 41, GOLD if prediction else MINT, True, 'right')
            for i, row in enumerate(rows):
                y = header+i*row_height
                c.box((0, y, WIDTH, y+row_height-1), STRIPE if i%2 == 0 else '#1e2039', 0)
                tint = row['color']
                c.box((42, y+42, 59, y+row_height-42), tint, 8)
                c.text(82, y+row_height/2, 'T'+str(row['position']), 51, WHITE, True)
                score = row['score']
                if historical:
                    last = next(((t, v) for t, v in reversed(row['samples']) if v is not None), None)
                    if last:
                        stamp, score = last
                        c.text(370, y+54, _stamp(region, stamp), 43, MUTED)
                c.text(current_x, y+54, _number(score), 61, WHITE, True, 'right')
                if second:
                    expected = row['forecast'] if prediction else row['gain'] if daily else row['speed']
                    c.text(1153, y+54, _number(expected), 61, GOLD if prediction else MINT, True, 'right')
                if details and row['speed'] is not None:
                    c.text(652, y+115, f"时速  +{row['speed']:,}", 39, MUTED, align='right')
                if prediction and row['gain'] is not None:
                    c.text(1153, y+115, f"日增  +{row['gain']:,}", 39, MINT, align='right')
                if separate and row['observed']:
                    c.text(current_x, y+row_height-29, '更新  '+_stamp(region, row['observed']), 38, MUTED, align='right')
            y = header+len(rows)*row_height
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
