"""Project event PT into the fixed-position table used by the solo Arena view."""
from collections import Counter
from dataclasses import dataclass, replace
import logging
from datetime import datetime
import time

from ..domain.arena_history import ArenaRow, ArenaSlot, Trend
from ..domain.point_lines import PointLine, active_points, summarize
from ..domain.point_forecasting import DAY, HOUR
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
    details: tuple[tuple[int, dict], ...] = ()

    def text(self, event):
        times = sorted({r.observed_ms for r in self.rows if r.observed_ms is not None and r.ap is not None})
        region = REGIONS[event.server]
        labels = [f"{region.label}　活动 #{event.event_id}　累计 PT 榜", f"{event.title}　{region.zone_label}"]
        if times:
            labels.append("观测 " + " – ".join(dict.fromkeys(
                datetime.fromtimestamp(t/1000, region.tz).strftime('%Y-%m-%d %H:%M:%S')
                for t in (times[0], times[-1]))))
        profiles = dict(self.profiles)
        names = {r.position: r.name for r in self.rows}
        if self.lines:
            for line in self.lines:
                now = '—' if line.score is None else f'{line.score:,} PT'
                fields = [f'T{line.position}　{now}']
                if line.score is not None:
                    if name := names.get(line.position):
                        fields.append(name)
                    if uid := profiles.get(line.position):
                        fields.append('ID ' + uid)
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
        for row in self.rows:
            value = "—" if row.ap is None else f"{row.ap:,} PT"
            rank = f"（第 {row.rank} 名）" if row.rank and row.rank != row.position else ""
            who = f"　ID {profiles[row.position]}" if row.position in profiles else ""
            labels.append(f"T{row.position}{rank}　{value}　{row.name or ''}{who}".rstrip())
        return "\n".join(labels)


def _windows(client, event, positions, deadline, history_positions):
    starts = sorted({_page(p) for p in positions})
    if event.stale and not active_points(event, client.clock()):
        starts = []
    overview = getattr(client, 'event_point_overview', None)
    if history_positions and overview:
        return overview(event, starts, history_positions, deadline, single=len(positions) == 1)
    batch = getattr(client, 'event_point_pages', None)
    if len(starts) > 1 and batch:
        return batch(event, starts, deadline), None
    pages = {}
    for first in starts:
        try:
            pages[first] = client.event_point_page(event, first, deadline)
        except PublicQueryError as exc:
            pages[first] = exc
            if exc.status == 'rate_limited':
                break
    return pages, None


def _read_history(client, event, targets, deadline, history, errors, preloaded):
    single = len(history) == 1
    before = None
    if preloaded:
        for p, result in preloaded.items():
            if isinstance(result, PublicQueryError):
                errors.append(result.status)
                continue
            samples, cursor = result
            history[p].update(samples)
            if single and cursor and cursor > event.start_ms:
                before = cursor
        if before is None:
            targets = [p for p in targets if p not in preloaded]
    if not targets or time.monotonic() >= deadline:
        return
    stop = deadline if single else min(deadline, time.monotonic() + 8)
    batch = getattr(client, "event_point_timelines", None)
    limited = 'rate_limited' in errors
    if before and limited:
        return
    results = (batch(event, targets, stop, rate_limited=limited)
               if batch and (not single or limited) else None)
    for p in targets:
        try:
            if results is None:
                if 'rate_limited' in errors or time.monotonic() >= stop:
                    break
                if before:
                    history[p].update(client.event_point_timeline(event, p, stop, pages=3, before=before))
                else:
                    history[p].update(client.event_point_timeline(event, p, stop, pages=4 if single else 1))
            elif isinstance(results[p], PublicQueryError):
                raise results[p]
            else:
                history[p].update(results[p])
        except PublicQueryError as exc:
            errors.append(exc.status)
            if exc.status == 'invalid_source':
                history[p].clear()


