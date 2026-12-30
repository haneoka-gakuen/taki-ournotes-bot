# L3
# Input: Comparable event/season series, validated tier counts, player standings.
# Output: Per-board comparison tables and trends; no summing across leagues.
# Pos: Domain / Ranking history.
# Effects: None.
from __future__ import annotations

from .ranking_changes import HOUR
from .ranking_insights import Block, _at, clock, compare_periods, number, signed
from .ranking_scores import DEFAULT_SONG_SCORE_LIMIT


def _percent(value, total):
    return f'{100*value/total:.1f}%' if total else '—'


def _change(current, previous):
    return signed(current-previous if None not in (current, previous) else None)


def _axis(values, label, *, rank=False):
    """One x slot per selected period. A missing period breaks the line."""
    points, gap = [], True
    for i, (_, value) in enumerate(values):
        if value is not None:
            points.append((i, value, gap))
        gap = value is None
    if len(points) < 2:
        return ()
    count = len(values)
    # Space labels uniformly so the final two labels never collide.
    steps = min(4, count-1)
    visible = {round(i*(count-1)/steps) for i in range(steps+1)}
    ticks = tuple(name if i in visible else '' for i, (name, _) in enumerate(values))
    return (Block(label, (), curves=(tuple(points),), bounds=(0, count-1), ticks=ticks, rank_axis=rank),)


def personal_history(periods, arena, *, score_limit=DEFAULT_SONG_SCORE_LIMIT):
    """Compare successive selected editions on the same board, including real absences as gaps."""
    unit = '季' if arena else '期'
    boards = {}
    for index, (period, rows) in enumerate(periods):
        for row in rows:
            key = row.board.band if arena else row.board.music_id
            if key not in boards:
                boards[key] = (row.board.title, {})
            if row.entry and not row.state and not row.entry.source_zero:
                boards[key][1][index] = row.entry
    result = []
    for key, (title, entries) in boards.items():
        ranks = [e.rank for e in entries.values() if e.rank]
        # A one-off challenge song already has its full result in the event card.
        if not ranks or not arena and key and len(entries) == 1:
            continue
        summary = (str(len(ranks)), 'T'+str(min(ranks)), str(sum(r <= 10 for r in ranks)),
                   str(sum(r <= 100 for r in ranks)))
        result.append(Block(title + ' · 历届成绩', ('上榜次数', '最佳名次', '前十', '前百'), (summary,)))
        limit = score_limit if not arena and key else None
        labels, rows = [], []
        for i, (period, _) in enumerate(periods):
            item, prev = entries.get(i), entries.get(i+1)
            name = f'第{period.identity}{unit}'
            labels.append((name, item.rank if item else None))
            if not item:
                continue
            movement = _change(prev.rank, item.rank) if prev else '—'
            diff = _change(item.comparison_score(limit), prev.comparison_score(limit)) if prev else '—'
            rows.append((name, 'T'+str(item.rank) if item.rank else '—', movement, number(item.score), diff))
        result.extend(_axis(list(reversed(labels)), '名次走势', rank=True))
        result.append(Block('与上一期对比' if not arena else '与上一季对比',
                            ('赛季' if arena else '活动', '名次', '升降', 'AP' if arena else '分数', '净增'), tuple(rows)))
    return tuple(result)


def _editions(values, unit, order):
    """Leave selected editions with no observations empty instead of drawing across them."""
    return [(f'第{sid}{unit}', values.get(sid)) for sid in reversed(order or tuple(values))]


