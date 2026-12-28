# L3
# Input: Arguments following the 查岗, 稼动, 查睡觉 or 分速表 subcommand.
# Output: One region, target, anchor period, scope and optional history filters.
# Pos: Query / Personal ranking requests.
# Effects: None.
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re

from ..domain.query_dates import DateFilter, extract_dates
from ..domain.regions import REGION_ALIASES, REGIONS, ranking_tokens
from ..domain.ranking_window import RankingWindow, extract_window
from ..domain.watch_activity import REST_MINUTES
from .ranking_options import PeriodScope, band_selection, extract_count, normalize_targets, period_scope
from .ranking_positions import KEY_POSITIONS, PT_POSITIONS, select_positions
from .ranking_periods import SONG_SCOPES, extract_period_ids


@dataclass(frozen=True)
class RecordFilter:
    count: int | None = None
    day: int | None = None
    low: int | None = None
    high: int | None = None
    dates: DateFilter | None = None

    def apply(self, records, start, region):
        def date(t):
            return datetime.fromtimestamp(t / 1000, REGIONS[region].tz).date()

        def matches(row):
            if self.day and (start is None or (date(row.stamp) - date(start)).days + 1 != self.day):
                return False
            if self.dates and not self.dates.contains(date(row.stamp)):
                return False
            if self.low is not None and (row.delta is None or row.delta < self.low):
                return False
            if self.high is not None and (row.delta is None or row.delta > self.high):
                return False
            return True
        return tuple(row for row in records if matches(row))[:self.count]

    @property
    def label(self):
        parts = [self.dates.label] if self.dates else []
        if self.day:
            parts.append(f'第{self.day}天')
        if self.low is not None:
            parts.append('涨分' if self.low == 1 and self.high is None else f'变化≥{self.low}')
        if self.high is not None:
            parts.append('掉分' if self.high == -1 and self.low is None else f'变化≤{self.high}')
        if self.count:
            parts.append(f'最近{self.count}次')
        return '  '.join(parts)


def _records(text):
    def field(pattern, text, name):
        values = re.findall(pattern, text)
        if len(values) > 1 or values and not 1 <= int(values[0]) <= 9999:
            raise ValueError(f'请指定一个有效的{name}。')
        return re.sub(pattern, ' ', text), int(values[0]) if values else None

    text = re.sub(r'最近\s*([0-9]+)\s*次', r'-c\1', text)
    text = re.sub(r'第\s*([0-9]+)\s*天', r'-d\1', text)
    text, count = field(r'(?<!\S)-c\s*(\d{1,5})(?!\S)', text, '记录条数')
    text, day = field(r'(?<!\S)-d\s*(\d{1,5})(?!\S)', text, '天数')
    lower, upper, rest = [], [], []
    text = re.sub(r'(涨幅|变化|增量)?\s*([<>]=?|[≥≤])\s*(?=-?\d)', r' \2', text)
    for token in text.split():
        if re.fullmatch(r'(?:19|20|21)\d{2}-\d{1,2}', token):
            rest.append(token)
        elif token in ('掉分', '降分'):
            upper.append(-1)
        elif token in ('涨分', '加分'):
            lower.append(1)
        elif m := re.fullmatch(r'(>=?|<=?|≥|≤|=)(-?\d{1,19})', token):
            if m[1] in ('>', '>=', '≥', '='):
                lower.append(int(m[2]) + (m[1] == '>'))
            if m[1] in ('<', '<=', '≤', '='):
                upper.append(int(m[2]) - (m[1] == '<'))
        elif m := re.fullmatch(r'(?:涨幅|变化|增量)?(-?\d{1,19})[-~至](-?\d{1,19})', token):
            lower.append(int(m[1]))
            upper.append(int(m[2]))
        else:
            rest.append(token)
    if lower and upper and max(lower) > min(upper):
        raise ValueError('变化范围没有交集，请检查上下限。')
    return ' '.join(rest), RecordFilter(count, day, max(lower, default=None), min(upper, default=None))


@dataclass(frozen=True, repr=False)
class WatchRequest:
    arena: bool
    region: str
    mode: str
    position: int | None
    profile: str | None
    anchor: int | None
    ranges: tuple[tuple[int, int], ...]
    dates: DateFilter | None
    anchor_dates: DateFilter | None
    scope: str = 'all'
    band: int | None = None
    hours: float | None = 24
    rest_minutes: int = REST_MINUTES
    filters: RecordFilter = RecordFilter()
    opponent: tuple[int | None, str | None] | None = None
    duration: int = 60
    window: RankingWindow = RankingWindow()
    bands: tuple[int, ...] = ()
    include_all: bool = False
    recent: int | None = None
    selection: PeriodScope = PeriodScope()
    anchor_selection: PeriodScope = PeriodScope()
    positions: tuple[int, ...] = ()
    final: bool = False

    @property
    def command(self):
        return '/查激奏榜线 查岗' if self.arena else '/查榜线 查岗'