def _recover_chart(client, event, pages, timelines, history, *, borrow_cache):
    """Recover missing lines independently, without changing current values."""
    if not event.start_ms <= client.clock() * 1000 < event.end_ms:
        return
    retryable = {'data_unavailable', 'rate_limited', 'pending'}
    failed = []
    for p, row in history.items():
        if sum(v is not None for v in row.values()) >= 2:
            continue
        page = pages.get(_page(p))
        timeline = (timelines or {}).get(p)
        if any(isinstance(item, PublicQueryError) and item.status not in retryable
               for item in (page, timeline)):
            continue
        point = getattr(page, 'observations', {}).get(p)
        if point:
            at, value = point
            row.setdefault(at, value)
        if isinstance(timeline, PublicQueryError):
            failed.append(p)
    # Borrow expired cache only as a last resort for an otherwise unusable chart.
    if any(sum(v is not None for v in row.values()) >= 2 for row in history.values()):
        return
    if borrow_cache and failed and hasattr(client, 'prior_point_samples'):
        for p, samples in client.prior_point_samples(event, failed).items():
            for at, value in samples:
                history[p].setdefault(at, value)


def _local_covers(samples, start, through, current=None):
    """Whether the local stream can supply the currently possible rate windows.

    Before the live page arrives, require a recent local endpoint. Afterward,
    evaluate the actual endpoint and value. Missing values, decreases and long
    gaps terminate a continuous run, just as for the rate calculations.
    """
    pairs = sorted((t, v) for t, v in samples.items() if start <= t <= through)
    if current is not None:
        if pairs and pairs[-1][0] == through:
            if pairs[-1][1] != current:
                return False
        else:
            pairs.append((through, current))
    if len(pairs) < 2 or pairs[-1][1] is None:
        return False
    end, score = pairs[-1]
    if through - end > 600_000:  # Same freshness bound as the public PT window.
        return False
    elapsed = end - start
    # Before a full day/hour exists, requiring that entire window is impossible.
    # For the first hour, accept a local start within one normal five-minute poll.
    required = end - DAY if elapsed >= DAY else end - HOUR if elapsed >= HOUR else start + 300_000
    later, upper = end, score
    for at, value in reversed(pairs[:-1]):
        if value is None or value > upper or later - at > HOUR:
            break
        if at <= required:
            return True
        later, upper = at, value
    return False


