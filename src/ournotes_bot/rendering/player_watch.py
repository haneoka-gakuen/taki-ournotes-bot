# L3
# Input: Completed personal standings and authenticated, request-local artwork.
# Output: Paginated chart models shared by HTML and Pillow.
# Pos: Rendering / Player standings, changes and past seasons.
# Effects: Resolves only supplied media, no ranking or history requests.
from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from ..domain.query_images import MAX_IMAGE_EDGE
from ..domain.regions import REGIONS
from .cutoff_html import _card, _exact, _requests, _slots
from .html_sheet import HtmlSheet
from .ranking_html_assets import attach, region_hours, resolve


def _chunks(items, height, limit):
    current, size = [], 0
    for item in items:
        need = height(item)
        if current and size + need > limit:
            yield tuple(current)
            current, size = [], 0
        current.append(item)
        size += need
    if current:
        yield tuple(current)


def _record_height(record):
    if record.initial:
        return 228
    count = len(record.changes or ())
    return 95 if not count else 244 if count <= 3 else 480


def _period_height(pair):
    _, rows = pair
    return 155 if all(r.state == '未进前百' for r in rows) else 120 + 100 * len(rows)


def paginate(answer, *, limit=MAX_IMAGE_EDGE - 1400):
    """Keep a player together whenever possible. Continue a single oversized player with a repeated header."""
    if answer.histories:
        def height(h):
            return 265 + sum(map(_period_height, h.periods))
        for players in _chunks(answer.histories, height, limit):
            if len(players) == 1 and height(players[0]) > limit:
                for part in _chunks(players[0].periods, _period_height, limit - 265):
                    yield replace(answer, histories=(replace(players[0], periods=part),))
            else:
                yield replace(answer, histories=players)
    elif answer.mode == 'speed':
        row, = answer.sections
        for part in _chunks(row.measurement.rows, lambda _: 1, 24):
            table = replace(row.measurement, rows=part)
            yield replace(answer, sections=(replace(row, measurement=table),))
    elif answer.mode in ('activity', 'rest'):
        def height(row):
            return 1050 + 90 * len(row.measurement.rows)
        for rows in _chunks(answer.sections, height, limit):
            if len(rows) == 1 and height(rows[0]) > limit and rows[0].measurement.rows:
                row = rows[0]
                for part in _chunks(row.measurement.rows, lambda _: 90, limit - 1050):
                    table = replace(row.measurement, rows=part)
                    yield replace(answer, sections=(replace(row, measurement=table),))
            else:
                yield replace(answer, sections=rows)
    elif answer.mode == 'records':
        def height(row):
            return 490 + sum(map(_record_height, row.records))
        for rows in _chunks(answer.sections, height, limit):
            if len(rows) == 1 and height(rows[0]) > limit:
                for part in _chunks(rows[0].records, _record_height, limit - 490):
                    yield replace(answer, sections=(replace(rows[0], records=part),))
            else:
                yield replace(answer, sections=rows)
    else:
        yield answer


def periods(answer):
    """One copy of each period's verified artwork references, even on a multi-player history."""
    if answer.period:
        yield answer.period, answer.sections
    seen = set()
    for player in answer.histories:
        for period, rows in player.periods:
            if period.identity not in seen:
                seen.add(period.identity)
                yield period, rows


def profiles(answer):
    for row in (*answer.sections, *answer.histories):
        if row.entry and row.entry.detail:
            yield row.entry.detail


def _decks(answer):
    for item in profiles(answer):
        yield {'favoriteMemberCardId': item.get('favoriteMemberCardId')} if answer.histories else item
    if answer.mode == 'records':
        for row in answer.sections:
            for record in row.records:
                if record.initial:
                    yield record.entry.detail or {}
                for before, after in record.changes or ():
                    yield {'cards': [before]}
                    yield {'cards': [after]}


def _measurements(data, region, speed):
    """Project the same table groups and signed scatter coordinates for both renderers."""
    tables = []
    if data.rows:
        group = len(data.columns) - 1
        if speed:
            longest = max(len(v) for row in data.rows for v in row[1:])
            group = 10 if longest <= 5 else 5 if longest <= 10 else 2
        for i in range(1, len(data.columns), group):
            tables.append([(row[0], *row[i:i+group]) for row in (data.columns, *data.rows)])
    def ticks(start, end):
        return [datetime.fromtimestamp((start + (end-start)*i/4) / 1000, region.tz).strftime('%m/%d %H:%M')
                for i in range(5)]

    plot = None
    if data.paths:
        start, end = data.paths[0][0][0], data.paths[-1][-1][0]
        values = [v for path in data.paths for _, v in path]
        low, high = min(values), max(values)
        if low == high:
            low, high = low - 1, high + 1
        plot = {'ticks': ticks(start, end), 'high': f'{high:,} AP', 'low': f'{low:,} AP',
                'paths': [[((t-start)/(end-start), (high-v)/(high-low)) for t, v in path]
                          for path in data.paths]}
    elif data.dots:
        start, end = data.bounds
        low = min(0, min(v for _, v in data.dots))
        high = max(0, max(v for _, v in data.dots))
        plot = {'ticks': ticks(start, end),
                'high': f'{high:,}', 'low': f'{low:,}', 'zero': high / (high-low),
                'dots': [((t-start) / (end-start), (high-v) / (high-low), v > 0) for t, v in data.dots]}
    return {'metrics': data.metrics, 'tables': tables, 'plot': plot}


