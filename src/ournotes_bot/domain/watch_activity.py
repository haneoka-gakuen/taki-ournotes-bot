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
from itertools import groupby, pairwise

from .ranking_changes import DAY, HOUR
from .ranking_insights import Block, clock, number, signed
from .regions import REGIONS

MINUTE = 60_000
# Player history is irregular. Confirm at most one normal five-minute interval
# plus one minute of jitter, even when the AP at both ends is identical.
CONFIRM_GAP = 6 * MINUTE
REST_MINUTES = 25
RECENT_LIMIT = 20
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
    paths: tuple[tuple[tuple[int, int], ...], ...] = ()
    blocks: tuple[Block, ...] = ()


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


def elapsed_time(ms):
    if ms == 0:
        return '0:00:00'
    minutes, seconds = divmod(ms // 1000, 60)
    return f'{minutes // 60}:{minutes % 60:02}:{seconds:02}' if ms >= 1000 else '<1秒'


def samples(frames, profile, period, *, allow_zero=False):
    """Keep missing rows as breaks. Never move an archive confirmation to the closing instant."""
    if period.start is None or period.end is None:
        return []
    points = []
    for i, frame in enumerate(frames):
        if not period.start <= frame.stamp <= period.end:
            continue
        item = frame.rows.get(profile)
        value = item.comparison_score() if item and (allow_zero or item.score > 0) else None
        previous = frames[i - 1] if i else None
        if (frame.legacy_archive or frame.unreliable or previous and frame.stamp <= previous.stamp
                or i + 1 < len(frames) and frames[i + 1].stamp <= frame.stamp):
            value = None
        points.append((frame.stamp, value, bool(previous and previous.truncated)))
    return points


def rates(points, observed, *, period_label='本季'):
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
    # These are observed changes, not completed plays. Count only confirmed
    # pairs that lie entirely inside each window; a gap breaks the interval
    # clock but does not erase the confirmed changes on either side.
    rows = []
    for hours in WINDOWS:
        rows.append((f'近 {hours} 小时', *_change_summary(points, observed - hours * HOUR)))
    rows.append((period_label, *_change_summary(points)))
    info = Block('观测变化', ('时段', '涨分次数', '掉分次数', '平均间隔', '平均变化 AP'), tuple(rows))
    return Measurement(tuple(cells), blocks=(info,))


def _change_summary(points, start=None):
    changes, intervals = [], []
    last = None
    seen = False
    for left, right in pairwise(points):
        if start is not None and left[0] < start:
            last = None
            continue
        value = _delta(left, right, CONFIRM_GAP)
        if value is None:
            last = None
            continue
        seen = True
        if value:
            if last is not None:
                intervals.append(right[0] - last)
            last = right[0]
            changes.append(value)
    return (str(sum(v > 0 for v in changes)) if seen else '—',
            str(sum(v < 0 for v in changes)) if seen else '—',
            elapsed_time(sum(intervals)//len(intervals)) if intervals else '—',
            _average(sum(changes), len(changes)) if changes else '—')


def _delta(left, right, limit=MAX_PAIR):
    start, before, _ = left
    end, after, broken = right
    if broken or before is None or after is None or not 0 < end - start <= limit:
        return None
    return after - before


def confirmed_pairs(points):
    for left, right in pairwise(points):
        change = _delta(left, right, CONFIRM_GAP)
        if change is not None:
            yield left, right, change


def rest(points, minutes, region):
    """Only join confirmed pairs. Count whole local days, even when a plateau crosses midnight."""
    paths = []
    for left, right, _ in confirmed_pairs(points):
        if not paths or paths[-1][-1] != left[:2]:
            paths.append([left[:2]])
        paths[-1].append(right[:2])
    offset = int(REGIONS[region].tz.utcoffset(None).total_seconds() * 1000)
    day = 24 * HOUR
    rows = []
    total = covered = days = 0
    for path in paths:
        start = ((path[0][0] + offset + day - 1) // day) * day - offset
        end = ((path[-1][0] + offset) // day) * day - offset
        days += max(0, end - start) // day
        for _, group in groupby(path, key=lambda point: point[1]):
            stamps = [stamp for stamp, _ in group]
            first, last = stamps[0], stamps[-1]
            if last - first <= minutes * MINUTE:
                continue
            total += last - first
            covered += max(0, min(end, last) - max(start, first))
            date = _clock(first, region, '%m/%d')
            finish = _clock(last, region, '%m/%d')
            if finish != date:
                date += '–' + finish
            rows.append((date, _interval(first, last, region, date=False), elapsed_time(last - first)))

    metrics = (('未变时段', str(len(rows)) if paths else '暂无'),
               ('累计时长', elapsed_time(total) if paths else '暂无'),
               ('完整日均', elapsed_time(covered // days) if days else '暂无'))
    return Measurement(metrics, ('日期', 'AP 未变时段', '时长'), tuple(reversed(rows)),
                       paths=tuple(map(tuple, paths)))


def activity(points, hours, region):
    """Only measured, adjacent changes contribute. Missing time never counts as rest."""
    columns = ('观测区间', '跨度', '变化次数', 'AP 净变化', '均速 AP/h')
    end = points[-1][0] if points else 0
    start = points[0][0] if hours is None and points else end - round((hours or 0) * HOUR)
    rows, dots, sessions, coverage = [], [], [], []
    first = last = None
    count = total = pairs = 0

    def close():
        if first is not None:
            sessions.append((first, last))
            duration = last - first
            rows.append((_interval(first, last, region, date=True), elapsed_time(duration), str(count),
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
        if coverage and coverage[-1][1] == a[0]:
            coverage[-1] = coverage[-1][0], b[0]
        else:
            coverage.append((a[0], b[0]))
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

    offset = int(REGIONS[region].tz.utcoffset(None).total_seconds() * 1000)
    whole = [(((a + offset + DAY - 1)//DAY)*DAY-offset, (b+offset)//DAY*DAY-offset)
             for a, b in coverage if b-a >= DAY]
    days = sum(max(0, b-a)//DAY for a, b in whole)
    duration = sum(b-a for a, b in sessions)
    covered = sum(max(0, min(end, b)-max(start, a)) for start, end in whole for a, b in sessions)
    timings = Block('稼动时长', ('累计时长', '完整日数', '完整日均', '最大掉分 AP'), ((
        elapsed_time(duration) if pairs else '—', str(days), elapsed_time(covered//days) if days else '—',
        signed(values[0] if values and values[0] < 0 else None)),))
    distribution = Block('涨跌分布　次', ('变化 AP', '1–9', '10–29', '30–49', '≥50', '合计'), tuple(
        (label, *(str(sum(lo <= v*sign < hi for v in values)) if pairs else '—'
                  for lo, hi in ((1, 10), (10, 30), (30, 50), (50, float('inf')), (1, float('inf')))))
        for label, sign in (('涨分', 1), ('掉分', -1))))
    return Measurement(tuple(metrics), columns, tuple(reversed(rows)), tuple(dots), (start, end),
                       blocks=(timings, distribution))


def speed_table(frames, period, hours, region, *, selected):
    """Pin end positions to race tokens. A previous occupant never supplies another player's AP."""
    if not frames or frames[-1].unreliable:
        return None
    finish = frames[-1]
    if not selected:
        return None
    start = frames[0].stamp if hours is None else finish.stamp - round(hours * HOUR)
    first = bisect_left(frames, start, key=lambda frame: frame.stamp)
    blocks = _speed_summary(frames[first:], selected, region)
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
    return Measurement(columns=columns, rows=tuple(reversed(rows)), bounds=(start, finish.stamp),
                       limited=limited, blocks=blocks)


def _speed_summary(frames, selected, region):
    first, last = frames[0], frames[-1]
    summary = []
    for pos, key in sorted(selected.items()):
        a, b = first.rows.get(key), last.rows.get(key)
        initial = a.comparison_score() if a and not first.unreliable else None
        score = b.comparison_score() if b else None
        diff = score-initial if initial and score and first.stamp < last.stamp else None
        summary.append((f'T{pos}', b.name if b and b.name else '—', number(score), signed(diff)))
    blocks = [Block('末次前十　' + _interval(first.stamp, last.stamp, region, date=True),
                    ('位置', '昵称', '当前 AP', '净增 AP'), tuple(summary))]
    transitions = []
    for a, b in pairwise(frames):
        if a.unreliable or a.truncated or b.unreliable or not 0 < b.stamp-a.stamp <= MAX_PAIR:
            continue
        # Require both observed positions. A missing or ambiguous identity is not an exit.
        for key, row in b.rows.items():
            old = a.rows.get(key)
            if not old or not old.position or not row.position or (row.position <= 10) == (old.position <= 10):
                continue
            name = row.name or old.name or '—'
            transitions.append((clock(b.stamp, region), '进入' if row.position <= 10 else '退出',
                                name, f'T{old.position} → T{row.position}'))
    if transitions:
        blocks.append(Block('进出前十', ('时间', '变动', '昵称', '位置'), tuple(reversed(transitions))))
    return tuple(blocks)


def duel(frames, players, minutes, region, *, allow_zero=False):
    """Both curves, the gap and lead changes always refer to the same two identities."""
    if not frames:
        return ()
    end = frames[-1].stamp
    if minutes is not None:
        frames = [f for f in frames if end - minutes*MINUTE <= f.stamp <= end]
    curves = [[], [], []]
    changes, summary = [], []
    leader = previous = None
    for frame in frames:
        scores = []
        for key in players:
            item = frame.rows.get(key)
            scores.append(item.comparison_score() if item and (allow_zero or item.score > 0) and not frame.unreliable else None)
        gap = scores[0]-scores[1] if None not in scores else None
        broken = not previous or previous.truncated or not 0 < frame.stamp-previous.stamp <= MAX_PAIR
        for path, value in zip(curves, (*scores, gap)):
            if value is not None:
                path.append((frame.stamp, value, broken or not path or path[-1][0] != previous.stamp))
        if gap is None or broken:
            leader = None
        if gap:
            if leader is not None and leader != (gap > 0):
                changes.append((frame.stamp, gap))
            leader = gap > 0
        previous = frame
    start = frames[0].stamp
    if start == end or len(curves[2]) < 2 or curves[2][-1][0] != end:
        return ()
    names = []
    for i, key in enumerate(players):
        path = curves[i]
        item = frames[-1].rows[key]
        name = 'AB'[i]
        names.append(f'{name}  T{item.position}' if item.position else name)
        diff = item.score-path[0][1] if path and path[0][0] == start else None
        rate = _average(diff * HOUR, end-start) if diff is not None and end-start >= MINUTE else '—'
        summary.append((names[-1], item.name or '—', number(item.score), signed(diff), rate))
    fmt = '%H:%M:%S' if end-start < 4*MINUTE else '%m/%d %H:%M' if end-start >= DAY else '%H:%M'
    steps = 2 if end-start >= DAY else 4
    ticks = tuple(clock(start+(end-start)*i//steps, region, fmt) for i in range(steps+1))
    result = [Block(_interval(start, end, region, date=True),
                    ('选手', '昵称', '当前 AP', '净增 AP', '时速 AP/h'), tuple(summary)),
              Block('双人 AP 走势', tuple(names), curves=tuple(map(tuple, curves[:2])), ticks=ticks,
                    bounds=(start, end)),
              Block(f'分差 A − B　末次 {signed(curves[2][-1][1])} AP　反超 {len(changes)} 次',
                    (), curves=(tuple(curves[2]),), ticks=ticks, bounds=(start, end), markers=tuple(changes), include_zero=True)]
    if changes:
        result.append(Block('反超记录', ('观测时间', '领先选手', '领先 AP'), tuple(
            (clock(t, region, '%m/%d %H:%M:%S'), 'A' if gap > 0 else 'B', number(abs(gap)))
            for t, gap in reversed(changes))))
    return tuple(result)
