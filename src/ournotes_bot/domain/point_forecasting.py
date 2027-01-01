"""Causal forecasts for one fixed PT position. Times are absolute milliseconds."""
from bisect import bisect_left
from collections import deque
from dataclasses import dataclass
from heapq import heappop, heappush
from statistics import median

HOUR = 3_600_000
DAY = 24 * HOUR
MODELS = ('A', 'B', 'C', 'D')
VERSION = 'pt-v1'


@dataclass(frozen=True)
class Forecast:
    at: int
    values: dict[str, int]
    selected: str
    errors: dict[str, float]
    checks: int

    @property
    def estimate(self):
        return self.values[self.selected]


class _Series:
    """One continuous segment. Append one observation before issuing any estimates."""

    def __init__(self, start, end):
        self.start, self.end = start, end
        self.times, self.points = [], []
        self.n = self.sx = self.sy = self.sxx = self.sxy = 0

    def append(self, at, score):
        self.times.append(at)
        self.points.append(score)
        if self.start + 12*HOUR <= at <= self.end - DAY:
            x = (at - self.start) / HOUR
            self.n += 1
            self.sx += x
            self.sy += score
            self.sxx += x*x
            self.sxy += x*score

    def value(self, at):
        i = bisect_left(self.times, at)
        if self.times[i] == at:
            return self.points[i]
        left = self.times[i-1]
        return self.points[i-1] + (self.points[i]-self.points[i-1])*(at-left)/(self.times[i]-left)

    def project(self, target):
        now, score = self.times[-1], self.points[-1]
        span = target - now
        days = min(3, (now-self.times[0])//DAY)
        daily = [self.value(now-i*DAY) for i in range(days+1)]
        # A: constant speed over the latest complete day.
        result = {'A': score + round((score-daily[1])*span/DAY)}
        # B: linear fit on the middle of this event, without a game-specific multiplier.
        denom = self.n*self.sxx - self.sx**2
        if self.n >= 3 and denom > 0:
            slope = (self.n*self.sxy - self.sx*self.sy)/denom
            fit = self.sy/self.n + slope*((target-self.start)/HOUR - self.sx/self.n)
            result['B'] = max(score, round(fit))

        # C: replay complete days, then just the corresponding hours of the day.
        whole, tail = divmod(span, DAY)
        gains = [whole*(daily[i-1]-daily[i]) + (self.value(now-i*DAY+tail)-daily[i])
                 for i in range(1, days+1)]
        base = median(gains)
        result['C'] = score + round(base)

        # D: recent pace vs the same hours, reverting to normal over long horizons.
        left = self.end-now
        window = HOUR if left <= 3*HOUR else 3*HOUR if left <= DAY else 6*HOUR
        recent = score-self.value(now-window)
        prior = [daily[i]-self.value(now-i*DAY-window) for i in range(1, days+1)
                 if now-i*DAY-window >= self.times[0]]
        normal = median(prior) if prior else (score-daily[1])*window/DAY
        ratio = min(2.0, max(0.5, recent/normal)) if normal else 1.0
        adjusted = base * (1 + (ratio-1)*min(1, 6*HOUR/span))
        if left <= DAY:
            # Only an observed change of pace can drive a late surge.
            weight = 0.75 * (1-left/DAY)
            adjusted = (1-weight)*adjusted + weight*recent*span/window
        result['D'] = score + round(adjusted)
        return result


class _Validation:
    def __init__(self):
        self.pending = []
        self.errors = {h: deque() for h in (1, 6, 24)}
        self.selected = 'A'

    def observe(self, series, anchor):
        now = series.times[-1]
        while self.pending and self.pending[0][0] <= now:
            target, hours, predictions = heappop(self.pending)
            actual = series.value(target)
            self.errors[hours].append((target, {k: abs(v-actual) for k, v in predictions.items()}))
        for hours, checks in self.errors.items():
            while checks and checks[0][0] < now-2*DAY:
                checks.popleft()
            if anchor and now+hours*HOUR < series.end:
                predictions = series.project(now+hours*HOUR)
                if len(predictions) == len(MODELS):
                    heappush(self.pending, (now+hours*HOUR, hours, predictions))

    def choose(self, series, values):
        now = series.times[-1]
        # Prefer the closest validated horizon, using the same trials for all models.
        usable = [h for h, rows in self.errors.items() if len(rows) >= 4]
        if not usable or len(values) != len(MODELS):
            return Forecast(now, values, 'A', {}, 0)
        hours = min(usable, key=lambda h: abs(h*HOUR-(series.end-now)))
        rows = self.errors[hours]
        errors = {m: sum(row[m] for _, row in rows)/len(rows) for m in MODELS}
        best = min(errors, key=errors.get)
        if errors[best] < 0.95*errors[self.selected]:
            self.selected = best
        return Forecast(now, values, self.selected, errors, len(rows))


def observation_gap(previous, at, *, hourly_archive):
    """Public archives retain one real observation per clock hour. Raw polls do not."""
    if hourly_archive:
        return at // HOUR - previous // HOUR > 1
    return at - previous > HOUR


def forecasts(pairs, start, end, *, hourly_archive=False):
    """Yield hourly snapshots and the latest one, with no future data in the fit."""
    series = _Series(start, end)
    validation = _Validation()
    next_anchor = start
    for at, score in pairs:
        if at < start or at >= end:
            continue
        if score is None or (series.times and
                             (observation_gap(series.times[-1], at, hourly_archive=hourly_archive)
                              or score < series.points[-1])):
            series = _Series(start, end)
            validation = _Validation()
            next_anchor = at
            if score is None:
                continue
        series.append(at, score)
        if at - series.times[0] < DAY or score <= series.value(at-DAY):
            continue
        anchor = at >= next_anchor
        if not anchor and at != pairs[-1][0]:
            continue
        validation.observe(series, anchor)
        if anchor:
            next_anchor = at+HOUR
        yield validation.choose(series, series.project(end))
