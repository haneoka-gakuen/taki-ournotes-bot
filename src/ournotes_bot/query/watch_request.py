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
from ..domain.watch_activity import REST_MINUTES, WINDOWS
from .entity_lexicon import band_id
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


def comparison_request(arguments, arena):
    """Recognize comparisons without intercepting the top ten race's reference position."""
    if arena:
        text, count = re.subn(r'(?<!\S)([tT]?\d+)\s*[vV][sS]\s*([tT]?\d+)(?!\S)', r'\1 \2', arguments)
        words = ranking_tokens(text).split()
        if '前十竞速' not in words and '前十競速' not in words:
            if count or '双人竞速' in words or '对比' in words:
                return '双人竞速', ' '.join(w for w in words if w not in ('对比', '双人竞速'))
    else:
        words = ranking_tokens(arguments).split()
        if '历史' in words and '单档' in words and '查岗' not in words and '查崗' not in words:
            return '历届对比', ' '.join(w for w in words if w not in ('单档', '历史'))
    return None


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
    hours: int | None = 24
    rest_minutes: int = REST_MINUTES
    filters: RecordFilter = RecordFilter()
    opponent: tuple[int | None, str | None] | None = None
    duration: int = 60

    @property
    def command(self):
        return '/查激奏榜线 查岗' if self.arena else '/查榜线 查岗'


def usage(arena=False):
    cmd = '/查激奏榜线 查岗' if arena else '/查榜线 查岗'
    return f'请指定名次或玩家 ID，例如 {cmd} T10 或 {cmd} 55094686404 历史。'


def _one(values, message):
    if len(set(values)) > 1:
        raise ValueError(message)
    return next(iter(values), None)


_WINDOW = re.compile(r'(?<!\S)(?:近)?([0-9]{1,4})(小时|小時|[hH]|分[钟鐘]?)(?!\S)')