def population_blocks(items, region, *, order=()):
    """Each population is a single league, season, observation and threshold scheme."""
    if not items:
        return ()
    totals, values = [], {}
    for i, (sid, at, count, _) in enumerate(items):
        name = f'第{sid}季'
        previous = items[i+1][2] if i+1 < len(items) and items[i+1][0] == sid-1 else None
        values[sid] = count
        totals.append((name, clock(at, region), number(count), _change(count, previous)))
    cols = ('赛季', '观测时间', '人数', '比上季')
    if not any(row[-1] != '—' for row in totals):
        cols, totals = cols[:-1], [row[:-1] for row in totals]
    result = [Block('各季参赛人数' if len(items) > 1 else '参赛人数', cols, tuple(totals))]
    result.extend(_axis(_editions(values, '季', order), '参赛人数走势'))
    for i, (sid, _, count, bins) in enumerate(items):
        if not bins:
            continue
        # Only compare bins with both the same lower and upper boundary.
        old = items[i+1][-1] if i+1 < len(items) and items[i+1][0] == sid-1 else ()
        prev = {(low, old[j-1][0] if j else None): n for j, (low, n) in enumerate(old)}
        rows = []
        for j, (low, n) in enumerate(bins):
            high = bins[j-1][0] if j else None
            band = f'{low:,}–{high-1:,}' if high else f'≥{low:,}'
            rows.append((band, number(n), _percent(n, count), _change(n, prev.get((low, high)))))
        cols = ('段位 AP', '人数', '占比', '比上季')
        if not any(row[-1] != '—' for row in rows):
            cols, rows = cols[:-1], [row[:-1] for row in rows]
        result.append(Block(f'第{sid}季 · 段位分布', cols, tuple(rows)))
    return tuple(result)


def _last(scores):
    return next((t for t in reversed(scores) if scores[t] is not None), None)


def _value(series, at):
    if at is None:
        return None
    return _at(series, at)[1]


def period_blocks(items, positions, region, *, arena, final, day, order=(), people=None):
    """Compare at equal elapsed time unless the user explicitly requests the last observation."""
    if not items:
        return ()
    unit = '季' if arena else '期'
    players = []

    def occupant(period, p, stamp, score):
        person = (people or {}).get(period.identity, {}).get((p, stamp))
        return (person,) if person and person.entry.score == score else ()

    base, first = items[0]
    finish = max((_last(s) or 0 for s in first.values()), default=0)
    elapsed = finish - base.start
    if len(positions) > 1:
        rows = []
        for period, scores in items:
            end = period.start+elapsed
            values, group = [], []
            for p in positions:
                series = scores[p]
                stop = _last(series) if final or day else end
                stamp, score = _at(series, stop) if stop and stop <= period.end else (None, None)
                values.append(number(score))
                group.extend(occupant(period, p, stamp, score))
            players.append(tuple(group))
            rows.append((f'第{period.identity}{unit}', *values))
        label = f'各{unit}末次观测' if final else f'第{day}天' if day else f'开场后 {elapsed//HOUR}h{elapsed%HOUR//60000:02}m'
        return (Block(label + (' · AP' if arena else ' · 总分'),
                      ('赛季' if arena else '活动', *(f'T{p}' for p in positions)), tuple(rows), players=tuple(players)),)
    p = positions[0]
    rows, periods = [], []
    for period, scores in items:
        last = _last(scores[p])
        if last is None:
            continue
        players.append(occupant(period, p, last, scores[p][last]))
        periods.append((period.identity, period.start, last, scores[p]))
        label = f'第{period.identity}{unit}'
        when = period.start + elapsed
        score = _value(scores[p], when) if when <= min(period.end, last+HOUR) else None
        cols = (label, clock(last, region), number(scores[p][last]))
        if not arena:
            cols = (label, period.title, *cols[1:])
        if not final:
            cols += (number(score),)
        rows.append(cols)
    if not periods:
        return ()
    cols = ('赛季',) if arena else ('期数', '活动')
    cols += ('观测时间', '末次 AP' if arena else '末次总分')
    if not final:
        cols += ('同期',)
    result = [Block(f'T{p} · ' + ('各季末次观测' if arena else '各期末次观测'), cols, tuple(rows), players=tuple(players))]
    if final:
        result.extend(_axis(_editions({k: s[t] for k, _, t, s in periods}, unit, order),
                            '末次 AP 走势' if arena else '末次总分走势'))
        return tuple(result)
    for i in range(1, max(2, len(periods)), 4):
        group = [periods[0], *periods[i:i+4]]
        result.extend(compare_periods(group, arena=arena, plot=True))
    return tuple(result)
