# L3
# Input: Display-safe ranking tables and measured paths.
# Output: Shared night-board sections for HTML and Pillow layouts.
# Pos: Rendering / Ranking comparisons.
# Effects: Local font metrics and lossless in-memory artwork only.
from __future__ import annotations

from math import ceil

from .night_board import BASE, CYAN, DOWN, INK, LINE, MUTED, PALETTE, RAIL, ROW, UP, Sheet, measure, wrap
from .ranking_html_assets import attach

WIDTH = 1680
_BODY = WIDTH - 80
_SIZE = 42
_STEP = 62


def _columns(block):
    columns = list(zip(block.columns, *block.rows))
    widths = [max(154, ceil(max(measure(v, _SIZE, True) for v in col))+48) for col in columns]
    # Give long titles and nicknames the remaining space, then wrap at full size.
    remaining = _BODY
    for index, i in enumerate(sorted(range(len(widths)), key=widths.__getitem__)):
        widths[i] = min(remaining//(len(widths)-index), widths[i])
        remaining -= widths[i]
    bonus = remaining / len(widths)
    return tuple(bonus+w for w in widths)


def _table(block):
    widths = _columns(block)
    rows = []
    for row in (block.columns, *block.rows):
        cells = [wrap(v, w-28, _SIZE, True) or ('',) for w, v in zip(widths, row)]
        rows.append((cells, _STEP*max(map(len, cells))+20))
    return widths, rows


def _chart(c, block, y):
    values = [v for path in block.curves for _, v, _ in path]
    if not values:
        return
    low, high = min(values), max(values)
    if not block.columns:
        low, high = min(low, 0), max(high, 0)
    if high == low:
        low -= 1
        high += 1
    begin, end = block.bounds
    for i, name in enumerate(block.columns):
        x = 58 + i * (1560 / len(block.columns))
        c.rect(x, y+20, x+16, y+60, PALETTE[i])
        c.text(x+32, y+40, name, 42, INK, True)
    top = y + (122 if block.columns else 48)
    left = max(220, 64+max(measure(f'{v:,}', 40) for v in (low, high)))
    right = 1540

    def coord(t, value):
        x = left+(right-left)*(t-begin)/max(1, end-begin)
        return x, top+342*(high-value)/(high-low)

    for v in sorted({low, high, 0 if low < 0 < high else (low+high)//2}):
        _, at = coord(begin, v)
        c.line(left, at, right, MUTED if v == 0 else LINE, 3)
        c.text(left-22, at, f'{v:,}', 40, MUTED, align='right')
    for i, label in enumerate(block.ticks):
        x = left+(right-left)*i/(len(block.ticks)-1)
        c.text(x, top+403, label, 40, MUTED, align='center')
    for i, path in enumerate(block.curves):
        color = PALETTE[i] if block.columns else CYAN
        previous = None
        for j, (t, value, broken) in enumerate(path):
            x, at = coord(t, value)
            if previous and not broken:
                c.draw.line(c.xy(*previous, x, at), color, max(1, c.px(6)))
            if broken or j == len(path)-1 or path[j+1][2]:
                c.draw.ellipse(c.xy(x-9, at-9, x+9, at+9), color)
            previous = x, at
    for t, gap in block.markers:
        x, at = coord(t, gap)
        c.draw.ellipse(c.xy(x-13, at-13, x+13, at+13), PALETTE[0 if gap > 0 else 1], BASE, 3)


def _draw_table(c, block, widths, rows, y):
    for i, (cells, height) in enumerate(rows):
        if not i or i % 2 == 0:
            c.rect(0, y, WIDTH, y+height, RAIL if not i else ROW)
        x = 40
        for k, (cell, w) in enumerate(zip(cells, widths)):
            value = cell[0]
            center = len(block.rows) == 1 and block.columns[0] in ('累计时长', '涨分次数')
            left = k == 0 or block.columns[k] in ('昵称', '活动', '观测时间', '变动')
            tone = MUTED if not i or value == '—' else (
                UP if value.startswith('+') else DOWN if value.startswith('-') else INK)
            c.paragraph(x+w/2 if center else x+14 if left else x+w-14, y+height/2, cell, _SIZE, _STEP, tone,
                        bool(i), 'center' if center else 'left' if left else 'right')
            x += w
        y += height


def layout(blocks):
    sections = []
    for block in blocks:
        if block.curves:
            sections.append((block, None, None, 688 if block.columns else 614))
        elif block.rows:
            widths, rows = _table(block)
            sections.append((block, widths, rows, 126 + sum(height for _, height in rows)))
    return sections


def draw(c, sections, top):
    for block, widths, rows, height in sections:
        c.rect(0, top, WIDTH, top+height, BASE)
        c.line(40, top+1, WIDTH-40, LINE, 3)
        c.text(52, top+55, block.title, 46, CYAN, True)
        if rows:
            _draw_table(c, block, widths, rows, top+106)
        else:
            _chart(c, block, top+106)
        top += height


def artwork(blocks, files):
    sections = layout(blocks)
    height = sum(s[-1] for s in sections)
    if not height:
        return {}
    canvas = Sheet(height, width=WIDTH)
    try:
        draw(canvas, sections, 0)
        return dict(insights=attach(files, canvas.image), insightHeight=height)
    finally:
        canvas.image.close()
