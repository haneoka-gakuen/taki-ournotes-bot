# L3: Public song selection, playable releases and same-level FC comparisons for chat.
# Effects: One identity-checked metrics snapshot and its optional same-release references.
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from itertools import zip_longest
from statistics import median

from ..data import DataError
from ..domain.meta_query import DIFFICULTIES, MetaError, MetaSong
from ..domain.regions import CURRENT_REGION, REGIONS
from .entity_lexicon import BANDS

_GOALS = {'list': '曲目', 'latest': '最近实装', 'harder': '偏难候选', 'easier': '偏易候选',
          'both': '偏难和偏易候选', 'fc_high': '全连负荷从高到低'}
_BAD_VERSION = '歌曲目录和谱面指标版本不一致，暂时无法合并比较。'
# With fewer than three observations the median has no interior comparison.
_MIN_PEERS = 3


@dataclass(frozen=True)
class _Candidate:
    song: MetaSong
    level: int | None
    fc: tuple[float, str] | None
    date: str
    peak: tuple[int, int] | None


def _debut_dates(repository, source):
    # Use the already verified effective first-play dates, including early events.
    # Never use a foreign edition's date, a placeholder or a future release.
    region = CURRENT_REGION.get()
    if region.catalog != source.server:
        region = REGIONS['jp' if source.server == 'jp' else 'tw']
    view = repository.capture_catalog()
    if view.metadata.get('catalog_server') != source.server:
        view = repository.for_query_region(region).capture_catalog()
    raw = view.source_snapshot or {}
    identity = raw.get('identities', {}).get(source.server, {})
    if (view.cache_state == 'stale' or view.metadata.get('catalog_server') != source.server
            or identity.get('releaseId') != source.release_id or identity.get('sourceId') != source.source_id):
        raise MetaError('source_incomplete', _BAD_VERSION)
    visible = raw['documents'][source.server]['songs']
    now = datetime.now(region.tz)
    result = {}
    for song in view.songs:
        date = song.catalog.get('available_at')
        if (str(song.id) not in visible or not isinstance(date, str)
                or song.catalog.get('chart_source', {}).get('memory_only')):
            continue
        try:
            parsed = datetime.fromisoformat(date.replace('/', '-')).replace(tzinfo=region.tz)
        except ValueError:
            continue
        if parsed <= now:
            result[str(song.id)] = parsed.strftime('%Y/%m/%d %H:%M')
    return result


def _select(snapshot, difficulty, low, high, bands, dates, rates):
    peers = defaultdict(list)
    selected, unknown = [], 0
    index = DIFFICULTIES.index(difficulty.lower()) if difficulty else None
    for song in snapshot.songs:
        level = fc = peak = None
        if index is not None:
            values = dict(song.charts[index])
            if 'play_level' not in values:
                continue
            level = values['play_level']
            if level is not None and not low <= level <= high:
                continue
            if song.references:
                fc = song.references[index].fc
            if fc and level is not None:
                # Form peers *before* the requested band restriction.
                peers[level].append(fc[0])
            rate = rates.get(f'{song.song_id}:{index}')
            peak = rate.peak if rate else None
        if bands and song.band_ids and not bands.intersection(song.band_ids):
            continue
        if (index is not None and level is None) or (bands and not song.band_ids):
            unknown += 1
            continue
        selected.append(_Candidate(song, level, fc, dates.get(song.song_id, ''), peak))
    return selected, unknown, {lv: (median(group), len(group)) for lv, group in peers.items()}