def parse_watch(arguments, *, arena=False, default='jp', now=None, action='查岗'):
    text = ranking_tokens(arguments)
    if not arena and action not in ('查岗', '查崗', '历届对比'):
        raise ValueError(usage())
    if arena and {'稼动', '稼動', '查岗', '查崗', '分速表', '查睡觉', '查睡覺', '查睡眠', '前十竞速', '前十競速'}.intersection(text.split()):
        raise ValueError('请只写一个二级指令，并紧跟主命令。')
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
    text = ' '.join(parts).replace('歷史', '历史').replace('記錄', '记录')
    action = action.replace('稼動', '稼动')
    sleep = action in ('查睡觉', '查睡覺', '查睡眠')
    rest_minutes = REST_MINUTES
    speed = action == '分速表'
    duel = action == '双人竞速'
    periods = action == '历届对比'
    duration = 60
    hours = 1 if speed else 24
    filters = RecordFilter()
    if action == '稼动' and '整季' in text.split():
        text = text.replace('整季', '', 1)
        hours = None
    if sleep or duel or action in ('稼动', '分速表'):
        if '历史' in text or '记录' in text:
            raise ValueError('记录和历史请用查岗。')
        windows = _WINDOW.findall(text)
        if windows:
            amount, unit = windows[0]
            minutes = int(amount) * (1 if unit.startswith('分') else 60)
            if hours is None:
                raise ValueError('整季和小时范围请只选一种。')
            if duel:
                if len(windows) != 1 or not 1 <= minutes <= 1440:
                    raise ValueError('双人竞速请选择 1 至 1440 分钟。')
                duration = minutes
            elif sleep:
                if len(windows) != 1 or not 1 <= minutes <= 1440 or '近' in text:
                    raise ValueError('请指定一个 1 至 1440 分钟的未变分阈值，例如 25分。')
                rest_minutes = minutes
            else:
                if len(windows) != 1 or minutes % 60 or minutes // 60 not in WINDOWS:
                    raise ValueError('请选择 1、3、12 或 24 小时。')
                hours = minutes // 60
            text = _WINDOW.sub(' ', text)
    elif action in ('查岗', '查崗') and '历史' not in text:
        text, filters = _records(text)
    if text.count('历史') + text.count('记录') > 1:
        raise ValueError('请保留一种查询方式，记录或历史。')
    mode = 'history' if '历史' in text else 'records' if '记录' in text else 'main'
    if sleep or action in ('稼动', '分速表'):
        mode = 'rest' if sleep else 'speed' if speed else 'activity'
    if filters != RecordFilter():
        mode = 'records'
    if duel:
        mode = 'duel'
    if periods:
        mode = 'periods'
    before, _, after = text.replace('记录', ' ').partition('历史')
    before, anchors = extract_period_ids(before, arena=arena)
    if not periods and (len(anchors) > 1 or anchors and anchors[0][0] != anchors[0][1]):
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
    before_dates = before
    if mode == 'history' and re.search(r'(?<![0-9])[1-9][0-9]{9,19}(?![0-9])', rest):
        # A public ID already identifies the player. All periods filter the history.
        ranges = tuple(sorted(set(anchors + ranges)))
        anchor = None
        rest, dates = extract_dates(rest, today, reserved_ids=reserved)
    else:
        before, anchor_dates = extract_dates(before, today, reserved_ids=reserved)
        after, dates = extract_dates(after, today, reserved_ids=reserved)
        rest = ' '.join((before, after))
    if periods:
        ranges, anchor = anchors, None
    if anchor_dates and (mode == 'records' or mode == 'main' and re.search(r'\d月\d{1,2}日', before_dates)):
        mode = 'records'
        filters = RecordFilter(filters.count, filters.day, filters.low, filters.high, anchor_dates)
        anchor_dates = None
    targets, scopes, terms = [], [], []
    for token in rest.split():
        if not arena and token in SONG_SCOPES:
            scopes.append(SONG_SCOPES[token])
        elif match := re.fullmatch(r'([tT]?)([1-9][0-9]{0,19})', token):
            number = match[2]
            if not match[1] and 10 <= len(number) <= (19 if arena else 20):
                targets.append((None, number))
            elif int(number) <= (999_999_999 if arena else 100):
                targets.append((int(number), None))
            else:
                raise ValueError('请使用有效名次或纯数字玩家 ID。' + usage(arena))
        else:
            terms.append(token)
    if speed:
        if targets:
            raise ValueError('分速表按末次观测的前十位选人，请去掉名次或玩家 ID。')
        targets.append((None, None))
    opponent = None
    if duel:
        if len(targets) != 2 or targets[0] == targets[1]:
            raise ValueError('请指定两位不同的玩家，例如 MyGO 对比 T1 T2 60分。')
        opponent = targets.pop()
    if len(targets) != 1:
        if mode in ('activity', 'rest'):
            example = f'/查激奏榜线 {action} MyGO T10'
            raise ValueError(f'请指定一个名次或玩家 ID，例如 {example}。')
        raise ValueError(usage(arena))
    scope = _one(scopes, '请保留一种榜单选择。') or 'all'
    if periods:
        if targets[0][0] is None or scope == 'song':
            raise ValueError('历届对比请指定总榜档位，例如 /查榜线 总榜 单档 T10 历史 id3-7。')
        scope = 'total'
    if duel and not terms:
        raise ValueError('双人竞速请指定一个乐队，例如 MyGO T1vsT2。')
    if speed and not terms:
        raise ValueError('请指定一个乐队，例如 /查激奏榜线 分速表 MyGO 60分。')
    band = None
    if arena and terms:
        band = band_id(' '.join(terms))
        if band is None:
            if mode in ('speed', 'activity', 'rest'):
                raise ValueError(f'请指定一个乐队，例如 /查激奏榜线 {action} MyGO ' + ('60分。' if speed else 'T10。'))
            raise ValueError('请指定一个乐队。' + usage(True))
    elif terms:
        if scope == 'song' or any(t.startswith(('曲ID', '歌曲ID', '歌名')) for t in terms):
            raise ValueError('单曲榜会一起展示本期全部课题曲，请去掉歌名或曲 ID。')
        raise ValueError(usage())
    return WatchRequest(arena, region, mode, *targets[0], anchor, ranges, dates, anchor_dates, scope, band, hours,
                        rest_minutes, filters, opponent, duration)
