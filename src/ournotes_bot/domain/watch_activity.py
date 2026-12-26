# L3
# Input: Verified AP frames of one Arena season and band, in observation order.
# Output: Per-profile hourly changes, observed intervals and fixed-player top ten tables.
# Pos: Domain / Personal standings. No storage, requests or extrapolated scores.
# Effects: None.
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from itertools import pairwise

from .ranking_changes import HOUR
from .regions import REGIONS

MINUTE = 60_000
MAX_PAIR = 15 * MINUTE
SESSION_GAP = 25 * MINUTE
WINDOWS = (1, 3, 12, 24)
MAX_INTERVALS = 72


@dataclass(frozen=True)
class Measurement:
    metrics: tuple[tuple[str, str], ...] = ()
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    dots: tuple[tuple[int, int], ...] = ()
    bounds: tuple[int, int] | None = None
    limited: bool = False


def _signed(n):
    return f'{n:+,}' if n else '0'


def _average(numerator, denominator, *, exact_half=False):
    """Round without converting exact scores to binary floats. Preserve small non-zero rates."""
    if not numerator:
        return '0'
    value = Decimal(numerator) / denominator
    step = '0.01' if abs(value) < 1 else '0.1' if exact_half or abs(value) < 10 else '1'
    rounded = value.quantize(Decimal(step), rounding=ROUND_HALF_UP)
    if not rounded:
        return '+<0.01' if numerator > 0 else '-<0.01'
    return f'{rounded:+,f}'.rstrip('0').rstrip('.') if step != '1' else _signed(int(rounded))


def _clock(stamp, region, fmt):
    return datetime.fromtimestamp(stamp / 1000, REGIONS[region].tz).strftime(fmt)


def _interval(a, b, region, *, date):
    start = _clock(a, region, '%m/%d %H:%M:%S')
    end = _clock(b, region, '%m/%d %H:%M:%S')
    if date and start[:5] != end[:5]:
        return start + '–' + end
    return (start if date else start[6:]) + '–' + end[6:]


def _elapsed(ms):
    minutes, seconds = divmod(ms // 1000, 60)
    return f'{minutes // 60}:{minutes % 60:02}:{seconds:02}' if ms >= 1000 else '<1秒'


def samples(frames, profile, period):
    """Keep missing rows as breaks. Never move an archive confirmation to the closing instant."""
    if period.start is None or period.end is None:
        return []
    points = []
    for i, frame in enumerate(frames):
        if not period.start <= frame.stamp <= period.end:
            continue
        item = frame.rows.get(profile)
        value = item.comparison_score() if item and item.score > 0 else None
        previous = frames[i - 1] if i else None
        if (frame.legacy_archive or frame.unreliable or previous and frame.stamp <= previous.stamp
                or i + 1 < len(frames) and frames[i + 1].stamp <= frame.stamp):
            value = None
        points.append((frame.stamp, value, bool(previous and previous.truncated)))
    return points


def rates(points, observed):
    """Window starts must precede the target by at most one five-minute poll."""
    def rate(index):
        stamp, score, _ = points[index]
        return _average((finish - score) * HOUR, end - stamp)

    cells = [('变化时速', 'AP/h')]
    if not points or points[-1][0] != observed:
        points = []
    end, finish, _ = points[-1] if points else (None, None, False)
    # Only valid endpoints in the latest uninterrupted run qualify. Unlike individual
    # changes, the net between two real endpoints needs no intermediate interpolation.
    first = len(points)
    for i in reversed(range(len(points))):
        if points[i][1] is None:
            break
        first = i
        if points[i][2] or i and points[i][0] - points[i-1][0] > MAX_PAIR:
            break
    elapsed = end - points[-2][0] if len(points) - first >= 2 else 0
    cells.append(('最近两次', rate(-2) if MINUTE <= elapsed <= MAX_PAIR else '暂无'))
    for hours in WINDOWS:
        value = '暂无'
        if first < len(points):
            target = end - hours * HOUR
            index = bisect_right(points, target, lo=first, key=lambda point: point[0]) - 1
            if index >= first and target - points[index][0] <= 5 * MINUTE:
                value = rate(index)
        cells.append((f'近 {hours} 小时', value))
    return Measurement(tuple(cells))


def _delta(left, right):
    start, before, _ = left
    end, after, broken = right
    if broken or before is None or after is None or not 0 < end - start <= MAX_PAIR:
        return None
    return after - before


def activity(points, hours, region):
    """Only measured, adjacent changes contribute. Missing time never counts as rest."""
    columns = ('观测区间', '跨度', '变化次数', 'AP 净变化', '均速 AP/h')
    end = points[-1][0] if points else 0
    start = end - hours * HOUR
    rows, dots = [], []
    first = last = None
    count = total = pairs = 0

    def close():
        if first is not None:
            duration = last - first
            rows.append((_interval(first, last, region, date=True), _elapsed(duration), str(count),
                         _signed(total), _average(total * HOUR, duration)))

    for a, b in pairwise(points):
        if a[0] < start:
            continue
        change = _delta(a, b)
        if change is None or last is not None and b[0] - last > SESSION_GAP:
            close()
            first = last = None
            count = total = 0
        if change is None:
            continue
        pairs += 1
        if not change:
            continue
        if first is None:
            first = a[0]
        last = b[0]
        count += 1
        total += change
        dots.append((last, change))
    close()
    values = sorted(value for _, value in dots)
    n = len(values)
    metrics = [('变化次数', str(n) if pairs else '暂无'),
               ('累计加分', _signed(sum(v for v in values if v > 0)) if pairs else '暂无'),
               ('AP 净变化', _signed(sum(values)) if pairs else '暂无')]
    if n:
        median = _average(values[(n-1)//2] + values[n//2], 2, exact_half=True)
        metrics.extend([('平均变化', _average(sum(values), n)), ('中位数', median),
                        ('最大涨幅', _signed(values[-1]) if values[-1] > 0 else '暂无')])

    return Measurement(tuple(metrics), columns, tuple(reversed(rows)), tuple(dots), (start, end))


def speed_table(frames, period, hours, region):
    """Pin end positions to race tokens. A previous occupant never supplies another player's AP."""
    if not frames or frames[-1].unreliable:
        return None
    finish = frames[-1]
    selected = {entry.position: profile for profile, entry in finish.rows.items()
                if entry.position is not None and 1 <= entry.position <= 10}
    if not selected:
        return None
    start = finish.stamp - hours * HOUR
    first = bisect_left(frames, start, key=lambda frame: frame.stamp)
    limited = len(frames) - first > MAX_INTERVALS + 1
    frames = frames[max(first, len(frames) - MAX_INTERVALS - 1):]
    columns = ('观测区间', *(f'T{pos}' for pos in range(1, 11)))
    series = [samples(frames, selected.get(pos), period) for pos in range(1, 11)]
    if not series[0] or series[0][-1][0] != finish.stamp:
        return None
    rows = []
    for i, (a, b) in enumerate(pairwise(series[0])):
        if b[0] <= a[0]:
            continue
        changes = [_delta(column[i], column[i+1]) for column in series]
        rows.append((_interval(a[0], b[0], region, date=False),
                     *('暂无' if v is None else _signed(v) for v in changes)))
    return Measurement(columns=columns, rows=tuple(reversed(rows)), bounds=(start, finish.stamp), limited=limited)
