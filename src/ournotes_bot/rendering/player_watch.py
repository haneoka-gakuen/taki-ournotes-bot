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
from .cutoff_html import _card, _exact, _identity, _requests, _slots
from .html_sheet import HtmlSheet
from .ranking_insights import artwork, layout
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
    period, rows = pair
    if all(r.state == '未进前百' for r in rows):
        return 155
    return max(510 if period.art else 240, 120 + 100 * len(rows))


def _block_groups(blocks, limit):
    """Measure full-size wrapped cells. Split only between rows and repeat headings."""
    current, height = [], 0
    for block, _, rows, need in layout(blocks):
        if need > limit and rows:
            pieces = []
            # Keep the row layout on continuations even for anonymous finishers.
            people = block.players
            if people:
                people += ((),) * max(0, len(block.rows) - len(people))

            def section(start, stop):
                return replace(block, rows=block.rows[start:stop], players=people[start:stop],
                               leaders=block.leaders if start == 0 else ())

            start, size = 0, 126 + rows[0][1]
            for i, (_, h) in enumerate(rows[1:]):
                if i > start and size+h > limit:
                    pieces.append((section(start, i), size))
                    start, size = i, 126+rows[0][1]
                size += h
            pieces.append((section(start, None), size))
        else:
            pieces = [(block, need)]
        for item, size in pieces:
            if current and height+size > limit:
                yield tuple(current), height
                current, height = [], 0
            current.append(item)
            height += size
    if current:
        yield tuple(current), height


def paginate(answer, *, limit=MAX_IMAGE_EDGE - 1400):
    """Keep a player together whenever possible. Continue a single oversized player with a repeated header."""
    if answer.histories:
        def height(h):
            return 265 + sum(map(_period_height, h.periods)) + sum(s[-1] for s in layout(h.blocks))
        for players in _chunks(answer.histories, height, limit):
            if len(players) == 1 and height(players[0]) > limit:
                for blocks, _ in _block_groups(players[0].blocks, limit - 265):
                    yield replace(answer, histories=(replace(players[0], periods=(), blocks=blocks),))
                for part in _chunks(players[0].periods, _period_height, limit - 265):
                    yield replace(answer, histories=(replace(players[0], periods=part, blocks=()),))
            else:
                yield replace(answer, histories=players)
    elif answer.arena and answer.mode == 'main' and any(s.daily_history for s in answer.sections):
        for rows in _chunks(answer.sections, lambda _: 3800, limit):
            yield replace(answer, sections=rows)
    elif answer.mode == 'periods':
        parts = []
        for row in answer.sections:
            for blocks, h in _block_groups(row.measurement.blocks, limit-160):
                parts.append((replace(row, measurement=replace(row.measurement, blocks=blocks)), h+160))
        for group in _chunks(parts, lambda item: item[1], limit):
            yield replace(answer, sections=tuple(row for row, _ in group))
    elif answer.mode == 'duel':
        for i in range(0, len(answer.sections), 2):
            yield replace(answer, sections=answer.sections[i:i+2])
    elif answer.mode == 'speed':
        row, = answer.sections
        data = row.measurement
        groups = list(_chunks(data.rows, lambda _: 1, 24))
        changes = data.blocks[1] if len(data.blocks) > 1 else None
        extra = list(_chunks(changes.rows, lambda _: 1, 24)) if changes else []
        for i in range(max(len(groups), len(extra))):
            blocks = data.blocks[:1] if i == 0 else ()
            if i < len(extra):
                blocks += (replace(changes, rows=extra[i]),)
            table = replace(data, rows=groups[i] if i < len(groups) else (), blocks=blocks)
            yield replace(answer, sections=(replace(row, measurement=table),))
    elif answer.mode in ('activity', 'rest'):
        height_per_row = 100 if answer.mode == 'rest' else 90
        overhead = 1050 if answer.mode == 'rest' else 1850

        def height(row):
            return overhead + height_per_row * len(row.measurement.rows)
        for rows in _chunks(answer.sections, height, limit):
            if len(rows) == 1 and height(rows[0]) > limit and rows[0].measurement.rows:
                row = rows[0]
                for part in _chunks(row.measurement.rows, lambda _: height_per_row, limit - overhead):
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


def report_profiles(answer):
    for row in answer.sections:
        for block in row.measurement.blocks:
            for group in (block.leaders, *block.players):
                for person in group:
                    if person.entry.detail:
                        yield person.entry.detail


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


