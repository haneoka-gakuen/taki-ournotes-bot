"""Event PT actions using the common ranking windows, reports and player analytics."""
from contextlib import nullcontext
from dataclasses import replace

from ..domain.player_watch import Entry, Frame
from ..domain.point_lines import active_points, continuous_window, hourly_speed
from ..domain.public_queries import PublicQueryError
from ..domain.ranking_history import period_blocks, personal_history
from ..domain.ranking_insights import Block, Occupant, occupants_at, signed
from ..domain.ranking_tables import cutoff_changes, cutoff_rates, player_tables
from ..domain.regions import ranking_tokens
from ..domain.watch_activity import Measurement, duel
from ..domain.watch_records import Board, PlayerHistory, WatchAnswer, placement, summarize
from .arena_metrics import bounds, last_stamp, report_row, with_players
from .event_cutoff_query import CutoffRequest, PT_SCOPES, SourceError
from .event_points import read_points
from .player_watch import _Reader, _matches, _period
from .ranking_options import secondary
from .ranking_reports import _select_periods
from .watch_request import parse_watch

BOARD = Board('累计 PT')


def _label(text):
    return (text.replace(' · ', '　').replace('AP', 'PT').replace('本季', '本期')
            .replace('总分', 'PT').replace('分数', 'PT'))


def _blocks(blocks):
    for block in blocks:
        if block.title.startswith('涨跌分布'):
            continue
        keep = [i for i, s in enumerate(block.columns) if s not in ('掉分次数', '最大掉分 AP')]
        rows = block.rows
        if len(keep) != len(block.columns):
            rows = tuple(tuple(row[i] for i in keep) for row in rows)
        yield replace(block, title=_label(block.title), columns=tuple(_label(block.columns[i]) for i in keep), rows=rows)


def _report(answer, title, at, blocks, label=''):
    if not blocks:
        raise PublicQueryError('no_history', '暂无该时段的 PT 观测。')
    return replace(answer, mode='periods', title=title, filter_label=_label(label),
                   sections=(report_row(BOARD, at, _blocks(blocks)),))


def _eligible(event, reader):
    return (event and event.server == reader.request.region and event.source == 'haneoka'
            and (not event.stale or active_points(event, reader.repository.public_queries.clock()))
            and event.provider in (None, 'official') and event.start_ms and event.end_ms
            and event.point_ranking_enabled is True
            and event.point_ranking_status in {'collecting', 'archived', 'finalizing'})


def _scores(reader, event, owners, positions=()):
    request = CutoffRequest(event.server, ranks=positions, board_scope='points')
    board = read_points(event, request, reader.repository.public_queries, reader.deadline,
                        source=reader.source, experiment=getattr(reader.repository, 'point_experiment', None))
    profiles, details = dict(board.profiles), dict(board.details)
    for row in board.rows:
        p = row.position
        if row.ap is not None and (row.name or profiles.get(p)):
            entry = Entry(p, row.rank, row.ap, row.name, details.get(p))
            owners[p, row.observed_ms] = Occupant(profiles.get(p), entry, row.observed_ms)
    scores = {line.position: dict(line.samples) for line in board.lines}
    return scores, 'rate_limited' in board.errors, board.lines


def _hourly_rate(line, end):
    if line.score is not None:
        return line.speed
    # A timeline alone can only describe the report instant, not an earlier endpoint.
    if line.samples and line.samples[-1][0] == end:
        return hourly_speed(line.samples)
    return None


def _fixed(reader, event, answer):
    r = reader.request
    owners = {}
    scores, limited, lines = _scores(reader, event, owners)
    last = last_stamp(scores)
    if not last and limited:
        raise PublicQueryError('rate_limited', '来源限流，请稍后重试。')
    if not last:
        raise PublicQueryError('no_history', '暂无该时段的 PT 观测。')
    try:
        start, end = bounds(r, answer.period, last)
    except PublicQueryError as exc:
        if not limited or exc.status != 'invalid_arguments':
            raise
        bounds(r, answer.period, int(reader.repository.public_queries.clock()*1000))
        raise PublicQueryError('rate_limited', '来源限流，请稍后重试。') from exc
    blocks = []
    window = r.window
    rates = {}
    if r.mode == 'hourly' and not window.dated and not window.whole and window.minutes in (None, 60):
        rates = {line.position: signed(_hourly_rate(line, end)) for line in lines}
    ranks = list(scores)
    for i in range(0, len(ranks), 4):
        group = {p: scores[p] for p in ranks[i:i+4]}
        if r.mode == 'speed':
            blocks.extend(replace(b, leaders=occupants_at(owners, group, start, end))
                          for b in cutoff_changes(group, start, end, r.region))
        else:
            if rates:
                values = tuple(rates[p] for p in group)
            else:
                windows = {p: continuous_window(series, start, end) for p, series in group.items()}
                values = cutoff_rates(windows, start, end)
            blocks.append(Block('时速 PT/h', tuple(f'T{p}' for p in group), (values,),
                                players=(occupants_at(owners, group, start, end),)))
    if not any(v != '—' for block in blocks for row in block.rows for v in row):
        if limited:
            raise PublicQueryError('rate_limited', '来源限流，请稍后重试。')
        raise PublicQueryError('no_history', '暂无该时段的 PT 观测。')
    if limited:
        answer = replace(answer, status='partial')
    return _report(answer, 'PT 分速表' if r.mode == 'speed' else 'PT 时速表', end, blocks, r.window.label(60))


