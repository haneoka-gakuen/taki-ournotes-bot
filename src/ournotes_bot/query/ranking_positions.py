# L3: Position syntax and score differences shared by both ranking queries.
from dataclasses import dataclass
import re

KEY_POSITIONS = (1, 2, 3, 10, 50, 100)
PT_POSITIONS = (1, 2, 3, 10, 100, 1000, 5000, 10000)
ARENA_POSITIONS = (*KEY_POSITIONS, 200, 500, 1000)
_NUMBER = r'[tT]?[+-]?\d+(?:\.\d+)?'
RANK_PART = re.compile(rf'(?<!\S)({_NUMBER})(?:\s*[-—–~～至到]\s*({_NUMBER}))?(?!\S)')


def nearby_window(position: int, limit: int, radius: int = 10) -> tuple[int, int]:
    return max(1, position - radius), min(limit, position + radius)


@dataclass(frozen=True)
class PositionSelection:
    mode: str = 'trend'
    positions: tuple[int, ...] = ()
    target: int | None = None
    radius: int = 10


def select_positions(text: str, limit: int) -> tuple[PositionSelection, str]:
    from .ranking_options import normalize_targets

    text = normalize_targets(text)
    text = re.sub(r'档线走势|档线趨勢|走势|單檔', ' 单档 ', text)
    text = re.sub(r'(?<=\d)(?=[tT]\d)|(?<=单档)(?=[tT]?\d)|(?<=多档)(?=[tT]?\d)', ' ', text)
    text = re.sub(r'(?<!\S)(?:前|top)\s*(\d+)(?!\S)', r'1-\1', text, flags=re.I)
    near = list(re.finditer(r'(?<!\S)(?:附近\s*([0-9]{0,3})|±\s*([0-9]{1,3}))(?!\S)', text))
    radius = int(near[0][1] or near[0][2] or '10') if near else 10
    if len(near) > 1 or not 1 <= radius <= 50:
        raise ValueError('附近名次数量请填写 1 至 50，例如 T100 附近5。')
    if near:
        text = text[:near[0].start()] + ' ' + text[near[0].end():]
    words = text.split()
    multi = '多档' in words
    single = '单档' in words
    listing = '榜单' in words
    if words.count('单档') + words.count('榜单') + words.count('多档') + bool(near) > 1:
        raise ValueError('排名条件冲突，请保留一种查询方式。')
    remaining = ' '.join(word for word in words if word not in {'单档', '榜单', '多档'})
    normalized = re.sub(r'(?<=\d)[,，、](?=\s*[tT]?\d)', ' ', remaining)
    matches = tuple(RANK_PART.finditer(normalized))
    if not matches:
        if near:
            raise ValueError('附近排名请指定一个名次，例如 T100 附近5。')
        if multi:
            return PositionSelection('discrete', KEY_POSITIONS), remaining
        if single:
            raise ValueError('请指定一个档位，例如 单档 50。')
        if listing:
            return PositionSelection('range', tuple(range(1, 21))), remaining
        return PositionSelection(), remaining
    rest = ' '.join(RANK_PART.sub(' ', normalized).split())
    points, ranges = [], []
    for match in matches:
        first, last = match.groups()
        bounds = [v.lstrip('tT') for v in (first, last) if v is not None]
        if any(not re.fullmatch(r'[1-9][0-9]{0,8}', v) or int(v) > limit for v in bounds):
            raise ValueError(f'名次必须为 1～{limit} 的整数，区间不能越界。')
        if last is not None:
            ranges.append(tuple(map(int, bounds)))
        else:
            points.append(int(bounds[0]))
    if ranges:
        if points or single or multi or near or len(set(ranges)) != 1:
            raise ValueError('排名条件冲突，请只保留一个附近排名或一个区间。')
        first, last = ranges[0]
        if last < first:
            raise ValueError('排名区间不能倒序，请将较小排名写在前面。')
        if last - first >= 100:
            raise ValueError('连续区间一次最多查 100 个位置。')
        return PositionSelection('range', tuple(range(first, last + 1))), rest
    values = tuple(sorted(set(points)))
    if single:
        if len(points) != 1:
            raise ValueError('单档只能指定一个位置。')
        return PositionSelection('discrete', values), rest
    if near and len(values) != 1:
        raise ValueError('附近排名只能指定一个名次。')
    if len(values) == 1 and not multi:
        first, last = nearby_window(values[0], limit, radius)
        return PositionSelection('near', tuple(range(first, last + 1)), values[0], radius), rest
    if len(values) > 6:
        raise ValueError('一次最多指定六个不同排名。')
    return PositionSelection('discrete', values), rest


def difference(score, reference):
    return score - reference if score is not None and reference is not None else None


def signed(value):
    if value is None:
        return ''
    return f'+{value}' if value > 0 else str(value).replace('-', '−')
