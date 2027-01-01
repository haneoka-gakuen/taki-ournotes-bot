# L3
# Input: 查询意图、用户文本、SongRepository 实体集合及别名 JSON。
# Output: AnchorResult（EntityRef／歧义）、实体名称或 None，以及别名文件状态版本。
# Pos: Query / Deterministic 的共享实体定位与别名解析；见 L2-2.md。
# Effects/Dependencies: 读取别名 JSON；内容版本与最后有效快照按路径保存在进程内，失败保留旧值并记录日志，无网络。

"""Resolve query terms and model suggestions against the visible catalog."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

from ..data import CHARACTER_GROUPS, CHARACTER_ALIASES, SongNames, SongRepository, character_identity, normalize, resolve_character_alias

def _default_alias_file() -> Path:
    source_root = Path(__file__).resolve().parents[3]
    source_file = source_root / "query_aliases.json"
    if (source_root / "pyproject.toml").is_file() and source_file.is_file():
        return source_file
    # pip --target installs data-files beside site-packages; a virtualenv puts
    # them under sys.prefix/share. Both are read-only defaults at runtime.
    for base in (Path(__file__).resolve().parents[2], Path(sys.prefix)):
        candidate = base / "share" / "ournotes-qq-bot" / "query_aliases.json"
        if candidate.is_file():
            return candidate
    return source_file


ALIAS_FILE = _default_alias_file()


def _alias_file() -> Path:
    configured = os.getenv("OURNOTES_ALIAS_FILE", "").strip()
    return Path(configured).expanduser().resolve() if configured else ALIAS_FILE


@dataclass(frozen=True)
class EntityRef:
    kind: str
    value: int | str


@dataclass(frozen=True)
class AnchorResult:
    entity: EntityRef | None
    ambiguous: bool = False
    song_choices: tuple = ()


_lock = RLock()
_snapshots: dict[Path, tuple[dict, int, str | None]] = {}
_failures: dict[Path, str] = {}
_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AliasSnapshot:
    entries: dict
    version: int
    status: str | None


_active_aliases: ContextVar[AliasSnapshot | None] = ContextVar('query_alias_snapshot', default=None)


@contextmanager
def alias_scope(*, enabled=True):
    """Use one effective alias file snapshot throughout a logical query."""
    if not enabled or _active_aliases.get() is not None:
        yield
        return
    snapshot = AliasSnapshot(*_load_aliases())
    token = _active_aliases.set(snapshot)
    try:
        yield
    finally:
        _active_aliases.reset(token)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def _validate_aliases(payload: object) -> dict:
    groups = {"song", "band", "character", "card", "support_card", "outside_catalog"}
    if not isinstance(payload, dict) or set(payload) - groups:
        raise ValueError("invalid_categories")
    for kind, entries in payload.items():
        if kind == "outside_catalog":
            if not isinstance(entries, list) or any(not isinstance(v, str) or not normalize(v) for v in entries):
                raise ValueError("invalid_outside_catalog")
            continue
        if not isinstance(entries, dict):
            raise ValueError("invalid_entries")
        normalized = {}
        for name, target in entries.items():
            # Existing multi-server song aliases may have several scoped IDs.
            if kind == "song" and (isinstance(target, list) or type(target) is int):
                values = target if isinstance(target, list) else [target]
                if not values or any(type(v) not in (str, int) or not str(v).strip()
                                     or (str(v).lstrip("+-").isdecimal() and int(v) <= 0) for v in values):
                    raise ValueError("invalid_target")
            elif not isinstance(target, str) or not normalize(target):
                raise ValueError("invalid_target")
            if not normalize(name):
                raise ValueError("invalid_target")
            if isinstance(target, str) and target.lstrip("+-").isdecimal() and int(target) <= 0:
                raise ValueError("invalid_id")
            key = normalize(name)
            if key in normalized and normalized[key] != target:
                raise ValueError("conflicting_alias")
            normalized[key] = target
    return payload


def _load_aliases(path: Path | None = None) -> tuple[dict, int, str | None]:
    snapshot = _active_aliases.get() if path is None else None
    if snapshot is not None:
        return snapshot.entries, snapshot.version, snapshot.status
    path = (path or _alias_file()).resolve()
    with _lock:
        previous = _snapshots.get(path)
        try:
            raw = path.read_bytes()
            version = int.from_bytes(hashlib.sha256(str(path).encode() + b"\0" + raw).digest(), "big")
            if previous and previous[1] == version:
                snapshot = (previous[0], version, None)
            else:
                payload = _validate_aliases(json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object))
                snapshot = (payload, version, None)
            _snapshots[path] = snapshot
            _failures.pop(path, None)
            return snapshot
        except (OSError, ValueError) as exc:
            reason = str(exc) if type(exc) is ValueError else type(exc).__name__
            if _failures.get(path) != reason:
                _logger.warning("Alias lexicon load failed (%s); retaining last valid snapshot if available", reason)
            _failures[path] = reason
            if previous:
                return (previous[0], previous[1], "stale")
            version = int.from_bytes(hashlib.sha256(str(path).encode()).digest(), "big")
            return ({}, version, "unavailable")


def alias_version() -> int:
    return _load_aliases()[1]


def alias_status() -> str:
    """Effective process-local snapshot status; never expose lexicon contents."""
    return _load_aliases()[2] or "current"


def unverified_alias_count(repository: SongRepository) -> int:
    """Count string targets absent/ambiguous in this catalog, not proven bad data.

    Multi-server song ID lists are checked by scoped_song_matches instead.
    """
    return sum(_resolve_alias_target(kind, target, repository) is None
               for kind, entries in _aliases().items() if isinstance(entries, dict)
               for target in entries.values() if isinstance(target, str))


def _aliases(path: Path | None = None) -> dict:
    return _load_aliases(path)[0]


def information_alias_entries() -> tuple[tuple[str, str, str], ...]:
    """Profile and band aliases with their source names still to be verified."""
    entries = _aliases()
    return tuple((kind, alias, target) for kind in ("character", "band")
                 if isinstance(aliases := entries.get(kind, {}), dict)
                 for alias, target in aliases.items() if isinstance(alias, str) and isinstance(target, str))


def information_alias_targets(term: str) -> tuple[tuple[str, str], ...]:
    """Read exact profile/band aliases; callers verify targets against the roster."""
    needle = normalize(term)
    return tuple((kind, target) for kind, alias, target in information_alias_entries()
                 if normalize(alias) == needle)


def information_character_aliases() -> tuple[tuple[str, str], ...]:
    """Return original character alias spellings and their configured targets."""
    return tuple(_aliases().get("character", {}).items())


def song_alias_spellings() -> tuple[str, ...]:
    """Spellings only. Resolve against the current public resource catalog before use."""
    return tuple(_aliases().get("song", {}))


def song_aliases_by_target() -> dict[str, list[str]]:
    """Join to visible song IDs/titles downstream, never materialize hidden records."""
    result = {}
    for alias, targets in _aliases().get("song", {}).items():
        for target in targets if isinstance(targets, list) else (targets,):
            result.setdefault(normalize(str(target)), []).append(normalize(alias))
    return result


def song_alias_targets(needle: str) -> set[str]:
    entries = _aliases().get("song", {})
    targets = []
    if isinstance(entries, dict):
        for alias, target in entries.items():
            if normalize(alias) == needle:
                targets.extend(target if isinstance(target, list) else [target])
    return {normalize(str(t)) for t in targets if isinstance(t, (str, int))}


def source_songs(repository, needle):
    """Lookup a normalized ID or title, including band-qualified versions."""
    index = getattr(repository, "song_name_index", None)
    if index is not None:
        return index.exact.get(needle, ())
    return tuple(song for song in repository.songs
                 if str(song.id) == needle or needle in SongNames.from_song(song, include_bands=False).titles)


def exact_song_selection(repository, term: str, *, include_bands=True):
    """Return None for a keyword miss, () for conflicting alias categories."""
    needle = normalize(term)
    if not needle:
        return None
    direct = source_songs(repository, needle)
    if direct:
        return tuple({song.id: song for song in direct}.values())
    match = resolve_exact_alias("song", term, repository)
    if match.ambiguous:
        return match.song_choices
    if match.entity:
        if match.entity.kind == "song":
            return tuple(s for s in repository.songs if s.id == match.entity.value)
        if include_bands:
            band = normalize(str(match.entity.value))
            return tuple(s for s in repository.songs if normalize(s.band) == band)
    return None


def exact_songs(repository, term: str):
    return exact_song_selection(repository, term, include_bands=False) or ()


def scoped_song_matches(term, songs) -> tuple[str, ...]:
    """Look up a name in the selected server's published metric rows only."""
    needle = normalize(term)
    if not needle:
        return ()
    names = {song.song_id: {song.song_id, *map(normalize, SongNames.title_variants(
        (song.title, *song.titles), (song.band,)))} for song in songs}
    direct = tuple(key for key, titles in names.items() if needle in titles)
    if direct:
        return direct
    targets = song_alias_targets(needle)
    return tuple(key for key, titles in names.items() if targets.intersection(titles))