def _ticks(start, end, region, intervals, fmt='%m/%d %H:%M'):
    """Keep labels distinct for short, irregular observation windows."""
    intervals = min(intervals, max(1, (end - start) // 60_000))
    if end - start < 60_000:
        fmt = '%H:%M:%S'
    return [datetime.fromtimestamp((start + (end-start)*i/intervals) / 1000, region.tz).strftime(fmt)
            for i in range(intervals + 1)]


def _measurements(data, region, speed, unit='AP'):
    """Project the same table groups and signed scatter coordinates for both renderers."""
    tables = []
    if data.rows:
        group = len(data.columns) - 1
        if speed:
            longest = max(len(v) for row in data.rows for v in row[1:])
            group = 10 if longest <= 5 else 5 if longest <= 10 else 2
        for i in range(1, len(data.columns), group):
            tables.append([(row[0], *row[i:i+group]) for row in (data.columns, *data.rows)])

    plot = None
    if data.paths:
        start, end = data.paths[0][0][0], data.paths[-1][-1][0]
        values = [v for path in data.paths for _, v in path]
        low, high = min(values), max(values)
        if low == high:
            low, high = low - 1, high + 1
        # Keep the full AP label at 41 px, including the sign, separators and unit.
        upper, lower = f'{high:,} {unit}', f'{low:,} {unit}'
        left = max(230, 52 + max(len(upper), len(lower)) * 22)
        intervals = min(4, max(1, (1540 - left) // 265))
        plot = {'ticks': _ticks(start, end, region, intervals), 'high': upper, 'low': lower, 'left': left,
                'paths': [[((t-start)/(end-start), (high-v)/(high-low)) for t, v in path]
                          for path in data.paths]}
    elif data.dots:
        start, end = data.bounds
        low = min(0, min(v for _, v in data.dots))
        high = max(0, max(v for _, v in data.dots))
        plot = {'ticks': _ticks(start, end, region, 4),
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

    personal = answer.arena and answer.mode in ('main', 'rest')
    resting = answer.mode == 'rest'
    filters, threshold = answer.filter_label, ''
    if resting:
        prefix, _, tail = filters.rpartition('　')
        if tail.startswith(('AP 持平超过 ', 'PT 持平超过 ')) and tail.endswith(' 分钟'):
            filters, threshold = prefix, tail

    def clock(stamp, fmt='%m/%d %H:%M'):
        return datetime.fromtimestamp(stamp / 1000, region.tz).strftime(fmt)

    # Only the composite artwork goes to the browser. Avoid shipping each portrait twice.
    media = {}
    report_art = resolve(media, _requests((dict(d, cards=[]) for d in report_profiles(answer)), catalogs), load)

    def prepare(person):
        detail = person.entry.detail or {}
        links = (detail.get('profileCard') or {}).get('thumbnailUrls', ())
        thumb = next((thumbnails[url] for url in links if thumbnails.get(url)), None)
        return dict(profileId=person.profile, name=person.entry.name, thumbnail=attach(media, thumb),
                    **_identity(dict(detail, cards=[]), catalogs, report_art))

    def section(row):
        changed = row.deck_changed
        recent = None
        measured = _measurements(row.measurement, region, answer.mode == 'speed', 'PT' if answer.points else 'AP')
        measured.update(artwork(row.measurement.blocks, files, prepare=prepare, media=media,
                                region=answer.region, unit='PT' if answer.points else 'AP' if answer.arena else '分',
                                observed=row.observed))
        gains = () if resting else row.gains
        if personal and row.entry:
            if resting:
                (label, count), *totals = measured['metrics']
                measured['metrics'] = [(threshold or label, count if count == '暂无' else count + ' 段'), *totals]
            else:
                recent = len(row.records)
                if recent > 5 and all(abs(r.delta) < 1_000_000 for r in row.records):
                    recent = (recent + 1) // 2
                measured['rankBreaks'] = row.rank_breaks
                if row.points:
                    left = row.points[0][0]
                    right = max(row.points[-1][0], min(row.observed, answer.period.end or row.observed))
                    across = clock(left)[:5] != clock(right)[:5]
                    wide = not recent or recent < len(row.records)
                    count = 4 if wide else 1 if across else 2
                    fmt = '%m/%d %H:%M' if across else '%H:%M'
                    measured['rankTicks'] = _ticks(left, right, region, count, fmt)
                daily = [(at, v) for at, v in gains if v is not None]
                if not daily:
                    gains = ()
                if len(daily) == 1:
                    at, value = daily[0]
                    measured['daily'] = [clock(at, '%m/%d'), _exact(value)]
                    gains = ()
            start = (row.measurement.paths[0][0][0] if resting and row.measurement.paths else
                     row.points[0][0] if not resting and row.points else None)
            if row.visible:
                observed = clock(row.visible)
                if start and start < row.visible and not row.state:
                    end = observed[6:] if clock(start)[:5] == observed[:5] else observed
                    measured['observedLabel'] = '观测 ' + clock(start) + '–' + end
                else:
                    measured['observedLabel'] = ('最后上榜 ' if row.state else '观测于 ') + observed
        return {**standing(row), **measured,
                'player': player(row.profile, row.entry) if row.entry else None,
                'visible': row.visible, 'observed': row.observed, 'best': row.best, 'prior': None if resting else row.prior,
                'marker': '' if resting else row.marker,
                'priorStamp': None if resting else row.prior_stamp, 'gains': [(at, _exact(v)) for at, v in gains],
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
             'histories': [{'player': player(h.profile, h.entry), 'origins': h.origins, **artwork(h.blocks, files),
                            'periods': [past(period, rows) for period, rows in h.periods]} for h in answer.histories]}
    if answer.points:
        model['eventPoints'] = True
        # The source observation is a lower bound for the display clock.
        model['now'] = max([model['now'], *(s.observed for s in answer.sections if s.observed)])
    if any(row.get('insights') for row in (*model['sections'], *model['histories'])):
        model['hasInsights'] = True
    # Older cutoff templates accept watch payloads but silently omit all AP measurements.
    if personal:
        period = answer.period
        state = ''
        if period.start and period.end:
            state = '尚未开始' if model['now'] < period.start else '已结束' if model['now'] > period.end else '进行中'
        dates = [(key, clock(at, '%Y/%m/%d %H:%M'))
                 for key, at in (('赛季开始', period.start), ('赛季结束', period.end)) if at]
        if answer.points:
            dates = [(k.replace('赛季', '活动'), v) for k, v in dates]
        model.update(personal=True, title=answer.heading, labels=dates,
                     filter='　'.join(filter(None, (state, filters, model['pages']))))
        return HtmlSheet('cutoff-ap-detail', model, files, 1680, 1)
    needs_ap = answer.arena and answer.mode in ('activity', 'speed')
    return HtmlSheet('cutoff-ap' if needs_ap else 'cutoff', model, files, 1680, 1)