def _rank(rows, goal, peers):
    # The stable secondary order never breaks a factual tie.
    rows = sorted(rows, key=lambda r: int(r.song.song_id))
    if goal == 'list':
        return sorted(rows, key=lambda r: r.level or 0)
    if goal == 'latest':
        return sorted(rows, key=lambda r: r.date, reverse=True)
    if goal == 'fc_high':
        return sorted(rows, key=lambda r: r.fc[0], reverse=True)
    if goal == 'both':
        harder = _rank(rows, 'harder', peers)
        easier = _rank(rows, 'easier', peers)
        return [r for pair in zip_longest(harder, easier) for r in pair if r]
    direction = 1 if goal == 'harder' else -1
    # The estimate must depart from both the nominal level and the cohort
    # median in the requested direction. Do not declare a fixed fraud threshold.
    candidates = [r for r in rows if peers[r.level][1] >= _MIN_PEERS
                  and direction * (r.fc[0] - peers[r.level][0]) > 0
                  and direction * (r.fc[0] - r.level) > 0]
    return sorted(candidates, key=lambda r: -direction * _rank_value(r, goal, peers))


def _rank_value(row, goal, peers):
    if goal == 'fc_high':
        return row.fc[0]
    # Avoid floating point noise when the same offset occurs in different cohorts.
    return round(row.fc[0] - peers[row.level][0], 8)


def _item(row, goal, peers, duplicate, tied):
    title = f'《{row.song.title}》'
    if duplicate:
        title += ' ID ' + row.song.song_id
    if row.level:
        title += f' {row.level}级'
    if goal == 'list':
        return title
    if goal == 'latest':
        return title + ' · ' + row.date
    estimate, confidence = row.fc
    center, size = peers[row.level]
    direction = ('偏难 ' if estimate > center else '偏易 ') if goal == 'both' else ''
    tie = '并列 ' if tied else ''
    line = (f'{direction}{tie}{title} · FC {estimate:g}（{estimate - row.level:+g}，可信度{confidence}）'
            f' · 同级中位 {center:g}（{size} 张）')
    if row.peak:
        ms, count = row.peak
        line += f' · {ms/1000:.1f} 秒起 2 秒 {count} 个判定'
    return line


def _group(group, goal, peers, band, duplicate, limit):
    ranked = _rank(group, goal, peers)
    # For a tiny requested cohort show observations, never relative advice.
    factual = (goal in ('harder', 'easier', 'both') and group
               and all(peers[r.level][1] < _MIN_PEERS for r in group))
    if factual:
        ranked = _rank(group, 'list', peers)
    label = (BANDS[band] + ' · ' if band else '') + ('仅列估值' if factual else _GOALS[goal])
    if not ranked:
        return label + ' · 暂无可核实的候选', []
    direction = 'fc_high' if factual else goal
    ties = Counter(_rank_value(r, direction, peers) for r in ranked) if goal not in ('list', 'latest') else {}
    items = []
    for row in ranked[:limit]:
        tied = ties and ties[_rank_value(row, direction, peers)] > 1
        line = _item(row, direction, peers, duplicate[row.song.title] > 1, tied)
        items.append((row.song.song_id, line))
    return label, items


