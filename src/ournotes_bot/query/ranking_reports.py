# L3
# Input: Time-ordered period choices and verified event / Arena repositories.
# Output: Per-league history, participation or position trend reports.
# Pos: Query / Ranking reports.
# Effects: Foreground reads within the caller's deadline.
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from ..domain.public_queries import PublicQueryError
from ..domain.ranking_history import period_blocks, population_blocks
from ..domain.ranking_insights import Occupant
from ..domain.ranking_tables import position_blocks
from .arena_metrics import bounds, cutoff_series, last_stamp, report_row


def _event_scores(reader, data, positions, owners):
    if data.server != reader.request.region:
        raise PublicQueryError('invalid_source', '活动区服不一致。')
    samples = reader.observations.read(data, None, deadline=reader.deadline, details=frozenset(positions))
    if not samples and reader.current is not None and reader.current.event_id == data.event_id:
        current = getattr(reader.observations, 'current', None)
        if current and reader.active():
            latest = current(data, deadline=reader.deadline)
            samples = (latest,) if latest else ()
    scores = {p: {} for p in positions}
    # Score-only installations keep the verified event totals separately.
    # Never splice those snapshots into a (possibly disputed) player series.
    totals = getattr(reader.source, 'total_rankings', None)
    if not samples and totals and getattr(totals.history, 'source', data.source) == data.source and reader.active():
        view = totals.history.read(data, positions, should_stop=lambda: not reader.active())
        for point in view.points:
            if point.quality != 'valid' or not data.start_ms <= point.time_ms <= data.end_ms:
                continue
            for p, value in zip(positions, point.scores):
                scores[p][point.time_ms] = value
        return scores
    for f in samples:
        if not data.start_ms <= f.stamp <= data.end_ms or f.legacy_archive:
            continue
        values = {}
        for profile, item in f.rows.items():
            p = item.position
            if p in scores:
                values[p] = None if p in values or f.unreliable else item.comparison_score()
                if values[p] is not None and (p, f.stamp) not in owners:
                    owners[p, f.stamp] = Occupant(profile, item, f.stamp)
                else:
                    owners[p, f.stamp] = None
        for p in positions:
            scores[p][f.stamp] = values.get(p)
    return scores


def _scores(reader, data, period, band, owners, archives=None):
    r = reader.request
    if r.arena:
        scores = cutoff_series(reader.repository, r.region, data, band, r.positions, reader.deadline,
                               owners=owners, archives=archives,
                               archived=period.end <= reader.repository.public_queries.clock()*1000)
    else:
        scores = _event_scores(reader, data, r.positions, owners)
    if r.mode == 'periods' and r.window.day:
        try:
            lo, hi = bounds(r, period, period.end, None)
        except PublicQueryError:
            return {}
        scores = {p: ({t: v for t, v in s.items() if t <= hi}
                      if any(lo <= t <= hi and v is not None for t, v in s.items()) else {})
                  for p, s in scores.items()}
    return scores


def _select_periods(request, items):
    items.sort(key=lambda x: (x[0].start, x[0].identity), reverse=True)
    if request.ranges:
        first, last = request.ranges[0]
        if len(request.ranges) == 1 and first == last and request.mode == 'periods':
            # A single explicit season chooses the reference; retain only earlier editions.
            start = next((i for i, (period, *_) in enumerate(items) if period.identity == first), None)
            items = items[start:] if start is not None else []
        else:
            items = [it for it in items if any(a <= it[0].identity <= b for a, b in request.ranges)]
            return request.selection.select(items)
    return request.selection.select(items, default=3)