def _names(item, field: str) -> set[str]:
    values = [getattr(item, field), *item.localized.get(field, {}).values()]
    if field == "title" and hasattr(item, "titles"):
        values.extend(item.titles)
    return {normalize(value) for value in values if value}


def _support_character_names(card, index: int) -> set[str]:
    names = {card.characters[index]}
    for value in card.localized.get("character", {}).values():
        parts = [part.strip() for part in value.split("/")]
        if index < len(parts) and parts[index]:
            names.add(parts[index])
    return names


def distinct_band_names(names):
    """Keep one original spelling per band, ignoring case only."""
    bands = {}
    for name in names:
        bands.setdefault(name.casefold(), name)
    return tuple(bands.values())


def _resolve_source_entity(intent: str, term: str, repository: SongRepository) -> str | None:
    """Return a safe canonical query, or None when a name is absent or ambiguous.

    A model can propose a name, but it cannot add an entity or command syntax to
    the cache. Song and card titles become numeric IDs before reaching commands.
    """
    needle = normalize(term)
    if not needle:
        return None

    if needle.isdecimal():
        number = int(needle)
        if intent in {"song", "chart"}:
            song_ids = {song.id for song in repository.songs}
            if intent == "chart" and number < 100000 and number + 100000 in song_ids:
                number += 100000
            return str(number) if number in song_ids else None
        if intent == "card":
            return str(number) if any(card.id == number for card in repository.cards) else None
        if intent == "support_card":
            return str(number) if any(card.id == number for card in repository.support_cards) else None
        return None

    if intent in {"song", "chart"}:
        title_ids = {song.id for song in source_songs(repository, needle)}
        bands = distinct_band_names(song.band for song in repository.songs
                                    if intent == "song" and needle in _names(song, "band"))
        if len(title_ids) + len(bands) != 1:
            return None
        return str(next(iter(title_ids))) if title_ids else next(iter(bands))

    if intent == "card":
        alias = resolve_character_alias(term)
        if alias and repository.search_cards(alias.display, limit=1):
            return alias.display
        card_ids = {card.id for card in repository.cards if needle in _names(card, "title")}
        characters = {
            character_identity(card.character) for card in repository.cards
            if needle in _names(card, "character")
            or any(needle == normalize(part.strip()) for part in card.character.split("/"))
        }
        bands = distinct_band_names(card.band for card in repository.cards if needle in _names(card, "band"))
        if len(card_ids) + len(characters) + len(bands) != 1:
            return None
        if card_ids:
            return str(next(iter(card_ids)))
        return next(iter(characters or bands))

    if intent == "support_card":
        alias = resolve_character_alias(term)
        if alias and repository.search_support_cards(alias.display, limit=1):
            return alias.display
        card_ids = {card.id for card in repository.support_cards if needle in _names(card, "title")}
        characters = {
            character_identity(name)
            for card in repository.support_cards
            for index, name in enumerate(card.characters)
            if any(needle == normalize(value) for value in _support_character_names(card, index))
        }
        bands = distinct_band_names(
            band for card in repository.support_cards
            for band in card.catalog.get("bands", ())
            if band and needle in band_name_variants(band)
        )
        if len(card_ids) + len(characters) + len(bands) != 1:
            return None
        if card_ids:
            return str(next(iter(card_ids)))
        return next(iter(characters or bands))

    return None


