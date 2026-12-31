# L3
# Input: Display-safe ranking tables and measured paths.
# Output: Shared night-board sections for HTML and Pillow layouts.
# Pos: Rendering / Ranking comparisons.
# Effects: Local font metrics and lossless in-memory artwork only.
from __future__ import annotations

from math import ceil

from ..domain.ranking_insights import clock
from .night_board import BASE, CYAN, DOWN, INK, LINE, MUTED, PALETTE, RAIL, ROW, UP, Sheet, measure, tones, wrap
from .ranking_html_assets import attach
from .ranking_identity import draw_identity, identity_layout
from .ranking_pillow import _Artwork

WIDTH = 1680
_BODY = WIDTH - 80
_SIZE = 42
_STEP = 62
_PLAYER_LEFT = 248
_SCORE_RIGHT = 1624
_METRIC_WIDTH = _SCORE_RIGHT - _PLAYER_LEFT
_GROUP_HEAD = 72


def _columns(block):
    columns = list(zip(block.columns, *block.rows))
    # Keep the same rank columns aligned across leagues, regardless of digit count.
    if block.columns[0] == '观测区间' and len(columns) > 1:
        lead = 470 if any('/' in value for value in columns[0]) else 340
        lead = max(lead, ceil(max(measure(value, _SIZE, True) for value in columns[0])) + 48)
        return (lead,) + ((_BODY-lead)/(len(columns)-1),)*(len(columns)-1)
    if block.columns == ('位置', '昵称', '当前 AP', '净增 AP', '时速 AP/h'):
        return 190, 512, 296, 281, 321
    if block.columns[0] in ('赛季', '活动') and all(c.startswith('T') for c in block.columns[1:]):
        return (200,) + (1400/(len(columns)-1),)*(len(columns)-1)
    widths = [max(154, ceil(max(measure(v, _SIZE, True) for v in col))+48) for col in columns]
    # Give long titles and nicknames the remaining space, then wrap at full size.
    remaining = _BODY
    for index, i in enumerate(sorted(range(len(widths)), key=widths.__getitem__)):
        widths[i] = min(remaining//(len(widths)-index), widths[i])
        remaining -= widths[i]
    bonus = remaining / len(widths)
    return tuple(bonus+w for w in widths)


def _group(block, i):
    if not i:
        return block.leaders
    return block.players[i-1] if i <= len(block.players) else ()


def _inline(block):
    return bool(block.players) and (block.columns[0] == '档位' or block.columns[:2] == ('位置', '昵称'))


def _grouped(block):
    # The five-league pace matrix remains a compact, comparable table. Known
    # identities follow it by league instead of breaking every numeric row.
    return bool(block.players) and block.columns[0] == '乐队'


def _metric_rails(block, offset):
    """Use the same label/number rails for every player in the block."""
    labels = block.columns[offset+1:]
    groups, line, width = [], [], 0
    for k, label in enumerate(labels, offset+1):
        need = ceil(measure(label, 42) + max(measure(row[k], 45, True) for row in block.rows)) + 76
        if line and width + need > _METRIC_WIDTH:
            groups.append(line)
            line, width = [], 0
        line.append((label, k, need))
        width += need
    if line:
        groups.append(line)
    return tuple(tuple((label, k, need+max(0, _METRIC_WIDTH-sum(w for _, _, w in group))/len(group))
                       for label, k, need in group) for group in groups)


def _profile_rows(block, index, prepare=None):
    for person in _group(block, index):
        entry = person.entry
        # Reserve the full layout during pagination, before resolving optional assets.
        detail = entry.detail or {}
        row = prepare(person) if prepare else dict(
            name=entry.name, profileId=person.profile, playerLevel=9999 if detail.get('rankExp') is not None else None,
            totalPower=detail.get('totalPower'), thumbnail=bool(detail.get('profileCard')),
            favorite={'art': detail.get('favoriteMemberCardId')})
        box = identity_layout(row, 910, size=52, separate_uid=_inline(block))
        wide = not _inline(block) and measure(f'{entry.score:,} AP', 55, True) > 450
        yield person, row, box, box[0]+28+(78 if wide else 0)


def _table(block, prepare=None):
    widths = _columns(block)
    rows = []
    if _inline(block):
        offset = 2 if block.columns[1] == '昵称' else 1
        rows.append(((), 84))
        rails = _metric_rails(block, offset)
        for i, row in enumerate(block.rows, 1):
            info = next(_profile_rows(block, i, prepare), None)
            label = row[1] if offset == 2 and row[1] != '—' else ''
            fallback = wrap(label, 910, 52, True)
            height = info[-1] if info else max(96, len(fallback)*64+24)
            metrics = tuple(tuple((label, row[k], width) for label, k, width in line) for line in rails)
            score = row[offset]
            extra = 78 if measure(score, 55, True) > 450 else 0
            rows.append(((row[0], fallback, info, score, metrics, extra), height+len(metrics)*68+extra+10))
        return (offset,), rows
    for row in (block.columns, *block.rows):
        cells = [wrap(v, w-28, _SIZE, True) or ('',) for w, v in zip(widths, row)]
        people = list(_profile_rows(block, len(rows), prepare))
        extra = sum(h for *_, h in people)
        if people and rows and _grouped(block):
            extra += _GROUP_HEAD
        rows.append((cells, _STEP*max(map(len, cells))+20+extra))
    return widths, rows


def _chart(c, block, y):
    values = [v for path in block.curves for _, v, _ in path]
    if not values:
        return
    low, high = min(values), max(values)
    if block.include_zero:
        low, high = min(low, 0), max(high, 0)
    if high == low:
        low = max(1, low-1) if block.rank_axis else low-1
        high += 1
    begin, end = block.bounds
    colors = tuple(tones(block.positions).values()) if block.positions else PALETTE
    for i, name in enumerate(block.columns):
        x = 58 + i * (1560 / len(block.columns))
        c.rect(x, y+20, x+16, y+60, colors[i])
        c.text(x+32, y+40, name, 42, INK, True)
    top = y + (122 if block.columns else 48)
    left = max(220, 64+max(measure(f'{v:,}', 40) for v in (low, high)))
    right = 1540

    def coord(t, value):
        x = left+(right-left)*(t-begin)/max(1, end-begin)
        return x, top+342*((value-low) if block.rank_axis else (high-value))/(high-low)

    for v in sorted({low, high, 0 if low < 0 < high else (low+high)//2}):
        _, at = coord(begin, v)
        c.line(left, at, right, MUTED if v == 0 else LINE, 3)
        c.text(left-22, at, ('T' if block.rank_axis else '') + f'{v:,}', 40, MUTED, align='right')
    for i, label in enumerate(block.ticks):
        x = left+(right-left)*i/(len(block.ticks)-1)
        c.text(x, top+403, label, 40, MUTED, align='center')
    for i, path in enumerate(block.curves):
        color = colors[i] if block.columns else CYAN
        previous = None
        for j, (t, value, broken) in enumerate(path):
            x, at = coord(t, value)
            # Only fixed ranks span missing reports. Player paths keep their breaks.
            if previous and (block.positions or not broken):
                c.draw.line(c.xy(*previous, x, at), color, max(1, c.px(6)))
            if broken or j == len(path)-1 or path[j+1][2]:
                c.draw.ellipse(c.xy(x-9, at-9, x+9, at+9), color)
            previous = x, at
    for t, gap in block.markers:
        x, at = coord(t, gap)
        c.draw.ellipse(c.xy(x-13, at-13, x+13, at+13), PALETTE[0 if gap > 0 else 1], BASE, 3)


def _draw_positions(c, block, offset, rows, y, art, region, observed):
    c.rect(0, y, WIDTH, y+84, RAIL)
    c.text(54, y+42, block.columns[0], 43, MUTED)
    c.text(_PLAYER_LEFT, y+42, '末次玩家' if offset == 1 else '玩家', 43, MUTED)
    c.text(_SCORE_RIGHT, y+42, block.columns[offset], 43, MUTED, align='right')
    y += 84
    for i, ((position, fallback, info, score, metrics, extra), height) in enumerate(rows[1:]):
        if i % 2:
            c.rect(0, y, WIDTH, y+height, ROW)
        body = height - len(metrics)*68 - 10 - extra
        cy = y+body/2
        if info:
            _draw_people(c, [info], art, y, region, observed=observed, score=score, extra=extra)
        else:
            c.text(54, cy, position, 46, CYAN, True)
            c.paragraph(_PLAYER_LEFT, cy, fallback, 52, 64, INK, True)
            c.text(_SCORE_RIGHT, y+body+34 if extra else cy, score, 55, INK, True, 'right')
        y += body+extra
        for fields in metrics:
            x = _PLAYER_LEFT
            for label, value, width in fields:
                c.text(x, y+30, label, 42, MUTED)
                color = UP if value.startswith('+') else DOWN if value.startswith('-') else MUTED if value == '—' else INK
                c.text(x+width-44, y+30, value, 45, color, True, align='right')
                x += width
            y += 68
        y += 10


def _draw_table(c, block, widths, rows, y, prepare, art, region, unit, observed, band_stamps):
    if _inline(block):
        return _draw_positions(c, block, widths[0], rows, y, art, region, observed)
    grouped = _grouped(block)
    details = []
    for i, (cells, height) in enumerate(rows):
        people = list(_profile_rows(block, i, prepare))
        extra = sum(h for *_, h in people)
        if people and i and grouped:
            extra += _GROUP_HEAD
        cell_height = height - extra
        if not i or i % 2 == 0:
            c.rect(0, y, WIDTH, y+(cell_height if grouped else height), RAIL if not i else ROW)
        if not i and people:
            c.rect(0, y, WIDTH, y+extra, BASE)
            _draw_people(c, people, art, y, region, unit=unit, observed=observed)
            y += extra
        x = 40
        for k, (cell, w) in enumerate(zip(cells, widths)):
            value = cell[0]
            center = len(block.rows) == 1 and block.columns[0] in ('累计时长', '涨分次数')
            left = k == 0 or block.columns[k] in ('昵称', '活动', '观测时间', '变动')
            tone = MUTED if not i or value == '—' else (
                UP if value.startswith('+') else DOWN if value.startswith('-') else INK)
            c.paragraph(x+w/2 if center else x+14 if left else x+w-14, y+cell_height/2, cell, _SIZE, _STEP, tone,
                        bool(i), 'center' if center else 'left' if left else 'right')
            x += w
        y += cell_height
        if i and people:
            if grouped:
                details.append((block.rows[i-1][0], people, extra))
            else:
                _draw_people(c, people, art, y, region, unit=unit, observed=observed)
                y += extra
    for title, people, extra in details:
        c.line(40, y+2, WIDTH-40, LINE, 2)
        c.text(54, y+_GROUP_HEAD/2, title, 43, CYAN, True)
        y += _GROUP_HEAD
        # The companion table already provides each league's observation.
        # A rank with a different endpoint keeps its own timestamp.
        band_stamp = band_stamps.get(title)
        matching = next((p.stamp for p, *_ in people
                         if clock(p.stamp, region, '%m/%d %H:%M:%S') == band_stamp), observed)
        _draw_people(c, people, art, y, region, unit=unit, observed=matching, striped=True)
        y += extra - _GROUP_HEAD


def _draw_people(c, group, art, y, region, *, score=None, extra=0, unit='', observed=None, striped=False):
    for i, (person, row, box, height) in enumerate(group):
        if striped and i % 2:
            c.rect(0, y, WIDTH, y+height, ROW)
        entry = person.entry
        value = score if score is not None else f'{entry.score:,} {unit}'.strip()
        below = score is None and measure(f'{entry.score:,} AP', 55, True) > 450
        cy = y + (height - (78 if below else 0))/2
        p, rank = entry.position, entry.rank
        if p == rank or rank in (1, 2, 3):
            c.place(129, cy, p, rank, INK, width=158, size=45)
        else:
            # Unlike the song board's rank column, this rail describes the
            # requested position; a shared non-podium badge would hide T5
            # when, for example, its displayed rank is 4.
            tied = rank is not None and rank != p
            c.text(129, cy-23 if tied else cy, f'T{p}', 43, INK, True, 'center')
            if tied:
                c.text(129, cy+30, f'并列 {rank}', 37, MUTED, align='center')
        draw_identity(c, art, row, box, _PLAYER_LEFT, 1158, cy)
        # The section heading already gives the observation. Only a different
        # endpoint needs a timestamp on the player's row.
        different_stamp = observed != person.stamp
        score_y = y+height-44 if below else y+height+34 if extra else cy-26 if different_stamp else cy
        c.text(_SCORE_RIGHT, score_y, value, 55, INK, True, 'right')
        if different_stamp:
            c.text(_SCORE_RIGHT, cy if extra or below else cy+35, clock(person.stamp, region, '%m/%d %H:%M'), 42, MUTED, align='right')
        y += height


def layout(blocks, prepare=None):
    sections = []
    for block in blocks:
        if block.curves:
            sections.append((block, None, None, 688 if block.columns else 614))
        elif block.rows:
            widths, rows = _table(block, prepare)
            sections.append((block, widths, rows, 126 + sum(height for _, height in rows)))
    return sections


def draw(c, sections, top, prepare=None, art=None, region=None, unit='', observed=None):
    band_stamps = {band: stamp for b, *_ in sections if b.columns == ('乐队', '末次观测')
                   for band, stamp in b.rows}
    for block, widths, rows, height in sections:
        c.rect(0, top, WIDTH, top+height, BASE)
        c.line(40, top+1, WIDTH-40, LINE, 3)
        c.text(52, top+55, block.title, 46, CYAN, True)
        if rows:
            _draw_table(c, block, widths, rows, top+106, prepare, art, region, unit, observed, band_stamps)
        else:
            _chart(c, block, top+106)
        top += height


def artwork(blocks, files, *, prepare=None, region=None, media=None, unit='', observed=None):
    sections = layout(blocks, prepare)
    height = sum(s[-1] for s in sections)
    if not height:
        return {}
    canvas = Sheet(height, width=WIDTH)
    try:
        draw(canvas, sections, 0, prepare, _Artwork(media or {}, {}), region, unit, observed)
        return dict(insights=attach(files, canvas.image), insightHeight=height)
    finally:
        canvas.image.close()


def overview_artwork(result, files, window):
    """Small multiples keep close AP cutoffs distinct without inventing observations."""
    trends = [t for t in result.trends if t.kind == 'day']
    start, end = window
    paths = {t.position: [p for p in t.points if start <= p.observed_ms <= end] for t in trends}
    if not paths or start >= end:
        return {}

    colors = tones(paths)
    cells = []
    widest = 1
    for rank, line in paths.items():
        if len(line) < 2:
            cells.append((rank, (), None, None, '—'))
            continue
        low, high = min(p.ap for p in line), max(p.ap for p in line)
        label = f'{low:,}–{high:,}' if high != low else f'{low:,}'
        widest = max(widest, measure(label, 40) + measure(f'T{rank}', 43, True) + 85)
        cells.append((rank, line, low, high, label))
    columns = min(2 if len(cells) in (2, 4) else 3, max(1, int(_BODY // widest)), len(cells))
    width, step = _BODY / columns, 258
    height = 36 + step * ceil(len(cells) / columns)
    c = Sheet(height, width=WIDTH)
    try:
        c.line(40, 1, WIDTH-40, LINE, 3)
        for i, (rank, line, low, high, label) in enumerate(cells):
            y = 16 + i // columns * step
            left = 40 + i % columns * width
            right = left + width
            left += 30
            right -= 30
            color = colors[rank]
            c.text(left, y+47, f'T{rank}', 43, color, True)
            c.text(right, y+47, label, 40, INK, align='right')
            if not line:
                continue
            for dy in (100, 162, 224):
                c.line(left, y+dy, right, LINE, 2)
            previous = None
            for j, point in enumerate(line):
                x = left + (right-left)*(point.observed_ms-start)/(end-start)
                at = y + (162 if high == low else 100 + (high-point.ap)*124/(high-low))
                if previous:
                    c.draw.line(c.xy(*previous, x, at), color, c.px(6))
                if j == 0 or point.break_before or j == len(line)-1 or line[j+1].break_before:
                    c.draw.ellipse(c.xy(x-8, at-8, x+8, at+8), color)
                previous = x, at
        return dict(insights=attach(files, c.image), insightHeight=height)
    finally:
        c.image.close()
