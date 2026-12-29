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
            yield pages[first]
        return
    for first in starts:
        try:
            yield client.event_point_page(event, first, deadline)
        except PublicQueryError as exc:
            yield exc
            if exc.status == "rate_limited":
                return


def read_points(event, request, client, deadline, *, experiment=None):
    positions = request.ranks or PT_POSITIONS
    view = {"near": "near", "range": "board", "discrete": "lines", "trend": "overview"}[request.mode]
    slots, profiles, errors = {}, [], []
    history = {p: {} for p in positions}
    live = event.point_ranking_status == 'collecting' and event.status not in {'end', 'result', 'aggregation', 'historical'}
    for page in _pages(client, event, positions, deadline):
        if isinstance(page, PublicQueryError):
            errors.append(page.status)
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
    if experiment is not None and line_view and live:
        through = {p: slot.row.observed_ms for p, slot in slots.items() if slot.score is not None}
        for p, (samples, decisions) in experiment.history(event, through).items():
            history[p] = samples
            recorded[p] = decisions
    stop = min(deadline, time.monotonic() + 3)
    for p in positions if line_view else ():
        if p in recorded:
            continue
        if 'rate_limited' in errors or time.monotonic() >= stop:
            break
        if len(positions) > 1 and (p not in slots or slots[p].score is None):
            continue
        try:
            history[p].update(client.event_point_timeline(event, p, stop, pages=4 if len(positions) == 1 else 1))
        except PublicQueryError as exc:
            errors.append(exc.status)
            if exc.status == 'invalid_source':
                history[p].clear()
        if p not in slots and any(v is not None for v in history[p].values()):
            slots[p] = ArenaSlot(ArenaRow(p, observed_ms=max(history[p]), state="historical"), None)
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