BANDS = {1: 'MyGO!!!!!', 2: 'Ave Mujica', 3: '梦限大MewType', 4: 'millsage', 5: '一家Dumb Rock!'}


def band_name_variants(name: str) -> set[str]:
    names = {normalize(name)}
    dream = {normalize(n) for n in ('夢限大みゅーたいぷ', '梦限大MewType', '夢限大MewType')}
    return dream if names & dream else names


def band_aliases() -> tuple[tuple[str, str], ...]:
    """Names only; callers verify targets against their own resource identity."""
    return tuple(_aliases().get('band', {}).items())


def band_id(term: str) -> int | None:
    names = {key: band_name_variants(name) for key, name in BANDS.items()}
    for alias, target in band_aliases():
        for key, name in BANDS.items():
            if band_name_variants(target) & band_name_variants(name):
                names[key].update(band_name_variants(alias))
    matches = [key for key, variants in names.items() if band_name_variants(term) & variants]
    return matches[0] if len(matches) == 1 else None


def character_name_variants(name: str) -> set[str]:
    """Full civilian names/established translations, excluding invented nicknames."""
    identity = character_identity(name)
    names = {normalize(name)}
    for display, full_names, short_names in CHARACTER_GROUPS:
        if identity == display:
            names.update(normalize(n) for n in (display, *full_names, *short_names))
    return names