def _target(reader, event, position, profile, pages):
    client = reader.repository.public_queries
    if profile:
        item = client.event_point_player(event, profile, reader.deadline)
    else:
        first = 1+(position-1)//100*100
        if first not in pages:
            pages[first] = client.event_point_page(event, first, reader.deadline)
        item = next((e for e in pages[first] if e.position == position), None)
    if not item or not item.profile or item.value is None:
        raise PublicQueryError('no_history', '暂无该玩家可核对的 PT 观测。')
    return item


def _entry(e):
    return Entry(e.position, e.rank, e.value, e.name, getattr(e, 'detail', None))


def _history(reader, answer, profile):
    r = reader.request
    items = []
    events = reader.available() if reader.observations else ()
    if not r.ranges and not r.anchor_dates and not r.dates:
        try:
            current = reader.source.event(r.region, reader.deadline)
        except SourceError:
            current = None
        if _eligible(current, reader):
            events = (current, *(e for e in events if e.event_id != current.event_id))
    for event in events:
        if not _eligible(event, reader):
            continue
        period = _period(event, False)
        dates = r.dates if profile else r.anchor_dates
        if _matches(period, (), dates, r.region):
            items.append((period, event))
    selected = _select_periods(r, items)
    values, rows, counts, people = [], [], [], {}
    client = reader.repository.public_queries
    for period, event in selected:
        limited = False
        try:
            if profile:
                item = client.event_point_player(event, profile, reader.deadline)
                frame = Frame(item.observed_ms, {profile: _entry(item)}, False) if item and item.value is not None else None
                rows.append((period, (placement(BOARD, frame, profile),)))
            elif r.mode == 'population':
                page = client.event_point_page(event, 1, reader.deadline)
                if page and page[0].maximum:
                    counts.append((f'第{period.identity}期', f'{page[0].maximum:,}', page[0].observed_ms))
            else:
                scores, limited, _ = _scores(reader, event, people.setdefault(period.identity, {}), r.positions)
                if r.window.day:
                    start, end = bounds(r, period, period.end)
                    scores = {p: {t: v for t, v in s.items() if start <= t <= end} for p, s in scores.items()}
                if last_stamp(scores):
                    values.append((period, scores))
        except PublicQueryError as exc:
            if exc.status != 'rate_limited':
                raise
            limited = True
        if limited:
            if not (counts or values or any(s[0].entry for _, s in rows)):
                raise PublicQueryError('rate_limited', '来源限流，请稍后重试。')
            answer = replace(answer, status='partial')
            break
    if rows and (entry := next((s[0].entry for _, s in rows if s[0].entry), None)):
        blocks = tuple(_blocks(personal_history(rows, False)))
        return replace(answer, histories=(PlayerHistory(profile, entry, tuple(rows), blocks=blocks),))
    if counts:
        block = Block('累计 PT 榜', ('活动', '末位名次'), tuple(c[:2] for c in counts))
        return _report(replace(answer, period=selected[0][0]), 'PT 榜人数', counts[0][2], [block])
    if values and (r.final or values[0][0] == selected[0][0]):
        blocks = period_blocks(values, r.positions, r.region, arena=False, final=r.final,
                               day=r.window.day, people=people, order=tuple(p.identity for p, _ in selected))
        return _report(replace(answer, period=values[0][0]), 'PT 历届对比', last_stamp(values[0][1]), blocks)
    raise PublicQueryError('no_history', '暂无符合条件的活动 PT 榜记录。')


def _disagrees(previous, current):
    if previous is None:
        return False
    return (previous.score != current.score or previous.rank != current.rank
            or previous.position is not None and current.position is not None
            and previous.position != current.position)


