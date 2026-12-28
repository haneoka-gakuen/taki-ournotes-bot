"""Activity PT only. A forecast is an estimate of the final cutoff at a fixed rank."""
from bisect import bisect_right
from dataclasses import dataclass

from .point_forecasting import DAY, HOUR, forecasts


@dataclass(frozen=True)
class PointLine:
    position: int
    score: int | None
    observed: int | None
    gain: int | None
    speed: int | None
    forecast: int | None
    samples: tuple[tuple[int, int | None], ...]
    estimates: tuple[tuple[int, int], ...]
    model: str | None = None


def summarize(position, score, observed, history, end, *, live, start=None, recorded=None):
    """Prefer the decision actually issued at each time. Never reselect past points using today's winner."""
    pairs = tuple((t, v) for t, v in sorted(history.items()) if observed is not None and t <= observed)
    stamps = [t for t, _ in pairs]
    event_start = start if start is not None else (stamps[0] if stamps else 0)
    segment = 0
    gain = speed = None
    for i, (t, value) in enumerate(pairs):
        if value is None:
            segment = i + 1
            continue
        if i > segment and (t - stamps[i-1] > HOUR or value < pairs[i-1][1]):
            segment = i
        current = t == observed and value == score
        if current:
            j = bisect_right(stamps, t-HOUR, segment, i)-1
            if j >= segment:
                speed = round((value-pairs[j][1])*HOUR/(t-stamps[j]))
        j = bisect_right(stamps, t-DAY, segment, i)-1
        if j < segment:
            continue
        delta = value - pairs[j][1]
        duration = t - stamps[j]
        if current:
            gain = round(delta*DAY/duration)
    estimates = {}
    model = None
    if live and gain is not None and observed < end:
        recorded = recorded or {}
        if observed not in recorded:
            for frame in forecasts(pairs, event_start, end):
                estimates[frame.at] = frame.estimate
                if frame.at == observed:
                    model = frame.selected
        for at, (selected, estimate) in recorded.items():
            if at <= observed and history.get(at) is not None:
                estimates[at] = estimate
                if at == observed:
                    model = selected
    forecast = estimates.get(observed)
    return PointLine(position, score, observed if score is not None else None, gain, speed,
                     forecast, pairs, tuple(sorted(estimates.items())) if forecast is not None else (), model)