class CharacterAmbiguity(ValueError):
    """A name fragment names several currently available characters."""


def resolve_character_fragment(term: str, repository: SongRepository) -> str | None:
    """Only a standalone Han character is a fuzzy character selector."""
    needle = normalize(term)
    if not re.fullmatch(r"[\u3400-\u9fff]", needle):
        return None
    names = [n for c in repository.cards for n in (c.character, *c.localized.get('character', {}).values())]
    names.extend(n for c in repository.support_cards for n in c.characters)
    matches = {}
    for name in names:
        if any(needle in variant for variant in character_name_variants(name)):
            matches.setdefault(character_identity(name), name.rsplit('/', 1)[-1].strip())
    if len(matches) > 1:
        raise CharacterAmbiguity('角色名不唯一：' + '、'.join(sorted(matches.values())) + '。请用完整角色名消除歧义。')
    return next(iter(matches), None)


def _resolve_alias_target(kind: str, target: str, repository: SongRepository) -> str | None:
    """Keep each manually edited alias in its declared entity category."""
    needle = normalize(target)
    if kind == "song":
        matches = {song.id for song in source_songs(repository, needle)}
        return str(next(iter(matches))) if len(matches) == 1 else None
    if kind in {"card", "support_card"}:
        items = repository.cards if kind == "card" else repository.support_cards
        matches = {item.id for item in items if
                   (needle.isdecimal() and item.id == int(needle)) or needle in _names(item, "title")}
        return str(next(iter(matches))) if len(matches) == 1 else None
    if kind == "character":
        matches = {
            character_identity(card.character) for card in repository.cards
            if normalize(character_identity(target)) == normalize(character_identity(card.character))
            or needle in _names(card, "character")
            or any(needle == normalize(part.strip()) for part in card.character.split("/"))
        }
        matches.update(
            character_identity(name) for card in repository.support_cards for name in card.characters
            if normalize(character_identity(target)) == normalize(character_identity(name)) or needle == normalize(name)
        )
        return next(iter(matches)) if len(matches) == 1 else None
    if kind == "band":
        variants = band_name_variants(target)
        names = [item.band for item in (*repository.songs, *repository.cards)
                 if variants.intersection(_names(item, "band"))]
        names.extend(
            band for card in repository.support_cards
            for band in card.catalog.get("bands", ())
            if band and variants.intersection(band_name_variants(band))
        )
        matches = distinct_band_names(names)
        return matches[0] if len(matches) == 1 else None
    return None


def _source_name_exists(intent: str, term: str, repository: SongRepository) -> bool:
    """Keep an exact cache name or ID ahead of a user-maintained nickname."""
    needle = normalize(term)
    if not needle:
        return False
    if intent in {"song", "chart"}:
        index = getattr(repository, "song_name_index", None)
        if index is not None:
            return needle in index.exact or (intent == "song" and needle in index.band_names)
        return any(
            needle == str(song.id) or needle in SongNames.from_song(song, include_bands=False).titles
            or (intent == "song" and needle in _names(song, "band"))
            for song in repository.songs
        )
    if intent == "card":
        return resolve_character_alias(term) is not None or any(
            needle == str(card.id) or needle in _names(card, "title")
            or needle in _names(card, "character") or needle in _names(card, "band")
            or any(needle == normalize(part.strip()) for part in card.character.split("/"))
            for card in repository.cards
        )
    if intent == "support_card":
        return resolve_character_alias(term) is not None or any(
            needle == str(card.id) or needle in _names(card, "title")
            or any(needle == normalize(value)
                   for index in range(len(card.characters))
                   for value in _support_character_names(card, index))
            or any(needle in band_name_variants(band) for band in card.catalog.get("bands", ()) if band)
            for card in repository.support_cards
        )
    return False