def _frames(reader, event, targets, start, end):
    last = targets[0].observed_ms
    rows = {e.profile: _entry(e) for e in targets}
    if len(rows) != len(targets) or any(e.observed_ms != last for e in targets):
        raise PublicQueryError('no_history', '没有找到可核对的同时观测。')
    remote = getattr(reader.repository, 'pt_history', None)
    remote_start, remote_end = max(start, event.start_ms), min(end, last)
    # Projecting current UIDs cannot recover former top-ten occupants.
    past_race = reader.request.mode == 'race' and end < last
    include_all = past_race or reader.request.include_all
    # Head-only history is an optional source for short, live advanced queries.
    # Choose the legacy source before any read for unsupported scope. In particular,
    # basic 查岗 and deep/archived commands must not lose their previous behavior.
    if (not include_all and remote is not None and event.server in remote.regions
            and reader.request.mode in ('race', 'duel', 'rest', 'activity')
            and event.point_ranking_status == 'collecting'
            and event.start_ms <= reader.repository.public_queries.clock()*1000 < event.end_ms
            and 0 <= remote_end-remote_start <= 72*3_600_000
            and all(type(e.position) is int and 1 <= e.position <= 100 for e in targets)):
        # Stored identity frames form a single evidence stream; never splice in
        # current public windows or the local experiment after a remote read.
        frames = remote.frames(event, targets, remote_start, remote_end, reader.deadline)
        if reader.request.mode == 'race' and (not frames or
                {e.position for e in frames[-1].rows.values() if e.position and e.position <= 10} != set(range(1, 11))):
            raise PublicQueryError('no_history', '暂无该时段的前十 PT 观测。')
        return _continuous_points(frames)
    store = getattr(reader.repository, 'point_experiment', None)
    frames = store.frames(event, rows, min(end, last), start=start,
                          include_all=include_all, top_endpoint=past_race, current_at=last) if store else []
    unreliable = False
    if frames and frames[-1].stamp == last:
        prior = frames.pop()
        unreliable = prior.unreliable or any(
            _disagrees(prior.rows.get(k), v)
            for k, v in rows.items())
        if unreliable:
            frames = []
    # Corrections after a dated window must not invalidate observations inside it.
    if start <= last <= end:
        frames.append(Frame(last, rows, False, unreliable=unreliable))
    return _continuous_points(frames)


def _continuous_points(frames):
    # A decrease in cumulative points is a discontinuity, never a negative gain.
    seen = {}
    for i in range(len(frames)-1, -1, -1):
        if frames[i].unreliable:
            continue
        for k, entry in frames[i].rows.items():
            if k in seen and entry.score > seen[k]:
                return frames[i+1:]
            seen[k] = entry.score
    return frames


