# L3
# Input: One selected ranking period and local calendar / duration options.
# Output: An inclusive observation window in milliseconds, never extrapolated.
# Pos: Domain / Shared ranking time selection.
# Effects: None.
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import re

from .regions import REGIONS

MINUTE = 60_000
DAY = 1440 * MINUTE
_DATE = (r'(?:(\d{4})[年./-])?(\d{1,2})(?:月(\d{1,2})[日号]?|[./](\d{1,2}))'
         r'|(\d{4})-(\d{1,2})-(\d{1,2})')
_CLOCK = r'([0-9]{1,2}):([0-9]{2})'
_SPAN = r'(?:近|最近)?(\d{1,6})\s*(分钟|分鐘|分|min|m|小时|小時|h|天|d)'


def _extract(text, pattern, label):
    pattern = re.compile(r'(?<!\S)(?:' + pattern + r')(?!\S)', re.I)
    matches = list(pattern.finditer(text))
    if len(matches) > 1:
        raise ValueError(f'请只指定一个{label}。')
    return pattern.sub(' ', text), matches[0] if matches else None


def _minute(hour, minute, *, end=False):
    h, m = int(hour), int(minute)
    if m > 59 or h > 23 and not (end and h == 24 and m == 0):
        raise ValueError('请使用有效的当地时间，例如 20:00。')
    return h * 60 + m


@dataclass(frozen=True)
class RankingWindow:
    minutes: int | None = None
    whole: bool = False
    day: int | None = None
    calendar: tuple[int, int, int] | None = None
    start: int | None = None
    stop: int | None = None

    @property
    def dated(self):
        return bool(self.day or self.calendar or self.stop is not None)

    def label(self, default=None):
        parts = []
        if self.day:
            parts.append(f'第{self.day}天')
        if self.calendar:
            y, m, d = self.calendar
            parts.append((f'{y}/' if y else '') + f'{m:02}/{d:02}')
        if self.stop is not None:
            end = f'{self.stop//60:02}:{self.stop%60:02}'
            parts.append(f'{self.start//60:02}:{self.start%60:02}–{end}' if self.start is not None else '截至 ' + end)
        minutes = self.minutes or (default if self.start is None and (not parts or self.stop is not None) else None)
        if self.whole or (not parts and not minutes):
            return '整季'
        if minutes:
            parts.append(f'近 {minutes//60} 小时' if not minutes % 60 else f'近 {minutes} 分钟')
        return '　'.join(parts)

    def bounds(self, opening, closing, last, region, *, default=None):
        """Anchor incomplete or past periods to a real observation, in the game's time zone."""
        zone = REGIONS[region].tz
        last = min(closing, last)
        first, end = (datetime.fromtimestamp(t / 1000, zone).date() for t in (opening, last))
        day = end
        if self.day:
            day = first + timedelta(days=self.day-1)
        elif self.calendar:
            year, month, d = self.calendar
            days = []
            for y in range(first.year, end.year+1):
                if year and year != y:
                    continue
                try:
                    candidate = date(y, month, d)
                except ValueError:
                    continue
                if first <= candidate <= end:
                    days.append(candidate)
            if len(days) != 1:
                raise ValueError('请在所选期内指定日期，必要时写明年份。')
            day = days[0]
        midnight = int(datetime.combine(day, time(), zone).timestamp()) * 1000
        stop = last
        if self.stop is not None:
            stop = midnight + self.stop * MINUTE
            if self.start is not None and self.stop < self.start:
                stop += DAY
            if not (self.day or self.calendar) and stop > last:
                stop -= DAY
                midnight -= DAY
        elif self.dated:
            stop = min(stop, midnight + DAY - 1)
        if self.whole:
            start = opening
        elif self.start is not None:
            start = midnight + self.start * MINUTE
        elif self.minutes is not None:
            start = stop - self.minutes * MINUTE
        elif self.dated and self.stop is None:
            start = midnight
        else:
            start = stop - default * MINUTE if default else opening
        start, stop = max(opening, start), min(last, stop)
        if start > stop or day < first or day > end:
            raise ValueError('所选时段不在这期已有的观测范围内。')
        return start, stop


def extract_window(text, today, *, sleep=False, calendar=True):
    """Extract observation time before interpreting opening dates or bare ranks."""
    text, day = _extract(text, r'第\s*(\d{1,5})\s*天|-d\s*(\d{1,5})', '天数')
    day = int(day[1] or day[2]) if day else None
    if day is not None and not 1 <= day <= 9999:
        raise ValueError('天数从第 1 天开始。')
    when = None
    if calendar:
        text, matched = _extract(text, r'(?:-d\s*)?(?:' + _DATE + r'|今天|昨天|前天)', '日期')
        if matched:
            if matched[1] or matched[2] or matched[5]:
                when = (int(matched[1] or matched[5] or 0), int(matched[2] or matched[6]),
                        int(matched[3] or matched[4] or matched[7]))
                try:
                    date(when[0] or 2000, *when[1:])
                except ValueError as exc:
                    raise ValueError('日期无效，请检查年月日。') from exc
            else:
                d = today - timedelta(days=('今天', '昨天', '前天').index(matched[0][-2:]))
                when = d.year, d.month, d.day
    text, clocks = _extract(text, r'(?:-t\s*|截至\s*)?' + _CLOCK + r'(?:\s*[-~–—至到]\s*' + _CLOCK + r')?', '时间')
    start = stop = None
    if clocks:
        if clocks[3]:
            start = _minute(clocks[1], clocks[2])
            stop = _minute(clocks[3], clocks[4], end=True)
            if start == stop:
                raise ValueError('起止时间不能相同。')
        else:
            stop = _minute(clocks[1], clocks[2], end=True)
    if sleep:
        text, length = _extract(text, r'-l\s*(\d{1,6})', '时长')
        text, span = _extract(text, _SPAN, '未变分阈值')
    else:
        text, span = _extract(text, _SPAN + r'|-l\s*(\d{1,6})', '时长')
    minutes = threshold = None
    if span:
        unit = (span[2] or '分').lower()
        minutes = int(span[1] or span[3]) * (60 if unit in ('小时', '小時', 'h') else
                                              1440 if unit in ('天', 'd') else 1)
        if sleep and span[1]:
            if not 1 <= minutes <= 1440 or '近' in span[0]:
                raise ValueError('请指定一个 1 至 1440 分钟的未变分阈值，例如 25分。')
            threshold, minutes = minutes, None
        elif not 1 <= minutes <= 366 * 1440:
            raise ValueError('时长请指定 1 分钟到 366 天。')
    if sleep and length:
        minutes = int(length[1])
        if not 1 <= minutes <= 366 * 1440:
            raise ValueError('时长请指定 1 分钟到 366 天。')
    text, whole = _extract(text, '整季|全程|整期', '完整时段')
    if (day and when or whole and (minutes or day or when or clocks)
            or minutes and start is not None):
        raise ValueError('时间范围冲突，请保留一个日期和一种时段。')
    return ' '.join(text.split()), RankingWindow(minutes, bool(whole), day, when, start, stop), threshold