def resolve_exact_alias(intent: str, term: str, repository: SongRepository) -> AnchorResult:
    """Resolve one exact verified nickname; report cross-category collisions."""
    kinds = {"song": ("song", "band"), "chart": ("song",),
             "card": ("card", "character", "band"),
             "support_card": ("support_card", "character", "band")}.get(intent, ())
    needle = normalize(term)
    if not needle or _source_name_exists(intent, term, repository):
        return AnchorResult(None)
    entries = _aliases()
    found: set[EntityRef] = set()
    for kind in kinds:
        if kind == "song":
            for target in song_alias_targets(needle):
                found.update(EntityRef("song", song.id) for song in source_songs(repository, target))
            continue
        aliases = entries.get(kind, {})
        if not isinstance(aliases, dict):
            continue
        for alias, target in aliases.items():
            if not isinstance(alias, str) or not isinstance(target, str) or normalize(alias) != needle:
                continue
            canonical = _resolve_alias_target(kind, target, repository)
            if canonical is not None:
                found.add(EntityRef(kind, int(canonical) if kind in {"song", "card", "support_card"} else canonical))
    if len(found) > 1 and all(ref.kind == "song" for ref in found):
        ids = {ref.value for ref in found}
        return AnchorResult(None, True, tuple(s for s in repository.songs if s.id in ids))
    return AnchorResult(next(iter(found)) if len(found) == 1 else None, len(found) > 1)


def card_alias_spellings(*, support=False) -> tuple[str, ...]:
    """Lexical spellings only. Match each candidate through resolve_exact_alias."""
    entries = _aliases()
    return (*CHARACTER_ALIASES, *(alias for kind in ("support_card" if support else "card", "character", "band")
                                 for alias in entries.get(kind, {})))


@alias_scope()
def known_alias_names(repository: SongRepository, text: str | None = None) -> tuple[str, ...]:
    """Only list nicknames that ordinary song/card commands can actually use."""
    entries = _aliases()
    needle = normalize(text) if text is not None else None
    names = [key for key, alias in CHARACTER_ALIASES.items() if needle is None or normalize(key) in needle
             if any(normalize(character_identity(card.character)) == normalize(alias.display)
                    for card in repository.cards) or any(
                        normalize(character_identity(name)) == normalize(alias.display)
                        for card in repository.support_cards for name in card.characters)]
    for kind in ("song", "band", "character", "card", "support_card"):
        aliases = entries.get(kind, {})
        if not isinstance(aliases, dict):
            continue
        intent = "song" if kind in {"song", "band"} else "support_card" if kind == "support_card" else "card"
        for alias in aliases:
            if needle is not None and normalize(alias) not in needle:
                continue
            match = resolve_exact_alias(intent, alias, repository)
            if match.entity or match.song_choices or (
                    kind == "character" and resolve_exact_alias("support_card", alias, repository).entity):
                names.append(alias)
    return tuple(dict.fromkeys(names))


def resolve_entity(intent: str, term: str, repository: SongRepository) -> str | None:
    """Resolve a source name first, then a manually verified alias."""
    direct = _resolve_source_entity(intent, term, repository)
    if direct:
        return direct
    match = resolve_exact_alias(intent, term, repository)
    if match.entity:
        return str(match.entity.value)
    if intent in {'card', 'support_card'}:
        try:
            return resolve_character_fragment(term, repository)
        except CharacterAmbiguity:
            return None
    return None


def _mentioned(text: str, name: str) -> bool:
    needle = normalize(name)
    if not needle:
        return False
    if needle.isdecimal():
        raw = unicodedata.normalize("NFKC", text)
        return bool(re.search(rf"(?<!\d){re.escape(needle)}(?!\d)", raw))
    if len(needle) == 1 and needle.isascii() and needle.isalpha():
        return bool(re.search(r'(?<![a-z])' + re.escape(needle) + r'(?![a-z])', unicodedata.normalize('NFKC', text).casefold()))
    return needle in normalize(text)


