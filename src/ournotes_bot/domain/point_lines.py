"""Activity PT only. A forecast is an estimate of the final cutoff at a fixed rank."""
from bisect import bisect_right
from dataclasses import dataclass
from typing import NamedTuple

from .point_forecasting import DAY, HOUR, forecasts, observation_gap


def active_points(event, now):
    """A delayed event header can locate official pages, never attest their freshness."""
    return (event.source == 'haneoka' and event.provider == 'official'
            and event.point_ranking_enabled is True and event.point_ranking_status == 'collecting'
            and event.status == 'nowOn' and event.start_ms and event.end_ms
            and event.start_ms <= now * 1000 < event.end_ms)


class RecordedPoints(NamedTuple):
    samples: dict[int, int | None]
    decisions: dict[int, tuple[str, int]]
    conflicts: frozenset[int] = frozenset()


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


def continuous_window(series, start, end):
    """Keep PT endpoints only when every observation between them is continuous."""
    window = {}
    previous = None
    for at, value in series.items():
        if not start <= at <= end:
            continue
        if value is None or previous is not None and (at - previous > HOUR or value < window[previous]):
            return {}
        window[at] = value
        previous = at
    return window


def hourly_speed(samples):
    """PT per hour at the last measured point, within one continuous run."""
    if not samples or samples[-1][1] is None:
        return None
    end, score = samples[-1]
    later, upper = end, score
    for i in range(len(samples)-2, -1, -1):
        at, value = samples[i]
        if value is None or value > upper or later - at > HOUR:
            break
        if end - at >= HOUR:
            return round((score - value) * HOUR / (end - at))
        later, upper = at, value
    return None


def summarize(position, score, observed, history, end, *, live, start=None, recorded=None):
    """Prefer the decision actually issued at each time. Never reselect past points using today's winner."""
    pairs = tuple((t, v) for t, v in sorted(history.items()) if observed is not None and t <= observed)
    stamps = [t for t, _ in pairs]
    event_start = start if start is not None else (stamps[0] if stamps else 0)
    hourly_archive = recorded is None
    segment = 0
    gain = None
    speed = hourly_speed(pairs) if pairs and pairs[-1] == (observed, score) else None
    for i, (t, value) in enumerate(pairs):
        if value is None:
            segment = i + 1
            continue
        if i > segment and (observation_gap(stamps[i-1], t, hourly_archive=hourly_archive)
                            or value < pairs[i-1][1]):
            segment = i
        current = t == observed and value == score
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
            for frame in forecasts(pairs, event_start, end, hourly_archive=hourly_archive):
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
