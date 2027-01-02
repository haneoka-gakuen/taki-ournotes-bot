# L3
# Input: Explicit activity arguments, confirmed regional end and query time.
# Output: Remaining event selectors and one text-only PT estimate.
# Pos: Query / Activity information, see L2-2.md.
# Effects: None.
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from .contracts.info import InfoAnswer
from .info_filters import QUOTED

_USAGE = '例如 /查活动 现有35万 目标50万 每局15000 可玩2小时'
_FIELD = re.compile(r'(?<!\S)(现有|目标|每局|可玩)')
_VALUE = re.compile(r'\s*(?:[:=]|[+\-−.]?[0-9]|(?:top|t|前|第)[0-9])', re.I)
_PT = re.compile(r'([0-9]{1,16}(?:\.[0-9]{1,4})?)(万)?(?:pt)?', re.I)
_TIME = re.compile(r'([0-9]{1,8}(?:\.[0-9]{1,4})?)(小时|分钟)')
_RANK = re.compile(r'(?:(?:top|t|前|第)([0-9]+)名?|([0-9]+)名)', re.I)


@dataclass(frozen=True)
class Pace:
    current: int
    target: int
    per_play: int | None
    seconds: Fraction | None
    duration: str


def parse_pace(query: str, server: str, *, is_title) -> tuple[str, Pace | None]:
    """Bare keywords are searchable. One explicit value activates validation of all fields."""
    if not _FIELD.search(query):
        return query, None
    normalized = unicodedata.normalize('NFKC', query)
    # A quoted activity title is literal, including any numbers or field names.
    masked = QUOTED.sub(lambda m: '_' * len(m[0]), normalized)
    fields = list(_FIELD.finditer(masked))
    explicit = next((field for field in fields if _VALUE.match(masked, field.end())), None)
    if explicit is None or is_title(explicit[0]):
        return query, None
    selectors = [normalized[:fields[0].start()]]
    values = {}
    for index, match in enumerate(fields):
        key = match[0]
        if key in values:
            raise ValueError(f'「{key}」只填一次。')
        end = fields[index + 1].start() if index + 1 < len(fields) else len(normalized)
        chunk = normalized[match.end():end].strip()
        parts = re.sub(r'^[:=]', '', chunk).split(None, 1)
        values[key] = parts[0] if parts else ''
        selectors.extend(parts[1:])
    rank = _RANK.fullmatch(values.get('目标', ''))
    if rank:
        position = rank[1] or rank[2]
        board = 'hk' if server == 'tw' else server
        raise ValueError(f'目标请填 PT。查看名次对应的分数，请用 /查榜线 {board} PT T{position}。')
    for key in ('现有', '目标'):
        if not values.get(key):
            raise ValueError(f'请补充{key} PT。' + _USAGE)

    def points(key):
        match = _PT.fullmatch(values[key])
        if match:
            amount = Fraction(match[1]) * (10000 if match[2] else 1)
            if amount.denominator == 1 and (amount > 0 or key == '现有'):
                return int(amount)
        rule = '非负整数' if key == '现有' else '正整数'
        raise ValueError(f'{key} PT 请填{rule}，可用“万”。')

    seconds = None
    duration = values.get('可玩', '')
    if '可玩' in values:
        match = _TIME.fullmatch(duration)
        if not match or not Fraction(match[1]):
            raise ValueError('可玩时长要大于 0，例如 可玩2小时 或 可玩90分钟。')
        seconds = Fraction(match[1]) * (3600 if match[2] == '小时' else 60)
    pace = Pace(points('现有'), points('目标'), points('每局') if '每局' in values else None, seconds, duration)
    return ' '.join(selectors).strip(), pace


def estimate(pace, region, title, end, now):
    # Keep partial seconds and partial plays until the final ceiling.
    remaining = Fraction(str(end)) - Fraction(str(now))
    if remaining <= 0:
        return InfoAnswer(f'{region.label}《{title}》已结束。', 'no_results')
    stamp = datetime.fromtimestamp(end, region.tz).strftime('%m-%d %H:%M:%S')
    deadline = f'{stamp}（{region.zone_label}）结束'
    if pace.seconds is not None and pace.seconds > remaining:
        return InfoAnswer(f'{region.label}《{title}》于 {deadline}，可玩时长超过活动剩余时间。', 'invalid_arguments')
    gap = max(pace.target - pace.current, 0)
    hourly = math.ceil(gap * 3600 / (pace.seconds or remaining))
    lines = [f'{region.label}《{title}》· {deadline}', f'还差 {gap} PT']
    if pace.per_play is not None:
        lines.append(f'至少打 {math.ceil(Fraction(gap, pace.per_play))} 局')
    period = f'可玩{pace.duration}' if pace.duration else '活动剩余时间'
    lines.append(f'按{period}算，每小时至少 {hourly} PT')
    return InfoAnswer('\n'.join(lines))