def mentions_alias(text, alias):
    """Single Han selectors must stand alone, including in tool-extracted terms."""
    if not _mentioned(text, alias):
        return False
    needle = normalize(alias)
    if len(needle) != 1 or needle.isascii():
        return True
    pattern = (r'(?:^|[\s,，。！？?!=：:]|查询|查看|查一下|查|找)' + re.escape(alias)
               + r'(?=$|[\s,，。！？?!=：:]|的|歌曲|曲目|歌|成员卡|角色卡|卡牌|卡|留影卡|支援卡|快照|乐队|团)')
    return bool(re.search(pattern, text, re.I))


def named_song_versions(text: str, repository: SongRepository, *, anchored_ids=(), include_choices=False,
                        song_clauses=()):
    """Match a title pair before applying a more specific band qualifier."""
    both_versions = re.search(r'(?:两|兩|二|2)(?:个|個|种|種)?版|不同版本', text)
    plural = both_versions or re.search(r'(?:两|兩|二|2)首|同名', text)
    chart = re.search(r'物量|音符|(?:[几幾]|多少)[个個]?[键鍵]|谱面|譜面|等级|等級|难度|難度|(?<![a-z])(?:notes?|ex(?:pert)?|hard|normal|easy)(?![a-z])', text, re.I)
    conflict = chart and re.search(r'\d+(?:\.\d+)?\s*(?:个|個|级|級|notes?)?\s*(?:还是|還是|或是?|vs\.?|/)\s*\d+', text, re.I)
    if chart and re.search(r'哪[个個]|分[别別]是|[对對][应應]哪', text):
        plural = plural or re.search(r'\d+(?:\.\d+)?\s*(?:和|跟|与|與|、)\s*\d+(?:\.\d+)?', text)
    details = include_choices and re.search(r'时长|時長|多少[级級]|[几幾][级級]|(?<![a-z])(?:bpm|nps|id)(?![a-z])', text, re.I)
    multi = include_choices and bool(anchored_ids) and len(song_clauses) > 1
    if not (plural or chart or details or multi or (include_choices and '版' in text)):
        return ()
    question = normalize(text)
    groups = {}
    for song in repository.songs:
        for name in SongNames.from_song(song, include_bands=False).titles:
            if len(name) >= 2 and not name.isdecimal() and name in question:
                groups.setdefault(name, {})[song.id] = song
    # Neither an ambiguous translation nor an incomplete pair can select versions.
    pairs = {tuple(sorted(rows)): rows for rows in groups.values() if len(rows) > 1}
    if len(pairs) != 1:
        return ()
    ids, rows = next(iter(pairs.items()))
    # A previous literal lookup can match the unqualified sibling.
    # Only refine that pair. Never discard an unrelated song in the turn.
    if len(ids) != 2 or (not include_choices and not set(anchored_ids).issubset(ids)):
        return ()
    pair = tuple(rows[ident] for ident in ids)
    explicit = tuple(song for song in pair if _mentioned(text, str(song.id)))
    if explicit:
        only = re.search(r'只(?:看|查|问)\s*(?:ID\s*[:：]?\s*)?(\d+)', text, re.I)
        if not both_versions or (only and only[1] in {str(s.id) for s in explicit}):
            return explicit
    if multi and set(anchored_ids).difference(ids):
        # A band attached to another song cannot qualify this pair.
        clauses = [normalize(part) for part, ident in song_clauses if ident is None or ident in ids]
        question = '|'.join(clauses)
        details = details or any(part in groups and len(groups[part]) == 2 for part in clauses)
    bands = [normalize(song.band) for song in pair]
    terms = [[band] if band else [] for band in bands]
    for alias, target in band_aliases():
        token = normalize(alias)
        if len(token) >= 2 and token in question:
            for i, song in enumerate(pair):
                if normalize(target) in band_name_variants(song.band):
                    terms[i].append(token)
    positions = {i: min(question.index(term) for term in group if term in question)
                 for i, group in enumerate(terms) if any(term in question for term in group)}
    mentioned = sorted(positions, key=positions.get)
    if not (plural or chart or details or mentioned):
        return ()
    if not plural:
        # A band qualifier identifies the chart even when the literal title
        # happens to be the unqualified name of the other band's version.
        if mentioned and bands[0] != bands[1]:
            selected = [i for i in mentioned if not re.search(
                r'(?<!是)不是$|(?:不看|不要|不问|除了|排除)$', question[:positions[i]])]
            if not selected:
                return ()
            if len(selected) == 1:
                return (pair[selected[0]],)
        if not conflict and len(mentioned) < 2:
            # Unqualified chart questions can expose choices without asserting
            # that the user requested a comparison or chose either version.
            return pair if include_choices and not mentioned and not set(anchored_ids).intersection(ids) else ()
    if mentioned == [1, 0]:
        return pair[::-1]
    return pair


