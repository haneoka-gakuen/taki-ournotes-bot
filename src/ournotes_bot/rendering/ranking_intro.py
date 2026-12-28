# L3
# Input: A ranking page and its captured event artwork.
# Output: Measured header height and optional Pillow drawing.
# Pos: Rendering / Activity headers for challenge rankings and player observations.
# Effects: Draws only on the supplied canvas. No network or file access.
from datetime import datetime, timedelta, timezone

from .night_board import INK, MUTED, UP, measure, wrap


def _groups(event):
    groups = event.get('boosters', ())
    multiple = any(len(g['items']) > 1 for g in groups)
    for group in groups:
        colors = group['type'] == 'colors'
        unit = (58 if multiple else 76) if colors else (130 if multiple else 232)
        rate = f"+{group['rate']:g}%" if group['rate'] is not None else ''
        items = group['items']
        width = measure(rate, 49, True) + 14 if rate else 0
        yield items, unit, 62 if colors else 94, rate, unit * len(items) + width


def bonus_rows(event):
    rows = []
    for group in _groups(event):
        if not rows or sum(item[-1] + 26 for item in rows[-1]) + group[-1] > 720:
            rows.append([])
        rows[-1].append(group)
    return rows


def draw_bonuses(c, art, rows, x, y, scale):
    for row in rows:
        width = sum(group[-1] for group in row) + (len(row)-1)*26
        factor = scale * min(1, 720 / width)
        left = x + (720*scale - width*factor)/2
        cy = y + 53*scale
        for items, unit, height, rate, _ in row:
            for item in items:
                if item['src']:
                    art(item['src'], left, cy-height*factor/2, (unit-5)*factor, height*factor)
                else:
                    c.text(left + unit*factor/2, cy, item['label'], 44*factor, INK, True, 'center', unit*factor)
                left += unit*factor
            if rate:
                c.text(left+12*factor, cy, rate, 49*factor, '#d6f7fb', True)
                left += (measure(rate, 49, True) + 14)*factor
            left += 26*factor
        y += 106*scale


def intro(page, width, *, c=None, art=None, heading=''):
    """Measure and draw the same rows so long names and multi-target bonuses can wrap."""
    event = page['event']
    scale = width / 1680
    rows = bonus_rows(event)
    front = bool(event['banner'] or rows)
    left = 826 if front else 56
    available = 1624 - left
    title = wrap(event['title'], available, 61, True)
    state = event.get('state', '')
    if 'now' in page and event['start'] and event['end']:
        state = ('尚未开始' if page['now'] < event['start'] else
                 '已结束' if page['now'] > event['end'] else '进行中')
    meta = f"#{event['id']}  挑战演出"
    region = '  '.join(v for v in (page['region'], page['timezone'], state) if v)
    extra = '  '.join(v for v in (page.get('filter'), page.get('pages')) if v)
    context = wrap('  '.join(v for v in (heading, extra) if v), available, 42)
    spec = 60 + len(context)*55 + 90*len(title) + 170
    banner = 308 if event['banner'] else 0
    poster = banner + len(rows)*106
    height = round((max(spec, poster) + 74) * scale)
    if c is None:
        return height
    c.gradient(0, 0, width, height, '#293758', '#222644')
    top = (height - poster*scale)/2
    if banner:
        art(event['banner'], 56*scale, top, 720*scale, banner*scale)
    draw_bonuses(c, art, rows, 56*scale, top+banner*scale, scale)
    y = (height - spec*scale)/2 + 28*scale
    def label(x, value, size, color=INK, bold=False, align='left'):
        c.text(x*scale, y, value, size*scale, color, bold, align)
    label(left, meta, 46, '#d6e6f7', True)
    label(1624, region, 41, MUTED, align='right')
    y += 58*scale
    for line in context:
        label(left, line, 42, UP)
        y += 55*scale
    y += 28*scale
    for line in title:
        label(left, line, 61, INK, True)
        y += 90*scale
    zone = timezone(timedelta(hours=page['zone']))
    for name, key in (('开始', 'start'), ('结束', 'end')):
        stamp = event[key]
        value = datetime.fromtimestamp(stamp/1000, zone).strftime('%Y/%m/%d  %H:%M') if stamp else '时间未知'
        label(left, name, 46, MUTED)
        label(1624, value, 54, INK, True, 'right')
        y += 78*scale
    return height