def build_watch(answer, *, catalogs, assets, load, thumbnails, page=1, pages=1):
    region = REGIONS[answer.region]
    now = datetime.now(region.tz)
    files = {}
    art = resolve(files, _requests(_decks(answer), catalogs), load)
    covers = {url: attach(files, image) for url, image in assets.items()}
    member, support = catalogs

    def cards(pair):
        return {'member': _card(pair, 'member', member, art),
                'support': _card(pair, 'support', support, art)}

    def deck(detail):
        slots = _slots(detail)
        return [cards(slots.get(i, {})) for i in range(5)] if slots else []

    def player(profile, entry):
        detail = (entry.detail or {}) if entry else {}
        level = None
        if member and type(exp := detail.get('rankExp')) is int:
            curve = next(iter(member.values())).catalog.get('player_levels', ())
            level = max((v['rank'] for v in curve if v['exp'] <= exp), default=None)
        links = (detail.get('profileCard') or {}).get('thumbnailUrls', ())
        thumb = next((thumbnails[url] for url in links if thumbnails.get(url)), None)
        return {'id': profile, 'name': entry.name if entry else '', 'level': level,
                'power': detail.get('totalPower') or None, 'thumbnail': attach(files, thumb),
                'favorite': _card(detail, 'favoriteMember', member, art),
                'cards': [] if answer.histories else deck(detail)}

    def event(period):
        return {'id': period.identity, 'title': period.title, 'start': period.start, 'end': period.end,
                'banner': covers.get(period.art)}

    def standing(row):
        return {'title': row.board.title, 'music': row.board.music_id, 'cover': covers.get(row.board.art),
                'band': row.board.band, 'rank': row.entry.rank if row.entry else None, 'state': row.state,
                'score': _exact(row.entry.score) if row.entry else None}

    def record(item, show_initial):
        return {'stamp': item.stamp, 'delta': _exact(item.delta), 'score': _exact(item.entry.score),
                'rank': item.entry.rank, 'previous': item.previous, 'crossed': item.crossed,
                'first': item.initial, 'initial': deck(item.entry.detail or {}) if item.initial and show_initial else [],
                'changes': None if item.changes is None else [
                    {'slot': a['slot'] + 1, 'before': cards(a), 'after': cards(b),
                     'member': a['memberCardId'] != b['memberCardId'],
                     'support': a['supportCardId'] != b['supportCardId']} for a, b in item.changes]}

    def section(row):
        changed = row.deck_changed
        recent = None
        if answer.arena and answer.mode == 'main' and row.entry:
            recent = len(row.records)
            if recent > 5 and all(abs(r.delta) < 100_000 and r.entry.score < 1_000_000
                                  and (r.previous or 0) <= 100 and (r.entry.rank or 0) <= 100 for r in row.records):
                recent = (recent + 1) // 2
        return {**standing(row), **_measurements(row.measurement, region, answer.mode == 'speed'),
                'player': player(row.profile, row.entry) if row.entry else None,
                'visible': row.visible, 'observed': row.observed, 'best': row.best, 'prior': row.prior,
                'marker': row.marker,
                'priorStamp': row.prior_stamp, 'gains': [(at, _exact(v)) for at, v in row.gains],
                'points': () if answer.mode in ('activity', 'rest') else row.points,
                'recent': recent,
                'records': [record(item, changed) for item in row.records]}

    def past(period, rows):
        return {**event(period), 'rows': [standing(row) for row in rows],
                'outside': all(row.state == '未进前百' for row in rows)}

    model = {'mode': 'watch', 'kind': answer.mode, 'heading': answer.heading, 'arena': answer.arena,
             'region': region.label, 'zone': region_hours(region), 'timezone': region.zone_label,
             'positions': [], 'year': now.year, 'now': int(now.timestamp() * 1000),
             'filter': answer.filter_label, 'pages': f'{page}/{pages}' if pages > 1 else '',
             'event': event(answer.period) if answer.period else None,
             'sections': [section(row) for row in answer.sections],
             'histories': [{'player': player(h.profile, h.entry), 'origins': h.origins,
                            'periods': [past(period, rows) for period, rows in h.periods]} for h in answer.histories]}
    # Older cutoff templates accept watch payloads but silently omit all AP measurements.
    if answer.arena and answer.mode in ('main', 'rest'):
        return HtmlSheet('cutoff-ap-detail', model, files, 1680, 1)
    needs_ap = answer.arena and answer.mode in ('activity', 'speed')
    return HtmlSheet('cutoff-ap' if needs_ap else 'cutoff', model, files, 1680, 1)