def read_points(event, request, client, deadline, *, experiment=None, chart=False, source=None):
    positions = request.ranks or PT_POSITIONS
    view = {"near": "near", "range": "board", "discrete": "lines", "trend": "overview"}[request.mode]
    slots, errors = {}, []
    history = {p: {} for p in positions}
    live = (not event.stale and event.point_ranking_status == 'collecting'
            and event.status not in {'end', 'result', 'aggregation', 'historical'})
    line_view = view in ('overview', 'lines')
    local = {}
    if line_view and live and experiment is not None:
        now = min(int(client.clock() * 1000), event.end_ms)
        observations = experiment.history(event, dict.fromkeys(positions, now))
        local = observations
    # A short local stream cannot stand in for the public timeline simply
    # because it contains several samples.
    through = min(int(client.clock() * 1000), event.end_ms)
    sufficient = {p for p, record in local.items()
                  if _local_covers(record.samples, event.start_ms, through)}
    targets = tuple(p for p in positions if p not in sufficient) if line_view else ()
    players = {}
    pages, timelines = _windows(client, event, positions, deadline, targets)
    for page in pages.values():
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
            if entry.value is None:
                slots[p] = ArenaSlot(ArenaRow(p, observed_ms=entry.observed_ms, state='missing'), None)
                continue
            row = ArenaRow(p, entry.rank, entry.name, entry.value, entry.observed_ms, "value")
            slots[p] = ArenaSlot(row, entry.profile)
            if entry.profile:
                players[p] = entry
    recorded = {}
    conflicts = {p: set() for p in positions}
    supplemental = {}
    if line_view:
        current = {p: slot.row.observed_ms for p, slot in slots.items() if slot.score is not None}
        missing = [p for p in positions if p not in current]
        for p, record in local.items():
            samples = record.samples
            if p in current:
                samples = {t: v for t, v in samples.items() if t <= current[p]}
            history[p] = samples
            conflicts[p].update(t for t in record.conflicts if p not in current or t <= current[p])
            if any(v is not None for v in samples.values()):
                recorded[p] = record.decisions
        targets = [p for p in (*current, *missing)
                   if not _local_covers(history[p], event.start_ms, current.get(p, through),
                                        slots[p].score if p in current else None)]
        # Keep the ledger of issued forecasts separate from supplementary
        # measurements; disagreement at a shared instant is not a score.
        public = {p: {} for p in positions}
        _read_history(client, event, targets, deadline, public, errors, timelines)
        for p, samples in public.items():
            for t, value in samples.items():
                if p in current and t > current[p]:
                    continue
                old = history[p].get(t)
                if t in conflicts[p] or old is not None and value is not None and old != value:
                    conflicts[p].add(t)
                    history[p][t] = None
                elif old is None:
                    history[p][t] = value
        if missing and event.point_ranking_status == 'collecting':
            _recover_chart(client, event, pages, timelines, {p: history[p] for p in missing},
                           borrow_cache=chart and not current)
        # Never promote recovered scores to the current window or replay predictions on them.
        load = getattr(source, 'point_observations', None)
        if load:
            supplemental = load(event, positions)
    for p, slot in slots.items():
        if slot.row.state == "value":
            at = slot.row.observed_ms
            previous = history[p].get(at)
            if at in conflicts[p] or previous is not None and previous != slot.score:
                history[p][at] = None
                players.pop(p, None)
                slots[p] = ArenaSlot(ArenaRow(p, observed_ms=at, state='conflict'), None)
                errors.append("conflict")
            else:
                history[p][at] = slot.score
    observed = {}
    for p, samples in history.items():
        merged = {**supplemental.get(p, {}), **samples}
        observed[p] = dict(sorted(merged.items()))
        if line_view and (p not in slots or slots[p].row.state == 'missing'):
            latest = max((t for t, v in merged.items() if v is not None), default=None)
            if latest is not None:
                slots[p] = ArenaSlot(ArenaRow(p, observed_ms=latest, state="historical"), None)
    period = {"startAt": event.start_ms, "endAt": event.end_ms, "seasonId": int(event.event_id)}
    rows, trends = _fixed(positions, slots, period, observed, view, request.target_rank, 3_600_000, event.server)

    def line_for(row):
        p = row.position
        line = summarize(p, row.ap, row.observed_ms, history[p], event.end_ms,
                         live=live, start=event.start_ms, recorded=recorded.get(p),
                         hourly_archive=bool(public[p]))
        if observed[p] == history[p]:
            return line
        measured = summarize(p, row.ap, row.observed_ms, observed[p], event.end_ms,
                             live=False, start=event.start_ms)
        return replace(line, samples=measured.samples, gain=measured.gain, speed=measured.speed)

    lines = tuple(map(line_for, rows)) if line_view else ()
    if chart and (errors or event.stale or not any(r.ap is not None for r in rows)):
        logging.getLogger(__name__).info(
            'PT read region=%s event=%s stale=%s pages=%s timelines=%s current=%d history=%d remaining_ms=%d',
            event.server, event.event_id, event.stale,
            dict(Counter(getattr(v, 'status', 'ok') for v in pages.values())),
            dict(Counter(getattr(v, 'status', 'ok') for v in (timelines or {}).values())),
            sum(r.ap is not None for r in rows), sum(bool(line.samples) for line in lines),
            int((deadline - time.monotonic()) * 1000))
    profiles = tuple((p, entry.profile) for p, entry in players.items())
    details = tuple((p, entry.detail) for p, entry in players.items() if getattr(entry, 'detail', None))
    return PointBoard(view, request.target_rank, rows, trends, profiles, tuple(errors), lines, details)
