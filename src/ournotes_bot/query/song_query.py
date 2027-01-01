# L3
# Input: 歌曲条件文本或 SongFilter、SongRepository 的歌曲／traits 记录及页码。
# Output: parse_filter 返回 SongFilter | None，非法条件抛 ValueError；execute 返回 SongAnswer，保存确认匹配的歌曲、页码与资料缺失提示，text 展示时切页。
# Pos: Query / Deterministic 的歌曲颜色、激奏顺序与等级条件执行；见 L2-2.md。
# Effects/Dependencies: 读取当前仓库与已关联 traits，不刷新来源；名称解析经 commands 可读本地别名 JSON，保留对根入口的函数内引用。

"""Deterministic song color/mission filtering shared by commands and chat tools."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from ..data import localized_text, normalize
from ..domain.info_catalog import ANOTHER_CATEGORY
from ..i18n import tr
from .song_identity import direct_song_names, song_suggestions, song_suggestion_text
from ..sources.haneoka.song_traits import describe
from .song_parameters import (ANOTHER_WORDS, DIFFS, SongFilter, normalize_ids, parse_song_parameters,
                              song_ids)

MISSION_TYPE = r"(?:JUST|COMBO|LUCK)"
MARKER = re.compile(rf"颜色|属性|[红蓝绿黄紫黑白橙青灰]色|(?:^|\s)[红蓝绿黄紫](?=\s|$)|激奏|击奏|纯{MISSION_TYPE}", re.I)
HELP = "如 /查曲 MyGO just、/查曲 纯JUST 或 /查曲 JUST/JUST/COMBO。单类型表示包含，斜杠序列按顺序精确匹配。"


def parse_filter(query, repository=None, *, force=False, direct_syntax=False):
    text = unicodedata.normalize("NFKC", query).strip()
    if not (force or direct_syntax or MARKER.search(text)):
        return None
    if direct_syntax:
        text = normalize_ids(text)
        ids = song_ids(text)
        if ids:
            another = any(word.casefold() in ANOTHER_WORDS for word in text.split())
            return SongFilter(ids=ids, categories=(ANOTHER_CATEGORY,) if another else ())
    return parse_song_parameters(text, repository, direct=direct_syntax)


def _missing_traits(request, traits, song):
    fields = []
    if request.colors and (traits is None or traits.color is None):
        fields.append("颜色")
    if request.mode and (traits is None or not traits.missions):
        fields.append("激奏")
    if request.categories and not song.catalog.get("music_categories"):
        fields.append("歌曲分类")
    return fields


def traits_match(request, song):
    """True/False/None means match/non-match/missing required evidence."""
    if request.bands:
        if not any(normalize(song.band) == normalize(name) for name in request.bands):
            return False
    if request.categories:
        categories = song.catalog.get("music_categories")
        if categories and not set(categories).intersection(request.categories):
            return False
    traits = song.traits
    if request.colors and traits and traits.color is not None and traits.color not in request.colors:
        return False
    seq, wanted = traits.missions if traits else None, request.missions
    if request.mode and seq:
        matches = {
            "contains": bool(set(wanted) & set(seq)),
            "all": all(seq.count(v) >= wanted.count(v) for v in wanted),
            "pure": set(seq) == set(wanted), "mixed": len(set(seq)) > 1,
            "exact": len(seq) == len(wanted) and all(b in (a, "?") for a, b in zip(seq, wanted)),
        }
        if not matches[request.mode]:
            return False
    return None if _missing_traits(request, traits, song) else True


def charts_match(request, song):
    for names, bounds in request.levels:
        levels = [c.level for c in song.charts if not names or "ALL" in names or c.difficulty in names]
        if not levels:
            return False
        if bounds:
            if (not names or "ALL" in names) and (bounds.low is None or bounds.high is None):
                levels = [max(levels)]
            if not any(bounds.contains(value) for value in levels):
                return False
    return True


def song_order(song):
    order = song.catalog.get("sort_order")
    return (order is None, order or 0, song.id)


@dataclass(frozen=True)
class SongAnswer:
    request: SongFilter
    songs: tuple = ()
    page: int = 1
    warning: str = ""
    unavailable: bool = False
    unknown_entity: bool = False
    missing_count: int = 0
    suggestions: tuple = ()
    suggestion_limit: int = 0
    direct: bool = False
    date_label: str = ""

    @property
    def label(self):
        return f"{self.request.query} {self.date_label}".strip()

    @property
    def status(self):
        if self.suggestions:
            return "ambiguous"
        return "unknown_entity" if self.unknown_entity else "data_unavailable" if self.unavailable else "success" if self.songs else "empty"

    @property
    def footer(self):
        if self.direct:
            return self.warning
        from ..commands import page_notice
        value = page_notice("songs", self.request.query, self.page, len(self.songs), "zh")
        return value + ("\n" + self.warning if self.warning else "")

    def text(self, locale="zh", *, tool_page=False):
        from ..commands import page_slice
        if self.suggestions:
            return song_suggestion_text(self.suggestions, locale, self.warning, limit=self.suggestion_limit)
        if not self.songs:
            if self.unknown_entity:
                message = f"找不到歌曲或乐队「{self.request.term}」。"
            elif self.unavailable:
                message = "这次无法判断哪些歌曲符合条件。"
            elif self.missing_count:
                message = "现有资料中未确认有歌曲符合条件。"
            else:
                message = "没有符合条件的歌曲。"
            if tool_page:
                return "\n".join(filter(None, (message, self.warning)))
            if self.direct:
                return "\n".join(filter(None, (message, f"条件：{self.label}", self.warning)))
            return message + "\n" + (self.warning + "\n" if self.warning else "") + HELP
        # Typed tools page even exact IDs. Don't serialize their OR filters
        # as a direct command with a different meaning.
        lines = [] if tool_page else ["歌曲筛选 · " + self.label]
        visible = self.songs if self.direct and not tool_page else page_slice(self.songs, self.page)
        for index, song in enumerate(visible, 1):
            levels = " / ".join(str(chart.level) for chart in song.charts)
            lines.append(f"{index:02d}. ID {song.id}  {localized_text(song, 'title', locale)} · "
                         f"{localized_text(song, 'band', locale)}  {levels}\n{describe(song)}")
        if tool_page and not visible:
            lines.append("本页没有歌曲。")
        if self.direct or tool_page:
            return "\n".join(filter(None, (*lines, self.warning)))
        return "\n".join(lines) + "\n" + self.footer


def execute(request, repository, page=1, *, direct_song_keywords=False, release=None):
    from ..commands import _song_name_matches
    catalog = repository.capture_catalog()
    stale = catalog.cache_state == 'stale'
    days = release.matching(catalog, "songs", repository.songs) if release else None
    date_label = release.label if release else ""
    suggestion_limit = 0
    missing = []
    if request.ids:
        visible = {song.id: song for song in repository.songs}
        candidates = [visible[i] for i in request.ids if i in visible]
        missing = [str(i) for i in request.ids if i not in visible]
    elif direct_song_keywords:
        candidates, suggestion_limit = direct_song_names(repository, request.term)
    else:
        candidates = _song_name_matches(repository, request.term) if request.term else list(repository.songs)
    if request.term and not candidates:
        return SongAnswer(request, page=page, unknown_entity=True, direct=direct_song_keywords, date_label=date_label,
                          warning='Haneoka 旧缓存；未命中不代表最新资料不存在。' if stale else '')
    candidates = [s for s in candidates if (days is None or s.id in days) and charts_match(request, s)]
    unknown, matches = 0, []
    missing_fields = set()
    for song in candidates:
        keep = traits_match(request, song)
        if keep is None:
            unknown += 1
            missing_fields.update(_missing_traits(request, song.traits, song))
            continue
        if not keep:
            continue
        matches.append(song)
    fields = "／".join(field for field in ("颜色", "激奏", "歌曲分类") if field in missing_fields)
    unavailable = unknown > 0 and unknown == len(candidates)
    if unavailable:
        warning = f"所需的歌曲资料暂不可用（缺少{fields}），等待后台同步后重试。"
    else:
        warning = f"有 {unknown} 首歌曲缺少所需{fields}资料，未参与筛选。" if unknown else ""
    if missing:
        warning = ("未找到 ID " + "、".join(missing) + " " + warning).strip()
    if stale or any(s.traits and s.traits.stale for s in candidates):
        warning += " Haneoka 旧缓存。"
    if not suggestion_limit and not request.ids:
        matches.sort(key=song_order)
    if not suggestion_limit and days is not None:
        matches.sort(key=lambda s: days[s.id], reverse=True)
    return SongAnswer(request, () if suggestion_limit else tuple(matches), page, warning, unavailable=unavailable,
                      missing_count=unknown, suggestions=song_suggestions(matches, suggestion_limit),
                      suggestion_limit=suggestion_limit, direct=direct_song_keywords or bool(request.ids), date_label=date_label)
