"""Shared names for timing drafts and note-specific chat searches."""
import re

_LONG = ('长按', '长条')
_HEAD = ('头', '起点')
_TAIL = ('尾', '终点', '结束')


def _long_aliases(parts):
    return [stem + part for stem in _LONG for part in parts]


NOTES = {
    '1': ('普通单点 Tap', ['普通单点', '普通点击', 'tap', '单点', '蓝键']),
    '2': ('Critical Tap 特殊单点', ['critical tap', 'critical 单点', '特殊单点', '重音', '暴击单点']),
    '5': ('Flick 拨动（含拨动尾）', ['flick', '拨动', '粉键', '划键', '上滑', '甩键', '粉尾', '粉条尾']),
    '10': ('普通长按头', _long_aliases(_HEAD)),
    '11': ('普通长按尾', [*_long_aliases(_TAIL), '松手', '尾判']),
    '12': ('未确认名称的类型 12', ['类型12']),
    '15': ('Critical 长按头', [kind + name for kind in ('critical ', '特殊') for name in _long_aliases(_HEAD)]),
    '21': ('Trace 及部分中间节点', ['trace', '滑条中点', '滑键', '中间点']),
    '22': ('Trace 尾', ['trace 尾', '滑条尾', '滑键尾']),
}


def timing_title(name):
    return name + '的判定时间窗'


_ALIASES = {alias: timing_title(name) for name, aliases in NOTES.values() for alias in aliases}
TIMING_TITLES = frozenset(_ALIASES.values())
_COMPACT = {alias.replace(' ', ''): title for alias, title in _ALIASES.items()}
_ALIAS = re.compile('|'.join(
    (r'(?<![a-z])' if alias[0].isascii() else '') + re.escape(alias).replace(r'\ ', ' ?') +
    (r'(?![a-z])' if alias[-1].isascii() else '')
    for alias in sorted(_ALIASES, key=len, reverse=True)))


_JOIN = r'\s*(?:和|跟|与|及|对比|對比|、|/|vs)\s*'
_PART = '|'.join(_HEAD + _TAIL)
_ENDS = re.compile(rf"({'|'.join(_LONG)})({_PART})(?:{_JOIN})?({_PART})")
_PAIR_NAMES = tuple(sorted((*_long_aliases(_HEAD), '单点', 'tap'), key=len, reverse=True))
_SHARED = '|'.join(map(re.escape, _PAIR_NAMES))
_KIND = r'(普通|critical|特殊)'
_VARIANTS = re.compile(rf'{_KIND}\s*({_SHARED})?{_JOIN}{_KIND}\s*({_SHARED})?')


def _shared_note(match):
    first, left, second, right = match.groups()
    if bool(left) == bool(right):
        return match[0]
    base = left or right
    regular, critical = ('tap', 'critical tap') if base in ('tap', '单点') else (base, 'critical ' + base)
    return ' 和 '.join(regular if modifier == '普通' else critical for modifier in (first, second))


def timing_titles(text, *, joined_only=False):
    """Use the longest name at each position so Critical Tap does not also select Tap."""
    text = text.casefold()
    if not re.search(r'毫秒|(?<![a-z])ms(?![a-z])|窗|判定(?:区间|范围|时间)|'
                     r'(?<![a-z])(?:(?:tap|flick|trace)\s*判定|just(?![a-z])|p\s*判(?!断))', text):
        return set()
    # Resolve shared nouns before dropping unrelated tables from a comparison.
    text = _ENDS.sub(r'\1\2 和 \1\3', text)
    text = _VARIANTS.sub(_shared_note, text)
    text = ' '.join(text.split())
    names = list(_ALIAS.finditer(text))
    if joined_only and any(not re.fullmatch(_JOIN + r'(?:普通\s*)?', text[a.end():b.start()])
                           for a, b in zip(names, names[1:])):
        return set()
    return {_COMPACT[m[0].replace(' ', '')] for m in names}


def missing_timing_terms(query, question):
    """A rewrite can lose a shared noun, excluding an explicitly compared table."""
    selected = timing_titles(query)
    if not selected:
        return []
    requested = timing_titles(question, joined_only=True)
    if not selected < requested:
        return []
    missing = requested - selected
    return [aliases[0] for name, aliases in NOTES.values() if timing_title(name) in missing]