def historical_report(reader, answer, items):
    r = reader.request
    selected = _select_periods(r, items)
    if not selected:
        raise PublicQueryError('not_found', '没有符合条件的往期榜单。')
    archive, populations = defaultdict(list), defaultdict(list)
    people = defaultdict(dict)
    anchor = None
    limited = False
    for period, data, boards in selected:
        if not reader.active() or limited:
            break
        batch = None
        if r.arena and len(boards) > 1:
            method = 'arena_populations' if r.mode == 'population' else 'arena_timelines'
            fetch_many = getattr(reader.repository.public_queries, method, None)
            if fetch_many:
                batch = fetch_many(r.region, period.identity, [b for _, b in boards], deadline=reader.deadline)
                limited = any(isinstance(v, PublicQueryError) and v.status == 'rate_limited' for v in batch.values())
        for board, band in boards:
            if not reader.active():
                break
            try:
                if r.mode == 'population':
                    fetch = getattr(reader.repository.public_queries, 'arena_population', None)
                    if batch is not None:
                        sample = batch.get((period.identity, band))
                        if isinstance(sample, PublicQueryError):
                            continue
                    else:
                        sample = fetch(r.region, period.identity, band, deadline=reader.deadline) if fetch else None
                    now = int(reader.repository.public_queries.clock()*1000)
                    if not sample or not period.start <= sample[0] <= min(now, period.end):
                        continue
                    populations[board].append((period.identity, *sample))
                else:
                    if limited and not isinstance(batch.get((period.identity, band)), dict):
                        continue
                    owners = {}
                    scores = _scores(reader, data, period, band, owners, batch)
                    people[board][period.identity] = owners
                    if last_stamp(scores) is None:
                        continue
                    archive[board].append((period, scores))
            except PublicQueryError as exc:
                if exc.status == 'rate_limited':
                    limited = True
                    break
                continue
            if anchor is None:
                anchor = period
    if anchor is None:
        if limited:
            raise PublicQueryError('rate_limited', '激奏榜线来源限流，请稍后重试。')
        raise PublicQueryError('no_history', '暂无对应的参赛人数。' if r.mode == 'population'
                               else '没有找到指定档位的历史观测。')
    sections = []
    order = tuple(period.identity for period, _, _ in selected)
    for board, values in populations.items():
        sections.append(report_row(board, values[0][1], population_blocks(values, r.region, order=order)))
    for board, values in archive.items():
        if not r.final and values[0][0].identity != selected[0][0].identity:
            continue
        blocks = period_blocks(values, r.positions, r.region, arena=r.arena, final=r.final,
                               day=r.window.day, order=order, people=people[board])
        if len(r.positions) == 1:
            board = replace(board, title=f'{board.title}  T{r.position}')
        sections.append(report_row(board, last_stamp(values[0][1]), blocks))
    if not sections:
        raise PublicQueryError('no_history', '选定的参照期没有可比较的榜线观测。')
    title = '参赛人数' if populations else '历届对比'
    label = '最终观测' if r.final else f'第{r.window.day}天' if r.window.day else ''
    if len(selected) > 1:
        label = '　'.join(filter(None, (f'参照{"赛季" if r.arena else "活动"} #{anchor.identity}', label)))
    return replace(answer, mode='periods', title=title, filter_label=label, period=anchor, sections=tuple(sections))


def trend_report(reader, answer, data, period, boards):
    r = reader.request
    sections = []
    for board, band in boards:
        if not reader.active():
            break
        try:
            owners = {}
            scores = _scores(reader, data, period, band, owners)
        except PublicQueryError as exc:
            if exc.status == 'rate_limited' and sections:
                break
            raise
        last = last_stamp(scores)
        if last is None:
            continue
        start, end = bounds(r, period, last, default=None)
        subset = [t for seq in scores.values() for t, v in seq.items() if v is not None and start <= t <= end]
        if not subset:
            continue
        start, end = min(subset), max(subset)
        blocks = position_blocks(scores, start, end, r.region, arena=r.arena, opening=period.start, owners=owners)
        if blocks:
            sections.append(report_row(board, end, blocks))
    if not sections:
        raise PublicQueryError('no_history', '所选时段暂无对应档位的观测。')
    title = f'单档走势 · T{r.position}' if len(r.positions) == 1 else '多档走势'
    return replace(answer, mode='periods', period=period, sections=tuple(sections), title=title,
                   filter_label=r.window.label().replace('整季', '全程'))