def usage(arena=False, action='查岗'):
    command = '/查激奏榜线' if arena else '/查榜线'
    if action == '稼动':
        options = '时长、日期、最近条数\n时长　默认 24 小时，可写 30分、3小时、整季'
        example = '稼动 MyGO T10 3小时'
    elif action in ('查睡眠', '查睡觉', '查睡覺'):
        options = '未变分阈值、日期、最近条数\n阈值　默认 25 分钟，按整季统计'
        example = '查睡眠 MyGO T10 25分'
    else:
        options = '记录、历史、日期、增减范围、最近条数'
        example = '查岗 MyGO T10' if arena else '查岗 总榜 T10'
    selectors = '乐队、区服、赛季' if arena else '总榜或单曲、区服、活动'
    return f'必填　名次或玩家 ID\n可选　{selectors}、{options}\n示例　{command} {example}'


def _one(values, message):
    if len(set(values)) > 1:
        raise ValueError(message)
    return next(iter(values), None)


def parse_watch(arguments, *, points=False, arena=False, default='jp', now=None, action='查岗'):
    text = normalize_targets(ranking_tokens(arguments)).replace('歷史', '历史').replace('記錄', '记录')
    if len(text) > 1024:
        raise ValueError('筛选条件过长，请精简后再查询。')
    if not (arena or points) and action not in ('查岗', '查崗', '历届对比', '档线走势'):
        raise ValueError(usage())
    if {'稼动', '稼動', '查岗', '查崗', '分速表', '时速表', '查睡觉', '查睡覺', '查睡眠', '前十竞速',
            '前十競速', '竞速', '双人竞速', '人数', '段位分布'}.intersection(text.split()):
        raise ValueError('请只写一个二级指令。')
    regions, parts = [], []
    for token in text.split():
        alias = re.sub(r'^(?:server|服务器|伺服器)[=:]', '', token.casefold())
        if alias in REGION_ALIASES:
            regions.append(REGION_ALIASES[alias])
        else:
            parts.append(token)
    region = _one(regions, '请一次指定一个区服。') or default
    today = (datetime.now(REGIONS[region].tz) if now is None else
             datetime.fromtimestamp(now, REGIONS[region].tz)).date()
    text = ' '.join(parts)
    action = action.replace('稼動', '稼动')
    sleep = action in ('查睡觉', '查睡覺', '查睡眠')
    speed = action in ('分速表', '时速表')
    duel = action == '双人竞速'
    race = action == '前十竞速'
    population = action == '人数'
    trend = action == '档线走势'
    periods = action == '历届对比'
    history = '历史' in text.split()
    if text.count('历史') + text.count('记录') > 1:
        raise ValueError('请保留一种查询方式，记录或历史。')
    mode = 'history' if history else 'records' if '记录' in text else 'main'
    if sleep or duel or speed or race or action == '稼动':
        if history or '记录' in text:
            raise ValueError('记录和历史请用查岗。')
        mode = 'rest' if sleep else {'分速表': 'speed', '时速表': 'hourly', '前十竞速': 'race',
                                      '双人竞速': 'duel', '稼动': 'activity'}[action]
    elif trend:
        mode = 'trend'
    elif periods:
        mode = 'periods'
    elif population:
        mode = 'population'
    include_all = final = False
    recent = None
    window, threshold = RankingWindow(), None
    filters = RecordFilter()
    if speed or race:
        include_all = any(w in ('全部', '-a') for w in text.split())
        text = ' '.join(w for w in text.split() if w not in ('全部', '-a'))
    if sleep or action == '稼动':
        text, recent = extract_count(text)
    if periods:
        final = '最终' in text.split()
        text = text.replace('最终', ' ')
    if speed or race or sleep or duel or periods or trend or mode == 'activity':
        text, window, threshold = extract_window(text, today, sleep=sleep, calendar=not periods)
        if periods and (window.minutes or window.whole or window.stop is not None or final and window.day):
            raise ValueError('历届对比可选第几天或最终成绩。')
    elif mode in ('main', 'records'):
        text = re.sub(r'(?<!\S)-d\s*(\d{1,2})-(\d{1,2})(?!\S)', r'\1/\2', text)
        text = re.sub(r'(?<!\S)-d\s*(?=\d{1,4}[./月年-]|今天|昨天|前天)', '', text)
        text, filters = _records(text)
        if filters != RecordFilter():
            mode = 'records'
    if race and '对比' in text.split():
        text = text.replace('对比', ' ', 1)
    elif duel:
        text = re.sub(r'(?<=\d)\s*vs\s*(?=[tT]?\d)', ' ', text, flags=re.I)
    if periods or population:
        text = text.replace('历史', ' ')
    duration = window.minutes or 60
    hours = None if window.whole else (window.minutes or (60 if speed or race else 1440)) / 60
    if hours is not None and hours.is_integer():
        hours = int(hours)
    before, _, after = text.replace('记录', ' ').partition('历史')
    before, anchor_selection = period_scope(before, arena, history=periods or population)
    after, selection = period_scope(after, arena, history=history)
    if periods or population or mode == 'history' and not anchor_selection.offset:
        if selection != PeriodScope() and anchor_selection != PeriodScope():
            raise ValueError('请保留一种期数范围。')
        if anchor_selection != PeriodScope():
            selection, anchor_selection = anchor_selection, PeriodScope()
    before, anchors = extract_period_ids(before, arena=arena)
    if not (periods or population) and (len(anchors) > 1 or anchors and anchors[0][0] != anchors[0][1]):
        raise ValueError('锁定玩家只需一个 ID。多期筛选请写在「历史」后面。')
    anchor = anchors[0][0] if anchors else None
    has_target = any(not re.fullmatch(r'\d{6}(?:\d{2})?', token)
                     for token in re.findall(r'(?<!\S)[tT]?\d+(?!\S)', before))
    after, ranges = extract_period_ids(after, arena=arena, adjacent=has_target)
    rest = ' '.join((before, after))
    reserved = ()
    if arena:
        # A bare target remains a rank even beside a band. Once another
        # target is explicit, abbreviated dates can still filter its history.
        values = re.findall(r'(?<!\S)[tT]?\d+(?!\S)', rest)
        if len(values) == 1 and re.fullmatch(r'\d{6}(?:\d{2})?', values[0]):
            reserved = (int(values[0]),)
    anchor_dates = None
    if mode == 'history' and re.search(r'(?<![0-9])[1-9][0-9]{9,19}(?![0-9])', rest):
        # A public ID already identifies the player. All periods filter the history.
        ranges = tuple(sorted(set(anchors + ranges)))
        anchor = None
        rest, dates = extract_dates(rest, today, reserved_ids=reserved)
    else:
        before, anchor_dates = extract_dates(before, today, reserved_ids=reserved)
        after, dates = extract_dates(after, today, reserved_ids=reserved)
        rest = ' '.join((before, after))
    if periods or population:
        ranges, anchor = anchors, None
        if population and not history and not ranges and selection == PeriodScope() and not anchor_dates:
            selection = PeriodScope(recent=1)
        if selection.offset and ranges:
            raise ValueError('请保留一种期数范围。')
    elif anchor and anchor_selection.offset or anchor_selection.every or anchor_selection.recent:
        raise ValueError('请指定一期，或用历史筛选多期。')
    positions = ()
    if periods or trend:
        choice, rest = select_positions(rest, 999_999_999 if arena or points else 100)
        if choice.mode == 'range':
            raise ValueError('历届对比请指定档位，例如 单档 T10 历史。')
        positions = (choice.target,) if choice.target else (choice.positions or (PT_POSITIONS if points else KEY_POSITIONS))
    # Exact days filter observations. A month still selects periods by their opening date.
    if anchor_dates and mode in ('main', 'records') and all(lo == hi for lo, hi in anchor_dates.ranges):
        mode = 'records'
        filters = RecordFilter(filters.count, filters.day, filters.low, filters.high, anchor_dates)
        anchor_dates = None
    targets, scopes, terms = [], [], []
    for token in rest.split():
        if not arena and token in SONG_SCOPES:
            scopes.append(SONG_SCOPES[token])
        elif match := re.fullmatch(r'([tT]?)([1-9][0-9]{0,19})', token):
            number = match[2]
            if not match[1] and 10 <= len(number) <= (19 if arena or points else 20):
                targets.append((None, number))
            elif int(number) <= (999_999_999 if arena or points else 100):
                targets.append((int(number), None))
            else:
                raise ValueError('请使用有效名次或纯数字玩家 ID。' + usage(arena))
        else:
            terms.append(token)
    if speed or population or periods or trend:
        if targets:
            raise ValueError(f'{action}请去掉名次或玩家 ID。')
        targets.append((positions[0] if positions else None, None))
    if race and not targets:
        targets.append((None, None))
    opponent = None
    if duel:
        if len(targets) != 2 or targets[0] == targets[1]:
            raise ValueError('请指定两位不同的玩家，例如 MyGO 对比 T1 T2 60分。')
        opponent = targets.pop()
    if len(targets) != 1:
        raise ValueError(usage(arena, action))
    scope = _one(scopes, '请保留一种榜单选择。') or 'all'
    if points and scopes:
        raise ValueError('请保留一种榜单选择。')
    if periods or trend:
        if scope == 'song':
            raise ValueError('历届对比请指定总榜档位，例如 /查榜线 总榜 单档 T10 历史 id3-7。')
        scope = 'total'
    bands = band_selection(' '.join(terms)) if arena else ()
    if terms and not arena:
        if scope == 'song' or any(t.startswith('歌名') for t in terms):
            raise ValueError('单曲榜会一起展示本期全部课题曲，请去掉歌名等多余条件。')
        raise ValueError(usage())
    band = bands[0] if len(bands) == 1 else None
    return WatchRequest(arena, region, mode, *targets[0], anchor, ranges, dates, anchor_dates, scope, band, hours,
                        threshold or REST_MINUTES, filters, opponent, duration, window, bands, include_all, recent,
                        selection, anchor_selection, positions, final)
