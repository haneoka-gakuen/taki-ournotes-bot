# L3
# Input: Validated rank series or scoped player frames, selected local window.
# Output: Tables and curves with explicit missing values for ranking replies.
# Pos: Domain / Fixed-position and player-specific ranking statistics.
# Effects: None.
from __future__ import annotations

from itertools import pairwise

from .ranking_changes import DAY, HOUR
from .ranking_insights import Block, clock, daily_scores, number, signed
from .watch_activity import MAX_INTERVALS, MAX_PAIR, MINUTE, _average, _speed_summary, elapsed_time


def _rate(delta, elapsed):
    if delta is None or elapsed < MINUTE:
        return '—'
    return _average(delta * HOUR, elapsed)


def _ticks(start, end, region):
    fmt = '%m/%d' if end-start >= 4*DAY else '%m/%d %H:%M' if end-start >= DAY else (
        '%H:%M:%S' if end-start < 4*MINUTE else '%H:%M')
    count = 3 if fmt == '%m/%d %H:%M' else 5
    return tuple(clock(start + (end-start)*i//(count-1), region, fmt) for i in range(count))


def _pair(series, start, end):
    """A cutoff is a position. Its occupants at the two endpoints may differ."""
    before = next((t for t in series if t >= start), None)
    after = next((t for t in reversed(series) if t <= end), None)
    if before is None or after is None or before >= after:
        return None, 0
    slack = min(5*MINUTE, (end-start)//5)
    if before-start > slack or end-after > slack:
        return None, 0
    a, b = series[before], series[after]
    return (b-a if None not in (a, b) else None), after-before


def cutoff_rates(scores, start, end):
    return tuple(_rate(*_pair(series, start, end)) for series in scores.values())


def _interval(a, b, region, dates, *, seconds=False):
    fmt = '%H:%M:%S' if seconds or b-a < MINUTE else '%H:%M'
    return (clock(a, region, '%m/%d ') if dates else '') + clock(a, region, fmt) + '–' + clock(b, region, fmt)


def cutoff_changes(scores, start, end, region):
    changes = {}
    for rank, series in scores.items():
        times = sorted(t for t in series if start <= t <= end)
        for a, b in pairwise(times):
            if b-a <= MAX_PAIR and series[a] is not None and series[b] is not None:
                changes.setdefault((b, a), {})[rank] = signed(series[b]-series[a])
    if not changes:
        return ()
    intervals = sorted(changes, reverse=True)[:MAX_INTERVALS]
    seconds = len({(a//MINUTE, b//MINUTE) for b, a in intervals}) < len(intervals)
    dates = clock(start, region, '%m/%d') != clock(end, region, '%m/%d')
    rows = tuple((_interval(a, b, region, dates, seconds=seconds),
                  *(changes[b, a].get(p, '—') for p in scores)) for b, a in intervals)
    title = '相邻观测 · AP 变化'
    if len(changes) > MAX_INTERVALS:
        title += f' · 最近 {MAX_INTERVALS} 段'
    return (Block(title, ('观测区间', *(f'T{p}' for p in scores)), rows),)


def player_keys(frames, selected, include_all):
    keys = list(dict.fromkeys(k for _, k in sorted(selected.items())))
    if include_all:
        seen = set(keys)
        for f in reversed(frames):
            if f.unreliable:
                continue
            for key, row in sorted(f.rows.items(), key=lambda pair: pair[1].position or 101):
                if key not in seen and row.position and row.position <= 10:
                    keys.append(key)
                    seen.add(key)
    return keys


def _score(frame, key):
    if not frame.unreliable and (row := frame.rows.get(key)):
        return row.comparison_score()
    return None


def _label(frames, key, ordinal):
    last = frames[-1].rows.get(key)
    if last and last.position:
        return f'T{last.position}'
    return f'离榜 {ordinal}'


def _player_row(frames, key, ordinal):
    first, last = frames[0], frames[-1]
    a, b = _score(first, key), _score(last, key)
    diff = b-a if None not in (a, b) and first.stamp < last.stamp else None
    name = next((s.rows[key].name for s in reversed(frames) if key in s.rows and s.rows[key].name), '—')
    return (_label(frames, key, ordinal), name, number(b), signed(diff), _rate(diff, last.stamp-first.stamp))


def _groups(keys):
    # Keep near-equal widths on every page, including one extra player at the cutoff.
    count = (len(keys)+5)//6
    width, extra = divmod(len(keys), count)
    i = 0
    for n in range(count):
        j = i + width + (n < extra)
        yield i, j
        i = j


def player_tables(frames, selected, region, *, include_all, intervals, race=False, reference=None, detail=False):
    """Only a player observed on both sides contributes to a gain or a change in the gap."""
    if len(frames) < 2 or not selected:
        return ()
    keys = player_keys(frames, selected, include_all)
    start, end = frames[0].stamp, frames[-1].stamp
    title = clock(start, region) + '–' + clock(end, region, '%m/%d %H:%M' if end-start >= DAY else '%H:%M')
    summary = tuple(_player_row(frames, k, i) for i, k in enumerate(keys, 1))
    blocks = [Block(title, ('位置', '昵称', '当前 AP', '净增 AP', '时速 AP/h'), summary)]
    if intervals:
        dates = clock(start, region, '%m/%d') != clock(end, region, '%m/%d')
        for i, j in _groups(keys):
            group = keys[i:j]
            rows = []
            for a, b in pairwise(frames[-MAX_INTERVALS-1:]):
                changes = []
                for k in group:
                    left, right = _score(a, k), _score(b, k)
                    valid = not a.truncated and b.stamp-a.stamp <= MAX_PAIR
                    changes.append(signed(right-left if valid and None not in (left, right) else None))
                rows.append((_interval(a.stamp, b.stamp, region, dates), *changes))
            title = '相邻观测 · AP 变化'
            if len(frames) > MAX_INTERVALS+1:
                title += f' · 最近 {MAX_INTERVALS} 段'
            blocks.append(Block(title, ('观测区间', *(row[0] for row in summary[i:j])), tuple(reversed(rows))))
    if race and (detail or reference):
        target_label = next((row[0] for k, row in zip(keys, summary) if k == reference), '指定玩家')
        label = '对比 ' + target_label if reference else '对比末次上一名'
        data, paths = [], []
        for key, row in zip(keys, summary):
            current = frames[-1].rows.get(key)
            other = reference or (selected.get(current.position-1) if current and current.position else None)
            if other == key:
                other = None
            first, last = (_score(f, key) for f in (frames[0], frames[-1]))
            p, q = (_score(f, other) for f in (frames[0], frames[-1]))
            diff = last-q if None not in (last, q) else None
            chase = diff-(first-p) if None not in (diff, first, p) else None
            changes, path = [], []
            previous = last_change = None
            links = 0
            for f in frames:
                value = _score(f, key)
                if value is None:
                    previous = last_change = None
                    continue
                connect = previous and not previous.truncated and 0 < f.stamp-previous.stamp <= MAX_PAIR
                if connect:
                    links += 1
                    if value != path[-1][1]:
                        changes.append(f.stamp)
                        last_change = f.stamp
                else:
                    last_change = None
                path.append((f.stamp, value, not connect))
                previous = f
            data.append((row[0], signed(diff), signed(chase), str(len(changes)) if links else '—',
                         elapsed_time(end-last_change) if last_change is not None else '—'))
            paths.append(tuple(path))
        blocks.append(Block(label, ('位置', '分差', '追分', '变分次数', '距上次变分'), tuple(data)))
        if detail:
            for i, j in _groups(keys):
                blocks.append(Block('选手 AP 走势', tuple(r[0] for r in summary[i:j]),
                                    curves=tuple(paths[i:j]), bounds=(start, end), ticks=_ticks(start, end, region)))
    if intervals or include_all:
        blocks.extend(_speed_summary(frames, selected, region)[1:])
    return tuple(blocks)


def position_blocks(scores, start, end, region, *, arena=True, opening=None, owners=None):
    unit = 'AP' if arena else '分数'
    rows, paths, players = [], [], []
    previous = previous_at = None
    for p, series in scores.items():
        path = []
        prior = None
        for at, score in series.items():
            if not start <= at <= end:
                continue
            if score is None:
                prior = None
                continue
            path.append((at, score, prior is None or at-prior > HOUR))
            prior = at
        paths.append(tuple(path))
        value = path[-1][1] if path else None
        person = (owners or {}).get((p, path[-1][0])) if path else None
        players.append((person,) if person and person.entry.score == value else ())
        gap = previous-value if value is not None and previous is not None and path[-1][0] == previous_at else None
        delta, elapsed = _pair(series, start, end)
        rows.append((f'T{p}', number(value), signed(delta), _rate(delta, elapsed), number(gap)))
        previous, previous_at = value, path[-1][0] if path else None
    if not any(paths):
        return ()
    fmt = '时速 AP/h' if arena else '时速'
    cols = ('档位', unit, '净增', fmt, '距上档')
    chart = Block('档线走势', tuple(r[0] for r in rows), curves=tuple(paths),
                  bounds=(start, end), ticks=_ticks(start, end, region), positions=tuple(scores))
    title = clock(start, region) + '–' + clock(end, region)
    result = [Block(title, cols, tuple(rows), players=tuple(players)), chart]
    if len(scores) == 1:
        series = next(iter(scores.values()))
        result.extend(daily_scores(series, opening or start, paths[0][-1][0], region, unit=unit))
    return tuple(result)
