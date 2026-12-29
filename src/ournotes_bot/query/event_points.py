"""Project event PT into the fixed-position table used by the solo Arena view."""
from dataclasses import dataclass
from datetime import datetime
import time

from ..domain.arena_history import ArenaRow, ArenaSlot, Trend
from ..domain.point_lines import PointLine, summarize
from ..domain.public_queries import PublicQueryError
from ..domain.regions import REGIONS
from .arena_history import _fixed, _page
from .ranking_positions import PT_POSITIONS


@dataclass(frozen=True)
class PointBoard:
    view: str
    target: int | None
    rows: tuple[ArenaRow, ...]
    trends: tuple[Trend, ...]
    profiles: tuple[tuple[int, str], ...]
    errors: tuple[str, ...]
    lines: tuple[PointLine, ...] = ()

    def text(self, event):
        times = sorted({r.observed_ms for r in self.rows if r.observed_ms is not None and r.ap is not None})
        region = REGIONS[event.server]
        labels = [f"{region.label}　活动 #{event.event_id}　累计 PT 榜", f"{event.title}　{region.zone_label}"]
        if times:
            labels.append("观测 " + " – ".join(dict.fromkeys(
                datetime.fromtimestamp(t/1000, region.tz).strftime('%Y-%m-%d %H:%M:%S')
                for t in (times[0], times[-1]))))
        if self.lines:
            for line in self.lines:
                now = '—' if line.score is None else f'{line.score:,} PT'
                fields = [f'T{line.position}　{now}']
                if line.score is None:
                    for stamp, value in reversed(line.samples):
                        if value is not None:
                            at = datetime.fromtimestamp(stamp/1000, region.tz).strftime('%m/%d %H:%M:%S')
                            fields.append(f'历史观测 {at}　{value:,} PT')
                            break
                if line.forecast is not None:
                    fields.append(f'预计终榜约 {line.forecast:,} PT')
                if line.gain is not None:
                    fields.append(f'日增 +{line.gain:,}')
                if line.speed is not None:
                    fields.append(f'时速 {line.speed:,} PT/h')
                if len(times) > 1 and line.observed:
                    fields.append(datetime.fromtimestamp(line.observed/1000, region.tz).strftime('%m/%d %H:%M'))
                labels.append('　'.join(fields))
            return '\n'.join(labels)
        profiles = dict(self.profiles)
        for row in self.rows:
            value = "—" if row.ap is None else f"{row.ap:,} PT"
            rank = f"（第 {row.rank} 名）" if row.rank and row.rank != row.position else ""
            who = f"　ID {profiles[row.position]}" if row.position in profiles else ""
            labels.append(f"T{row.position}{rank}　{value}　{row.name or ''}{who}".rstrip())
        return "\n".join(labels)


def _pages(client, event, positions, deadline):
    starts = sorted({_page(p) for p in positions})
    batch = getattr(client, "event_point_pages", None)
    if len(starts) > 1 and batch:
        pages = batch(event, starts, deadline)
        for first in starts:
            yield first, pages[first]
        return
    for first in starts:
        try:
            yield first, client.event_point_page(event, first, deadline)
        except PublicQueryError as exc:
            yield first, exc
            if exc.status == "rate_limited":
                return


def _read_history(client, event, targets, deadline, history, errors):
    if not targets or time.monotonic() >= deadline:
        return
    single = len(history) == 1
    stop = deadline if single else min(deadline, time.monotonic() + 8)
    batch = getattr(client, "event_point_timelines", None)
    limited = 'rate_limited' in errors
    results = (batch(event, targets, stop, rate_limited=limited)
               if batch and (not single or limited) else None)
    for p in targets:
        try:
            if results is None:
                if 'rate_limited' in errors or time.monotonic() >= stop:
                    break
                history[p].update(client.event_point_timeline(event, p, stop, pages=4 if single else 1))
            elif isinstance(results[p], PublicQueryError):
                raise results[p]
            else:
                history[p].update(results[p])
        except PublicQueryError as exc:
            errors.append(exc.status)
            if exc.status == 'invalid_source':
                history[p].clear()


def read_points(event, request, client, deadline, *, experiment=None):
    positions = request.ranks or PT_POSITIONS
    view = {"near": "near", "range": "board", "discrete": "lines", "trend": "overview"}[request.mode]
    slots, profiles, errors = {}, [], []
    history = {p: {} for p in positions}
    live = event.point_ranking_status == 'collecting' and event.status not in {'end', 'result', 'aggregation', 'historical'}
    failed_pages = set()
    for first, page in _pages(client, event, positions, deadline):
        if isinstance(page, PublicQueryError):
            errors.append(page.status)
            failed_pages.add(first)
            continue
        for entry in page:
            if entry.server_ms >= event.end_ms:
                live = False
            p = entry.position
            if p not in history:
                continue
            # Only reuse the renderer and fixed position maths. No Arena season,
            # identity index or AP cache is read or written here.
            row = ArenaRow(p, entry.rank, entry.name, entry.value, entry.observed_ms,
                           "value" if entry.value is not None else "missing")
            slots[p] = ArenaSlot(row, entry.profile)
            if entry.profile:
                profiles.append((p, entry.profile))
    # Current windows take priority. All optional histories share one deadline.
    line_view = view in ('overview', 'lines')
    recorded = {}
    if line_view:
        current = {p: slot.row.observed_ms for p, slot in slots.items() if slot.score is not None}
        missing = [p for p in positions if p not in current and
                   (len(positions) == 1 or p in slots or _page(p) in failed_pages)]
        if experiment is not None and live:
            now = min(int(client.clock() * 1000), event.end_ms)
            through = {**current, **dict.fromkeys(missing, now)}
            for p, (samples, decisions) in experiment.history(event, through).items():
                history[p] = samples
                if p in current or sum(v is not None for v in samples.values()) >= 2:
                    recorded[p] = decisions
        targets = [p for p in (*current, *missing) if p not in recorded]
        _read_history(client, event, targets, deadline, history, errors)
        for p in missing:
            latest = max((t for t, v in history[p].items() if v is not None), default=None)
            if p not in slots and latest is not None:
                slots[p] = ArenaSlot(ArenaRow(p, observed_ms=latest, state="historical"), None)
    for p, slot in slots.items():
        if slot.row.state == "value":
            at = slot.row.observed_ms
            if history[p].get(at, slot.score) != slot.score:
                history[p][at] = None
                errors.append("conflict")
            else:
                history[p][at] = slot.score
        history[p] = dict(sorted(history[p].items()))
    period = {"startAt": event.start_ms, "endAt": event.end_ms, "seasonId": int(event.event_id)}
    rows, trends = _fixed(positions, slots, period, history, view, request.target_rank, 3_600_000, event.server)
    lines = tuple(summarize(r.position, r.ap, r.observed_ms, history[r.position], event.end_ms,
                            live=live, start=event.start_ms, recorded=recorded.get(r.position))
                  for r in rows) if line_view else ()
    return PointBoard(view, request.target_rank, rows, trends, tuple(profiles), tuple(errors), lines)