SUPPORT_CUE = re.compile(r'SNAP|留影|快照|支援卡', re.I)
MEMBER_CUE = re.compile(r'角色卡|成[员員]卡')
_CARD_KIND = rf'(?:{MEMBER_CUE.pattern}|卡牌|card|(?:{SUPPORT_CUE.pattern})卡?)'
_CARD_ID = re.compile(
    rf"(?:(?P<kind>{_CARD_KIND}|卡)\s*(?:(?:ID|编号)\s*[:：]?\s*)?#?\s*|(?:\bID|编号)\s*[:：#]?\s*)"
    rf"(?P<number>\d+)(?![\d.%])|(?<![\d.])(?P<before>\d+)\s*号\s*(?P<after>{_CARD_KIND}|卡)", re.I)


def expand_card_pairs(text: str) -> str:
    return re.sub(
        rf'(({_CARD_KIND})\s*#?\d+)\s*(?:[和与與跟、]|vs\.?)\s*(#?\d+)(?:\s*[号號]\s*({_CARD_KIND}))?'
        r'(?![^《》\n]{0,96}》)',
        lambda m: m[1] + '和' + (m[4] or m[2]) + m[3], text, flags=re.I)


def card_number_mentions(text: str) -> set[tuple[str | None, str]]:
    """Consume the entire kind and number once, so 留影卡31 cannot also mean 卡31."""
    text = expand_card_pairs(unicodedata.normalize("NFKC", text))
    text = re.sub(r'(?<!\d)\d+(?:\.\d+)?(?=\s*(?:[%★☆]|星|-?stars?(?![A-Za-z])|页|頁|张|張|级|級|秒|格|点|點|次|倍|pt|分[钟鐘]|分(?=$|[\s,。!?、])))',
                  ' ', text, flags=re.I)
    ids = set()
    for match in _CARD_ID.finditer(text):
        cue = match['kind'] or match['after']
        kind = None if not cue else 'support_card' if SUPPORT_CUE.match(cue) else 'card'
        ids.add((kind, match['number'] or match['before']))
    return ids


