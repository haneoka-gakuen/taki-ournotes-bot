# L3
# Input: Public ranking arguments, outside quoted catalog names.
# Output: Canonical secondary actions and ordered filters used by both ranking families.
# Pos: Query / Ranking syntax.
# Effects: None.
from __future__ import annotations

from dataclasses import dataclass
import re

from ..domain.regions import ranking_tokens
from .entity_lexicon import BANDS, band_id

_WATCH = {'查岗': '查岗', '查崗': '查岗'}
_ARENA = {
    **_WATCH, '稼动': '稼动', '稼動': '稼动', '查睡眠': '查睡眠', '查睡觉': '查睡眠',
    '查睡覺': '查睡眠', '时速表': '时速表', '時速表': '时速表', '分速表': '分速表',
    '人数': '人数', '参赛人数': '人数', '段位分布': '人数', '雙人競速': '双人竞速', '双人竞速': '双人竞速',
}
RACE_NAMES = {'前十竞速', '前十競速', '竞速', '競速', 'top10竞速', '前10竞速'}
_ALL = {'全团', '全團', '五团', '五團', '全部乐队'}
_SHORT = {'狗': 1, '鸡': 2, '梦': 3, '茉': 4, '家': 5}
_ID = r'(?:uid|玩家(?:id)?)\s*[=:]?\s*([1-9][0-9]{9,19})'


def band_selection(words):
    """Consume band names only. A typo must not turn a specific request into a five-band read."""
    words = re.sub(r'[,、+，]', ' ', words).split()
    if not words or set(words) <= _ALL:
        return ()
    selected = []
    while words:
        word = words.pop(0)
        if word in _ALL:
            raise ValueError('全团和指定乐队请只选一种。')
        if all(c in _SHORT for c in word):
            selected.extend(_SHORT[c] for c in word)
            continue
        # Match an official name containing spaces before trying an abbreviation.
        for size in range(min(len(words), 2), -1, -1):
            band = band_id(' '.join((word, *words[:size])))
            if band in BANDS:
                selected.append(band)
                del words[:size]
                break
        else:
            raise ValueError('无法确认乐队或参数。可写 MyGO、Ave Mujica、狗鸡或五团。')
    return tuple(dict.fromkeys(selected))


def normalize_targets(text):
    text = re.sub(r'(?<!\S)' + _ID + r'(?!\S)', r'\1', text, flags=re.I)
    text = re.sub(r'(?<!\S)第\s*([0-9]+)\s*名(?!\S)', r'T\1', text)
    text = re.sub(r'(?<!\S)第([一二三四五六七八九十])名(?!\S)',
                  lambda m: 'T' + str('一二三四五六七八九十'.index(m[1])+1), text)
    return text


