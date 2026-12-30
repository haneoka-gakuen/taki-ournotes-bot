# L3
# Input: Scoped scores at verified observation times in milliseconds.
# Output: Shared text and image tables and disconnected line segments.
# Pos: Domain / Ranking comparisons.
# Effects: None.
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .player_watch import Entry
from .ranking_changes import DAY, HOUR
from .regions import REGIONS


@dataclass(frozen=True, slots=True, repr=False)
class Occupant:
    """Public identity from an exact score observation, never a history token."""
    profile: str | None
    entry: Entry
    stamp: int


def occupants_at(owners, scores, start, stop):
    result = []
    for pos, series in scores.items():
        stamp = next((t for t in reversed(series) if start <= t <= stop and series[t] is not None), None)
        person = owners.get((pos, stamp))
        if person and person.entry.score == series[stamp]:
            result.append(person)
    return tuple(result)


@dataclass(frozen=True)
class Block:
    title: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...] = ()
    curves: tuple[tuple[tuple[int, int, bool], ...], ...] = ()
    ticks: tuple[str, ...] = ()
    bounds: tuple[int, int] | None = None
    markers: tuple[tuple[int, int], ...] = ()
    positions: tuple[int, ...] = ()
    rank_axis: bool = False
    include_zero: bool = False
    # Parallel to rows. The header group describes the end of a fixed interval table.
    players: tuple[tuple[Occupant, ...], ...] = field(default=(), repr=False)
    leaders: tuple[Occupant, ...] = field(default=(), repr=False)

    def lines(self):
        yield self.title
        yield '  '.join(self.columns)
        for row in self.rows:
            yield '  '.join(row)


def signed(value):
    return '—' if value is None else f'{value:+,}' if value else '0'


def number(value):
    return '—' if value is None else f'{value:,}'


def clock(stamp, region, fmt='%m/%d %H:%M'):
    return datetime.fromtimestamp(stamp / 1000, REGIONS[region].tz).strftime(fmt)


def _midnight(stamp, region):
    offset = int(REGIONS[region].tz.utcoffset(None).total_seconds() * 1000)
    return (stamp + offset) // DAY * DAY - offset


def _at(series, target):
    # Use only a real observation at or just before the boundary. Never bridge
    # an explicit missing/conflicted observation to reach an older score.
    for t, value in reversed(series.items()):
        if t <= target:
            if target-t <= HOUR:
                return t, value
            break
    return None, None


def _net(series, start, stop):
    a, left = _at(series, start)
    b, right = _at(series, stop)
    return right - left if left is not None and right is not None and a < b else None


def daily_scores(series, start, finish, region, *, unit='AP'):
    if finish is None or series.get(finish) is None:
        return ()
    midnight = _midnight(finish, region)
    prior, value = _at(series, finish - DAY)
    today = _net(series, max(start, midnight), finish)
    yesterday = _net(series, max(start, midnight-DAY), finish-DAY)
    rows = [(clock(finish, region), number(series[finish]), signed(today)),
            (clock(prior, region) if prior is not None else '昨日同期', number(value), signed(yesterday)),
            ('同期差', signed(series[finish]-value if value is not None else None),
             signed(today-yesterday if today is not None and yesterday is not None else None))]
    result = [Block('昨日同期', ('观测时间', unit, '当日净增'), tuple(rows))]
    days = []
    for i in range(6, -1, -1):
        at = midnight-i*DAY
        if at + DAY <= start:
            continue
        end = min(at+DAY, finish)
        change = _net(series, max(start, at), end)
        t, ap = _at(series, end)
        days.append((clock(at, region, '%m/%d'), number(ap if t and t >= at else None), signed(change)))
    result.append(Block('近七日每日净增', ('日期', '截至当时 ' + unit, '净增 ' + unit), tuple(days)))
    return tuple(result)


def compare_periods(periods, *, arena, plot=False):
    """Align elapsed time from opening. Never compare a shorter period past its end."""
    if not periods:
        return ()
    unit = '季' if arena else '期'
    names = tuple(f'第{key}{unit}' for key, *_ in periods)
    length = max((end-start for _, start, end, _ in periods), default=0)
    if length <= 0:
        return ()
    blocks = []
    if not arena or plot:
        paths = []
        for _, start, end, scores in periods:
            points = []
            previous = None
            for t, score in scores.items():
                if score is None:
                    previous = None
                elif start <= t <= end:
                    points.append((t-start, score, previous is None or t-previous > HOUR))
                    previous = t
            paths.append(tuple(points))
        if any(paths):
            scale, suffix = ((HOUR, 'h') if length >= 4*HOUR else
                             (60_000, 'm') if length >= 240_000 else (1000, 's'))
            labels = tuple(f'{round(length*i/4/scale)}{suffix}' for i in range(5))
            blocks.append(Block('开场后走势', names, curves=tuple(paths), ticks=labels, bounds=(0, length)))
    rows, diffs = [], []
    # The last day uses the anchor's actual elapsed time, even before closing.
    _, base, through, _ = periods[0]
    for d in range(0, min(length, through-base), DAY):
        elapsed = min(d+DAY, through-base)
        daily, values = [], []
        for _, start, end, series in periods:
            stop = start + elapsed
            daily.append(signed(_net(series, start+d, stop) if stop <= end else None))
            values.append(_at(series, stop)[1] if stop <= end else None)
        label = f'第{d//DAY+1}天' if elapsed == d+DAY else f'{elapsed//HOUR}h{elapsed%HOUR//60000:02}m'
        rows.append((label, *daily))
        diffs.append((label, number(values[0]), *(signed(v-values[0] if v is not None and values[0] is not None
                                                        else None) for v in values[1:])))
    if rows:
        blocks.append(Block('开场后每日净增', ('进度', *names), tuple(rows)))
        if len(names) > 1:
            blocks.append(Block(f'同期差 · 对比{names[0]}', ('进度', *names), tuple(diffs)))
    return tuple(blocks)