def _execute(reader):
    r = reader.request
    answer = WatchAnswer(r.region, True, r.mode, points=True)
    if r.mode == 'periods' or r.mode == 'history' and r.profile or (
            r.mode == 'population' and (r.ranges or r.anchor_dates or r.selection.recent != 1)):
        return _history(reader, answer, r.profile)
    if r.anchor and not r.anchor_dates and not r.anchor_selection.offset:
        try:
            current = reader.source.event(r.region, reader.deadline)
        except SourceError:
            current = None
        if current and current.event_id == str(r.anchor):
            reader.archive = (current,)
    if reader.archive is None and not reader.observations and (r.anchor or r.anchor_dates or r.anchor_selection.offset):
        raise PublicQueryError('no_history', '暂无指定活动的 PT 观测。')
    event = reader.anchor()
    if not _eligible(event, reader):
        raise PublicQueryError('empty', '该期暂无可用的活动 PT 榜。')
    period = _period(event, False)
    answer = replace(answer, period=period)
    if r.mode in ('speed', 'hourly'):
        return _fixed(reader, event, answer)
    pages = {}
    if r.mode in ('race', 'population'):
        page = pages[1] = reader.repository.public_queries.event_point_page(event, 1, reader.deadline)
        if r.mode == 'population':
            if not page or not page[0].maximum:
                raise PublicQueryError('no_history', '暂无活动 PT 榜末位名次。')
            block = Block('累计 PT 榜', ('活动', '末位名次'), ((f'第{period.identity}期', f'{page[0].maximum:,}'),))
            return _report(answer, 'PT 榜人数', page[0].observed_ms, [block])
        targets = [e for e in page[:10] if e.profile and e.value is not None]
        ref = None
        if not targets:
            raise PublicQueryError('no_history', '暂无前十玩家的 PT 观测。')
        start, end = bounds(r, period, targets[0].observed_ms)
        if r.profile or r.position and end >= targets[0].observed_ms:
            other = _target(reader, event, r.position, r.profile, pages)
            ref = other.profile
            if all(e.profile != ref for e in targets):
                targets.append(other)
    else:
        targets = [_target(reader, event, r.position, r.profile, pages)]
        if r.mode == 'history':
            reader.archive = None
            return _history(reader, answer, targets[0].profile)
        if r.opponent:
            targets.append(_target(reader, event, *r.opponent, pages))
    last = targets[0].observed_ms
    if r.mode in ('duel', 'rest', 'activity'):
        default = 60 if r.mode == 'duel' else 1440 if r.mode == 'activity' else None
        start, end = bounds(r, period, last, default=default)
    elif r.mode != 'race':
        start, end = period.start, last
    frames = [f for f in _frames(reader, event, targets, start, end) if f.stamp <= end]
    if not frames or r.mode in ('race', 'duel', 'rest', 'activity') and len(frames) < 2:
        raise PublicQueryError('no_history', '暂无该时段的连续 PT 观测。')
    if r.mode == 'race':
        finish = frames[-1]
        if finish.unreliable:
            raise PublicQueryError('no_history', '暂无该时段的前十 PT 观测。')
        selected = {e.position: key for key, e in finish.rows.items() if e.position and e.position <= 10}
        if not selected:
            raise PublicQueryError('no_history', '暂无该时段的前十 PT 观测。')
        if r.position and finish.stamp != last:
            ref = selected.get(r.position)
            if ref is None:
                raise PublicQueryError('no_history', '暂无该时段参照名次的 PT 观测。')
        blocks = player_tables(frames, selected, r.region, include_all=r.include_all, intervals=True,
                               race=True, reference=ref, detail=True)
        # Historical frame keys can be anonymous. They are for comparison only.
        owners = {(p, last): Occupant(key, finish.rows[key], last) for p, key in selected.items()
                  if finish.stamp == last}
        blocks = with_players(blocks, frames, selected, owners, include_all=r.include_all)
        return _report(answer, 'PT 前十竞速', finish.stamp, blocks, r.window.label(60))
    if r.mode == 'duel':
        keys = [e.profile for e in targets]
        blocks = duel(frames, keys, None, r.region, allow_zero=True)
        if not blocks:
            raise PublicQueryError('no_history', '暂无两位玩家的共同 PT 观测。')
        sections = tuple(replace(placement(Board('累计 PT  ' + 'AB'[i]), frames[-1], k),
                                 measurement=Measurement(blocks=tuple(_blocks(blocks)) if i else ()))
                         for i, k in enumerate(keys))
        return replace(answer, sections=sections, filter_label=r.window.label(60))
    row = summarize(BOARD, frames, targets[0].profile, period, mode=r.mode, region=r.region, arena=True,
                    event_points=True, hours=None if r.window.dated else r.hours, rest_minutes=r.rest_minutes)
    data = row.measurement
    data = replace(data, metrics=tuple((_label(k), _label(v)) for k, v in data.metrics),
                   columns=tuple(map(_label, data.columns)), rows=data.rows[:r.recent], blocks=tuple(_blocks(data.blocks)))
    records = row.records
    if r.mode == 'records':
        records = tuple(replace(c, changes=()) for c in r.filters.apply(records, period.start, r.region))
    label = r.filters.label
    if r.mode in ('rest', 'activity'):
        window = r.window.label(1440 if r.mode == 'activity' else None).replace('整季', '整期')
        label = '　'.join(filter(None, (
            '' if r.mode == 'rest' and window == '整期' else window,
            f'最近 {r.recent} 次' if r.recent else '',
            f'PT 持平超过 {r.rest_minutes} 分钟' if r.mode == 'rest' else '')))
    return replace(answer, sections=(replace(row, measurement=data, records=records),),
                   title='PT ' + answer.heading, filter_label=label)


def point_action(arguments, repository, default):
    text = ranking_tokens(arguments)
    if '"' in text or '段位分布' in text.split():
        return None
    rest = [w for w in text.split() if w.casefold() not in PT_SCOPES]
    explicit = len(rest) != len(text.split())
    action = secondary(' '.join(rest), True)
    if not action or action[0] == '档线走势' or not explicit and action[0] in ('查岗', '历届对比'):
        return None
    try:
        r = parse_watch(action[1], points=True, default=default, action=action[0])
        reader = _Reader(repository, r)
        archive = getattr(reader.observations, 'archive', None)
        with reader.source.foreground(), (archive.query_scope() if archive else nullcontext()):
            return _execute(reader)
    except (PublicQueryError, SourceError) as exc:
        message = str(exc) if isinstance(exc, PublicQueryError) else '活动 PT 榜暂不可用。'
        return WatchAnswer(default, True, 'main', status=getattr(exc, 'status', 'data_unavailable'),
                           points=True, message=message)
    except ValueError:
        return WatchAnswer(default, True, 'main', status='invalid_arguments', points=True,
                           message='请检查 PT 榜查询条件，例如 /查榜线 PT 查岗 T10 或 /查榜线 PT 时速表。')