def secondary(arguments, arena):
    """Resolve the action before interpreting numbers. Do not consume quoted activity selectors."""
    text = ranking_tokens(arguments)
    if not text:
        return None
    if '"' in text and not arena:
        # Activity titles may contain action names; never treat those as routing words.
        words = re.findall(r'(?:[^\s"]*"(?:\\.|[^"\\])*"|\S+)', text)
    else:
        words = text.split()
    actions = _ARENA if arena else _WATCH
    keys = [(i, actions[word]) for i, word in enumerate(words) if word in actions]
    if keys:
        i, action = keys[0]
        return action, ' '.join(words[:i] + words[i+1:])
    if arena:
        race = next((i for i, w in enumerate(words) if w.lower() in RACE_NAMES), None)
        if race is not None:
            # Leave the existing detailed panel in charge of a single league.
            args = ' '.join(words[:race] + words[race+1:])
            from .public_queries import parse_arena
            from ..domain.public_queries import PublicQueryError
            try:
                detailed = parse_arena(text, command='查激奏榜线')
            except PublicQueryError:
                pass
            else:
                if detailed.band and not detailed.period:
                    return None
            return '前十竞速', args
        text = normalize_targets(text)
        text, count = re.subn(r'(?<!\S)([tT]?\d+)\s*[vV][sS]\s*([tT]?\d+)(?!\S)', r'\1 \2', text)
        if count or '对比' in words:
            return '双人竞速', ' '.join(w for w in text.split() if w != '对比')
    if '历史' in words or '歷史' in words:
        return '历届对比', text
    # Keep the ordinary roster path (cards, thumbnails, highlights) for a single
    # league. Multi-league charts and explicit observation windows share a report.
    if arena or '总榜' in words or '總榜' in words:
        if any(c.isdigit() for c in text) or any(w in words for w in ('单档', '走势', '多档')):
            from .ranking_periods import extract_period_ids
            from .ranking_positions import RANK_PART
            try:
                rest, ids = extract_period_ids(text, arena=arena)
            except ValueError:
                return None
            if len(ids) > 1 or ids and ids[0][0] != ids[0][1] or '"' in rest or '活动=' in rest:
                return None
            # Radius and calendar components are not extra ranking positions.
            if re.search(r'附近|±|榜单', rest):
                return None
            rest = re.sub(r'(?<!\S)(?:19|20|21)\d{2}(?:[-./]\d{1,2}(?:[-./]\d{1,2})?|\d{2}(?:\d{2})?)(?!\S)', ' ', rest)
            rest = re.sub(r'(?<!\S)\d{1,2}\.\d{1,2}(?!\S)', ' ', rest)
            marked = re.search(r'单档|多档|走势', rest)
            ranks = re.sub(r'(?<=\d)(?=[tT]\d)|(?<=\d)[,、](?=[tT]?\d)', ' ', rest)
            multiple = len(tuple(RANK_PART.finditer(ranks))) > 1
            if marked or multiple:
                if arena:
                    from .public_queries import parse_arena
                    from ..domain.public_queries import PublicQueryError
                    try:
                        old = parse_arena(arguments, command='查激奏榜线')
                    except PublicQueryError:
                        pass
                    else:
                        if old.view in ('near', 'board') or old.band and old.view == 'lines' and len(old.positions) == 1:
                            return None
                return '档线走势', text
    return None


@dataclass(frozen=True)
class PeriodScope:
    offset: int = 0
    recent: int | None = None
    every: bool = False

    def select(self, items, default=None):
        if self.offset:
            return items[self.offset:self.offset+1]
        return items if self.every else items[:self.recent or default]


def period_scope(text, arena, *, history=False):
    unit = '季' if arena else '期'
    stem = r'(赛季|賽季|季)' if arena else r'(期活动|次活动|个活动|活动|期)'
    text = re.sub(r'(?<!\S)(?:本|这|当前)' + stem + r'(?!\S)', ' ', text)
    pattern = r'(?<!\S)(?:(上上?)' + stem + r'|最近\s*([0-9]{1,4})\s*' + stem
    pattern += r'|全部(?:' + stem + (r')?' if history else ')') + r')(?!\S)'
    matches = list(re.finditer(pattern, text))
    if not matches:
        return text, PeriodScope()
    if len(matches) != 1:
        raise ValueError('请保留一种期数范围。')
    match = matches[0]
    if match[3] and not int(match[3]):
        raise ValueError(f'请指定有效期数，例如 最近3{unit}。')
    return re.sub(pattern, ' ', text), PeriodScope(len(match[1] or ''), int(match[3]) if match[3] else None,
                                                  match[0].startswith('全部'))


def extract_count(text):
    matches = re.findall(r'(?<!\S)(?:最近\s*(\d{1,5})\s*次|-c\s*(\d{1,5}))(?!\S)', text)
    if not matches:
        return text, None
    n = int(matches[0][0] or matches[0][1])
    if len(matches) != 1 or not 1 <= n <= 9999:
        raise ValueError('请指定有效的记录条数，例如 最近5次。')
    return re.sub(r'(?<!\S)(?:最近\s*\d+\s*次|-c\s*\d+)(?!\S)', ' ', text), n
