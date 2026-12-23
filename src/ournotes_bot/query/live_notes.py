"""Shared names for timing drafts and note-specific chat searches."""
import re

NOTES = {
    '1': ('普通单点 Tap', ['普通单点', '普通点击', 'tap', '单点', '蓝键']),
    '2': ('Critical Tap 特殊单点', ['critical tap', '特殊单点', '重音', '暴击单点']),
    '5': ('Flick 拨动（含拨动尾）', ['flick', '拨动', '粉键', '划键', '上滑', '甩键', '粉尾', '粉条尾']),
    '10': ('普通长按头', ['长按头', '长条起点', '长条头', '长按起点']),
    '11': ('普通长按尾', ['长按尾', '长条尾', '松手', '尾判', '长按结束']),
    '12': ('未确认名称的类型 12', ['类型12']),
    '15': ('Critical 长按头', ['critical 长按头', 'critical 长条头', '特殊长按头']),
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


def timing_titles(text):
    """Use the longest name at each position so Critical Tap does not also select Tap."""
    if not re.search(r'毫秒|(?<![a-z])ms(?![a-z])|窗|判定(?:区间|范围|时间)|'
                     r'(?<![a-z])(?:(?:tap|flick|trace)\s*判定|just(?![a-z]))', text):
        return set()
    return {_COMPACT[m[0].replace(' ', '')] for m in _ALIAS.finditer(' '.join(text.split()))}
