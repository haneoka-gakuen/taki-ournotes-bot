# L3
# Input: 查谱面参数或候选序号后的选项、当前可见歌曲目录。
# Output: 歌名或歌曲 ID、难度（可由谱面 ID 指定）、镜像和五段技能秒数。
# Pos: Query / Deterministic；直接查询和续选共享同一套选项。
# Effects: 只读可见目录和本地别名。
from __future__ import annotations

from dataclasses import dataclass
import math
import re

from ..data import normalize
from ..domain.meta_query import DIFFICULTIES
from ..i18n import tr
from .song_identity import protect_entity
from .song_parameters import ANOTHER_WORDS, DIFFS, band_names, normalize_band_words, normalize_ids, song_ids


@dataclass(frozen=True)
class ChartParameters:
    query: str
    difficulty: str = ""
    mirror: bool = False
    coverage: tuple[float, ...] = ()
    bands: tuple[str, ...] = ()
    another: bool = False

    @property
    def subject(self):
        name = self.query or " ".join(self.bands)
        return f"{name} Another".strip() if self.another else name


# LiveAtlas difficulty badges in song/ratings, independent of song attributes.
_DIFFICULTIES = {
    **DIFFS, "E": "EASY", "N": "NORMAL", "H": "HARD", "EXP": "EXPERT",
    **{word: difficulty for difficulty, words in (
        ("EASY", "蓝 藍 青 蓝青 BLUE CYAN"),
        ("NORMAL", "绿 綠 GREEN"),
        ("HARD", "橙 橘 黄 黃 ORANGE YELLOW"),
        ("EXPERT", "红 紅 RED"),
    ) for word in words.split()},
}
_NUMBER = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_NUMERIC = re.compile(r"[+-]?(?:[0-9.][0-9.eE+-]*|nan|inf(?:inity)?)", re.I)


def _coverage(values, locale):
    if len(values) not in (1, 5) or any(not _NUMBER.fullmatch(v) for v in values):
        raise ValueError(tr(locale, "chart_coverage_invalid"))
    durations = tuple(float(v) for v in values)
    if not all(math.isfinite(v) and v > 0 for v in durations):
        raise ValueError(tr(locale, "chart_coverage_invalid"))
    return durations * 5 if len(durations) == 1 else durations


def _chart_id(ident: int, repository) -> tuple[int, str]:
    """A score ID appends the two-digit difficulty index to a six-digit song ID."""
    song_id, index = divmod(ident, 100)
    if not 100000 <= song_id <= 999999 or index >= len(DIFFICULTIES):
        return ident, ""
    difficulty = DIFFICULTIES[index].upper()
    if repository is None:
        return song_id, difficulty
    if any(song.id == ident for song in repository.songs):
        return ident, ""
    song = next((s for s in repository.songs if s.id == song_id), None)
    if song is None or not any(c.difficulty == difficulty for c in song.charts):
        return ident, ""
    # Yume only has difficulty names. Check the actual score ID in Haneoka catalogs.
    source = song.catalog.get("chart_source")
    if source is not None:
        entries = source.get("song", {}).get("difficulty", ())
        if not any(d.get("scoreId") == ident and d.get("difficulty") == index for d in entries):
            return ident, ""
    return song_id, difficulty


def parse_chart_parameters(text: str, repository=None, locale="zh", *, followup=False, allow_empty=False) -> ChartParameters:
    text = normalize_ids(text)
    text, protected = protect_entity(text, repository)
    names = band_names(repository) if repository is not None else {}
    text = normalize_band_words(text, names)
    text = re.sub(r"(?<!\S)(?:覆盖|覆蓋)\s*=\s*", "覆盖=", text)
    text = re.sub(r"\s*([/、,])\s*", r"\1", text)
    words, values, ids = [], [], set()
    if protected:
        if protected.isdecimal() and song_ids(protected):
            ids.add(int(protected))
        else:
            words.append(protected)
    difficulty = ""
    mirror = False
    another = False
    for word in text.split():
        if not followup and word.casefold() in ANOTHER_WORDS:
            another = True
            continue
        requested = _DIFFICULTIES.get(word.upper().removesuffix("色"))
        if requested:
            if difficulty and difficulty != requested:
                raise ValueError(tr(locale, "chart_difficulty_repeated"))
            difficulty = requested
            continue
        if word.casefold() in {"镜像", "鏡像", "反转", "反轉", "mirror", "-m"}:
            mirror = True
            continue
        named = word.startswith("覆盖=")
        parts = re.split(r"[/、,]", word.removeprefix("覆盖="))
        if not named and not followup:
            try:
                found = song_ids(word)
            except ValueError:
                raise ValueError(tr(locale, "chart_full_id")) from None
            if word.startswith("#") and not found:
                raise ValueError(tr(locale, "chart_full_id"))
            if found:
                if not all(song_ids(part) for part in parts):
                    raise ValueError(tr(locale, "chart_unknown", value=word))
                ids.update(found)
                continue
        if named or any(_NUMERIC.fullmatch(v) for v in parts):
            if values and (named or len(values) >= 5):
                raise ValueError(tr(locale, "chart_coverage_repeated"))
            values.extend(parts)
        elif followup or "=" in word:
            raise ValueError(tr(locale, "chart_unknown", value=word))
        else:
            words.append(word)
    if len(ids) > 1:
        raise ValueError(tr(locale, "chart_multiple_ids"))
    if ids and words:
        raise ValueError(tr(locale, "chart_unknown", value=" ".join(words)))
    bands = ()
    if words and words != [protected]:
        bands = tuple(dict.fromkeys(names[normalize(word)] for word in words if normalize(word) in names))
        words = [word for word in words if normalize(word) not in names]
    if ids:
        song_id, implied = _chart_id(next(iter(ids)), repository)
        if implied and difficulty and implied != difficulty:
            raise ValueError(tr(locale, "chart_difficulty_repeated"))
        query = str(song_id)
        difficulty = implied or difficulty
    else:
        query = " ".join(words)
    coverage = _coverage(values, locale) if values else ()
    if not query and not bands and not another and not followup and not allow_empty:
        raise ValueError(tr(locale, "chart_needs_song"))
    return ChartParameters(query, difficulty, mirror, coverage, bands, another)