def _report(snapshot, rows, unknown, peers, difficulty, low, high, band_ids, goal, limit, stats):
    server = '日服' if snapshot.source.server == 'jp' else '国际服'
    scope = [server]
    if difficulty:
        scope.append(difficulty)
        if (low, high) != (1, 40):
            scope.append((str(low) if low == high else f'{low}～{high}') + '级')
    if set(band_ids) == set(BANDS):
        scope.append('五团')
    goal_fc = goal not in ('list', 'latest')
    comparable = goal in ('harder', 'easier', 'both')
    usable = rows
    if goal_fc:
        usable = [r for r in rows if r.fc]
    elif goal == 'latest':
        usable = [r for r in rows if r.date]
    unit = '张' if difficulty else '首'
    notices = []
    if unknown:
        notices.append(f'另有 {unknown} 首的条件无法核实。')
    if len(usable) < len(rows):
        field = '全连估值' if goal_fc else '实装时间'
        notices.append(f'{len(rows) - len(usable)} {unit}缺少可用的{field}。')
    if goal_fc and usable:
        low_count = sum(r.fc[1] == '低' for r in usable)
        quality = '本次估值均为低可信。' if low_count == len(usable) else ''
        notices.append(f'{quality}实验 FC 估值仅供选曲，不代表官方等级、全连概率或玩家共识。')
        if comparable:
            notices.append('按估值偏离同级中位数的幅度筛选，括号内正负值为与标级的差。')
            small = sorted({r.level for r in usable if peers[r.level][1] < _MIN_PEERS})
            if small:
                sizes = '、'.join(f'{lv}级仅{peers[lv][1]}张' for lv in small)
                notices.append(f'同级样本太少（{sizes}），不判断偏难或偏易。')
    sections, shown = [], set()
    duplicate = Counter(r.song.title for r in rows)
    for band in band_ids or (None,):
        group = [r for r in usable if band is None or band in r.song.band_ids]
        sections.append(_group(group, goal, peers, band, duplicate, limit))
    # Keep whole evidence lines and share space fairly across requested bands.
    display = [[label] for label, _ in sections]
    budget = 1350 - sum(len(line) + 1 for line in notices) - sum(len(label) + 1 for label, _ in sections)
    for items in zip_longest(*(group for _, group in sections)):
        if sum(len(item[1]) + 1 for item in items if item) > budget:
            notices.append('篇幅有限，可缩小等级范围或指定乐队查看。')
            break
        for lines, item in zip(display, items):
            if item:
                shown.add(item[0])
                lines.append(item[1])
                budget -= len(item[1]) + 1
    status = 'partial' if unknown or len(usable) < len(rows) else 'ok' if shown else 'empty'
    stats.update(status=status, matched_count=len(rows), analyzed_count=len(usable), displayed_count=len(shown))
    heading = ' · '.join(scope) + f'，符合 {len(rows)} {unit}，列出 {len(shown)} {unit}。'
    return '\n'.join([heading, *notices, *('\n'.join(lines) for lines in display),
                      f'Haneoka · {snapshot.source.release_id}'])


def recommend_songs(repository, *, server: str, difficulty: str, low: int, high: int,
                    band_ids: tuple[int, ...], goal: str, limit: int = 2, stats=None) -> str:
    """Return a bounded recommendation from a public snapshot, never search pages."""
    if stats is None:
        stats = {}
    stats.pop('release', None)
    stats.update(visible_count=0, matched_count=0, analyzed_count=0, displayed_count=0)
    fc = goal not in ('list', 'latest')
    if (server not in ('jp', 'intl') or goal not in _GOALS or any(b not in BANDS for b in band_ids)
            or not 1 <= low <= high <= 40 or not 1 <= limit <= 50
            or (difficulty and difficulty.lower() not in DIFFICULTIES)
            or (not difficulty and (fc or (low, high) != (1, 40)))):
        stats['status'] = 'invalid_argument'
        return '请确认区服、谱面难度、等级范围和数量。'
    try:
        metrics = repository.song_metrics
        snapshot = metrics.current(server)
        source = snapshot.source
        if source.server != server:
            raise MetaError('source_incomplete', _BAD_VERSION)
        stats.update(visible_count=len(snapshot.songs), release=source.release_id)
        rates = {}
        if fc:
            snapshot, rates = metrics.analysis(snapshot, references=True, rates=True)
            if snapshot.source != source:
                raise MetaError('source_incomplete', _BAD_VERSION)
        dates = _debut_dates(repository, source) if goal == 'latest' else {}
        rows, unknown, peers = _select(snapshot, difficulty, low, high, set(band_ids), dates, rates)
        return _report(snapshot, rows, unknown, peers, difficulty, low, high,
                       tuple(dict.fromkeys(band_ids)), goal, limit, stats)
    except MetaError as exc:
        stats['status'] = exc.status
        return str(exc)
    except (DataError, OSError):
        stats['status'] = 'source_unavailable'
        return '暂时无法核实当前区服的歌曲数据。'