def find_anchor(intent: str, text: str, repository: SongRepository, *,
                explicit_card_ids: bool = False) -> AnchorResult:
    """Ground a query in names or verified aliases present in the user's text."""
    allowed = {"song": {"song", "band"}, "chart": {"song"},
               "card": {"card", "character", "band"},
               "support_card": {"support_card", "character", "band"}}.get(intent, set())
    found: set[EntityRef] = set()
    if "song" in allowed:
        songs = exact_songs(repository, text)
        if len(songs) > 1:
            return AnchorResult(None, True, songs)
        if songs:
            return AnchorResult(EntityRef("song", songs[0].id))
    exact = resolve_exact_alias(intent, text, repository)
    if exact.entity or exact.ambiguous:
        return exact
    if intent in {'card', 'support_card'}:
        try:
            fragment = resolve_character_fragment(text, repository)
        except CharacterAmbiguity:
            return AnchorResult(None, True)
        if fragment:
            return AnchorResult(EntityRef('character', fragment))

    if "song" in allowed:
        # In a sentence, a complete version title also contains the bare
        # sibling name. Count the latter only when it occurs separately.
        rows = getattr(repository, "song_name_index", None)
        rows = rows.rows if rows else tuple(SongNames.from_song(s, include_bands=False) for s in repository.songs)
        question = normalize(text)
        qualified = {title for row in rows for title in row.titles
                     if "(" in title and title in question and title.endswith(("ver.)", "ver)"))
                     and title.rsplit("(", 1)[0] in row.titles}
        for title in qualified:
            question = question.replace(title, "|")
        for row in rows:
            song = row.song
            names = {str(song.id), *row.titles}
            if intent == "chart" and 100000 < song.id < 200000:
                names.add(str(song.id - 100000))
            if names & qualified or any(_mentioned(question if qualified else text, name) for name in names):
                found.add(EntityRef("song", song.id))
    bands = {}
    if "band" in allowed:
        if intent != "support_card":
            for song in repository.songs:
                if any(_mentioned(text, name) for name in
                       {song.band, *song.localized.get("band", {}).values()}):
                    bands.setdefault(song.band.casefold(), song.band)
        if intent == "card":
            for card in repository.cards:
                if any(_mentioned(text, name) for name in
                       {card.band, *card.localized.get("band", {}).values()}):
                    bands.setdefault(card.band.casefold(), card.band)
        if intent == "support_card":
            for card in repository.support_cards:
                for band in card.catalog.get("bands", ()):
                    if band and any(_mentioned(text, name) for name in band_name_variants(band)):
                        bands.setdefault(band.casefold(), band)
    numbers = None
    if explicit_card_ids and intent in ("card", "support_card"):
        numbers = {n for kind,n in card_number_mentions(text) if kind in (None,intent)}
    if "card" in allowed:
        for card in repository.cards:
            names = {card.title, *card.localized.get("title", {}).values()}
            id_matches = str(card.id) in numbers if numbers is not None else _mentioned(text, str(card.id))
            if id_matches or any(_mentioned(text, name) for name in names):
                found.add(EntityRef("card", card.id))
    if "support_card" in allowed:
        for card in repository.support_cards:
            id_matches = str(card.id) in numbers if numbers is not None else _mentioned(text, str(card.id))
            if id_matches or any(_mentioned(text, name) for name in
                   {card.title, *card.localized.get("title", {}).values()}):
                found.add(EntityRef("support_card", card.id))
    if "character" in allowed:
        if intent == "card":
            for card in repository.cards:
                if any(_mentioned(text, name) for name in
                       {card.character, *card.localized.get("character", {}).values()}):
                    found.add(EntityRef("character", character_identity(card.character)))
        if intent == "support_card":
            for card in repository.support_cards:
                for index, name in enumerate(card.characters):
                    if any(_mentioned(text, value) for value in _support_character_names(card, index)):
                        found.add(EntityRef("character", character_identity(name)))
        for alias_name in CHARACTER_ALIASES:
            if _mentioned(text, alias_name):
                if intent == "support_card":
                    alias = resolve_character_alias(alias_name)
                    if alias is None:
                        continue
                    cards = repository.search_support_cards(alias_name, limit=len(repository.support_cards))
                    found.update(EntityRef("character", character_identity(name))
                                 for card in cards for name in card.characters
                                 if normalize(character_identity(name)) == normalize(alias.display))
                else:
                    cards = repository.search_cards(alias_name, limit=len(repository.cards))
                    found.update(EntityRef("character", character_identity(card.character)) for card in cards)

    aliases = _aliases()
    for kind in allowed:
        entries = aliases.get(kind, {})
        if not isinstance(entries, dict):
            continue
        for alias_name, target in entries.items():
            if not mentions_alias(text, alias_name):
                continue
            if kind == "song":
                found.update(EntityRef("song", s.id) for s in exact_songs(repository, alias_name))
                continue
            canonical = _resolve_alias_target(kind, target, repository)
            if canonical is not None:
                if kind == "band":
                    bands.setdefault(canonical.casefold(), canonical)
                else:
                    found.add(EntityRef(kind, int(canonical) if kind in {"song", "card", "support_card"} else canonical))

    # A specific song/card accompanied by its own band or character is one subject.
    for item in tuple(found):
        if item.kind == "song":
            song = next((row for row in repository.songs if row.id == item.value), None)
            if song:
                bands.pop(song.band.casefold(), None)
        if item.kind == "card":
            card = next((row for row in repository.cards if row.id == item.value), None)
            if card:
                bands.pop(card.band.casefold(), None)
                found.discard(EntityRef("character", character_identity(card.character)))
        if item.kind == "support_card":
            card = next((row for row in repository.support_cards if row.id == item.value), None)
            if card:
                for name in card.characters:
                    found.discard(EntityRef("character", character_identity(name)))
                for band in card.catalog.get("bands", ()):
                    if band:
                        bands.pop(band.casefold(), None)
        if item.kind == "character":
            for card in repository.cards:
                if character_identity(card.character) == item.value:
                    bands.pop(card.band.casefold(), None)

    found.update(EntityRef("band", name) for name in bands.values())
    return AnchorResult(next(iter(found)) if len(found) == 1 else None, len(found) > 1)
