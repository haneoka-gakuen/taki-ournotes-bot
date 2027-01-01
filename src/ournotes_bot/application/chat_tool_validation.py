# L3: Agent tool arguments grounded in original user conditions and trusted reads.
# Effects: Read local aliases and catalog records only. Never execute a model command.
"""Validate the four structured search tools before resolving a QuerySpec."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
import unicodedata
from typing import Any

from ..commands import split_page, split_card_rarity
from ..data import SongRepository, normalize
from ..query.card_catalog import LIVE, MEMBER_LIVE
from ..query.entity_lexicon import AnchorResult, EntityRef, find_anchor, resolve_entity
from ..query.song_conditions import extract_song_conditions
from ..structured_query import QuerySpec
from .chat_catalog_arguments import grounded_catalog


_SKILL_PLACEHOLDERS = frozenset({
    "哪些", "有哪些", "什么", "有什么", "有啥", "有什么样", "有什么样的",
})


def is_skill_placeholder(value: str) -> bool:
    """Return true only when the complete skill value is a question placeholder."""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    normalized = "".join(normalized.split()).strip("，,。？?！!、·・“”\"'")
    return normalized in _SKILL_PLACEHOLDERS


@dataclass(frozen=True)
class Capability:
    id: str
    intent: str
    description: str
    allowed_parameters: tuple[str, ...]

    def invalid_fields(self, arguments: object) -> tuple[str, ...]:
        if not isinstance(arguments, dict):
            return ("arguments",)
        invalid = [key for key in arguments if key not in self.allowed_parameters]
        query = arguments.get("query", "")
        if not isinstance(query, str) or len(query.strip()) > 50:
            invalid.append("query")
        elif not query.strip() and self.intent == "chart":
            invalid.append("query")
        if "page" in arguments and (not isinstance(arguments["page"], int)
                                     or isinstance(arguments["page"], bool)
                                     or not 1 <= arguments["page"] <= 100):
            invalid.append("page")
        difficulty = arguments.get("difficulty", "")
        allowed_difficulties = ("", "EASY", "NORMAL", "HARD", "EXPERT", "ALL") if self.intent == "song" else ("", "EASY", "NORMAL", "HARD", "EXPERT")
        if difficulty not in allowed_difficulties:
            invalid.append("difficulty")
        operator = arguments.get("level_operator", "")
        if operator not in ("", "gte", "gt", "lte", "lt", "eq"):
            invalid.append("level_operator")
        level = arguments.get("level")
        if level is not None and (type(level) is not int or not 1 <= level <= 40):
            invalid.append("level")
        if self.intent == "song":
            if bool(operator) != (level is not None):
                invalid.extend(("level_operator", "level"))
            if difficulty and not operator and not (arguments.get("colors") or arguments.get("mission_mode")):
                invalid.append("difficulty")
        arrays = {"colors": {1, 2, 3, 4, 5},
                  "missions": {"JUST", "COMBO", "LUCK"},
                  "rarities": {2, 3, 4, 10} if self.intent == "support_card" else {2, 3, 4, 20},
                  "live_categories": LIVE if self.intent == "support_card" else MEMBER_LIVE,
                  "gekisou_categories": {"JUST", "COMBO", "LUCK"}}
        for key, values in arrays.items():
            if key not in arguments:
                continue
            items = arguments[key]
            if (not isinstance(items, list) or len(items) > 16
                    or any(type(v) not in {int, str} or v not in values for v in items)):
                invalid.append(key)
        for key in ("tags", "characters", "bands"):
            if key in arguments and (not isinstance(arguments[key], list) or len(arguments[key]) > 16
                    or any(not isinstance(v, str) or not 1 <= len(v.strip()) <= 50 for v in arguments[key])):
                invalid.append(key)
        if "integer_level" in arguments and (type(arguments["integer_level"]) is not bool
                                             or arguments["integer_level"] and level is None):
            invalid.append("integer_level")
        if "mission_mode" in arguments and arguments["mission_mode"] not in ("", "contains", "all", "pure", "mixed", "exact"):
            invalid.append("mission_mode")
        if "skill_query" in arguments and (
            not isinstance(arguments["skill_query"], str)
            or len(arguments["skill_query"].strip()) > 30
            or is_skill_placeholder(arguments["skill_query"])
        ):
            invalid.append("skill_query")
        if "skill_kind" in arguments and arguments["skill_kind"] not in (
            "", "leader", "live", "gekisou",
        ):
            invalid.append("skill_kind")
        if "rarity" in arguments:
            rarity = arguments["rarity"]
            if rarity is not None and (not isinstance(rarity, int)
                                       or isinstance(rarity, bool) or rarity not in {2, 3, 4}):
                invalid.append("rarity")
        return tuple(dict.fromkeys(invalid))


CAPABILITIES = {
    "song.search": Capability(
        "song.search", "song", "按条件筛选歌曲。",
        ("query", "difficulty", "level_operator", "level", "integer_level", "colors", "mission_mode", "missions", "page"),
    ),
    "chart.get": Capability(
        "chart.get", "chart", "按原句查询一首歌的谱面等级或 Note 数。",
        ("query", "difficulty"),
    ),
    "member_card.search": Capability(
        "member_card.search", "card", "按条件筛选或查成员卡详情。",
        ("query", "skill_query", "skill_kind", "rarity", "rarities", "colors", "live_categories", "gekisou_categories", "tags", "characters", "bands", "page"),
    ),
    "support_card.search": Capability(
        "support_card.search", "support_card", "按条件筛选或查留影卡详情。",
        ("query", "rarity", "rarities", "colors", "live_categories", "gekisou_categories", "characters", "bands", "page"),
    ),
}

UNKNOWN_ENTITY = "当前数据中无法确认这个查询对象。请用歌曲、乐队、角色、成员卡或支援卡的原名或 ID 重试。"
AMBIGUOUS_ENTITY = "这句话提到了多个可查询对象，请只保留一个歌曲、乐队、角色、成员卡或支援卡名称。"


class OutcomeCode(str, Enum):
    SUCCESS = "success"
    UNKNOWN_ENTITY = "unknown_entity"
    AMBIGUOUS = "ambiguous"
    INVALID_ARGUMENTS = "invalid_arguments"


@dataclass(frozen=True)
class ValidationResult:
    spec: QuerySpec | None
    code: OutcomeCode
    invalid_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class EntityEvidence:
    """Host-owned identity from a successful detail read in this exact turn.

    The host owns provenance/turn/freshness checks; this is never model input.
    A source name can identify an ID, but cannot add query conditions/instructions.
    """
    kind: str
    entity_id: int
    source_ref: str
    name: str = ''

    def __post_init__(self):
        if (type(self.kind) is not str or self.kind not in {'song', 'card', 'support_card'}
                or type(self.entity_id) is not int or self.entity_id <= 0
                or type(self.source_ref) is not str or not self.source_ref.strip()
                or len(self.source_ref) > 128 or self.source_ref != self.source_ref.strip()
                or type(self.name) is not str or len(self.name) > 256):
            raise ValueError('entity_evidence_invalid')


def _evidence_anchor(intent, term, repository, entity_evidence):
    """Select only one locally existing, actually read ID; do not parse names."""
    kind = 'song' if intent in {'song', 'chart'} else intent
    rows = {'song': repository.songs, 'card': repository.cards,
            'support_card': repository.support_cards}.get(kind, ())
    ids = {row.id for row in rows}
    if not normalize(term):
        return AnchorResult(None)
    resolved = resolve_entity(intent, term, repository)
    # A known local name/alias must keep its existing identity, even if another
    # source record advertises that same spelling for a different ID.
    local_id = int(resolved) if resolved is not None and resolved.isdecimal() else None
    found = {EntityRef(kind, item.entity_id) for item in entity_evidence
             if item.kind == kind and item.entity_id in ids
             and (item.entity_id == local_id if resolved is not None else
                  bool(item.name) and normalize(term) == normalize(item.name))}
    return AnchorResult(next(iter(found)) if len(found) == 1 else None, len(found) > 1)


_LEVEL_OPERATOR_NAMES = {">=": "gte", ">": "gt", "<=": "lte", "<": "lt"}


def _song_condition_mismatches(arguments: dict[str, Any], question: str) -> tuple[str, ...]:
    evidence = extract_song_conditions(question)
    invalid = []
    if evidence.level_conflict or evidence.decimal_level(question):
        invalid.extend(("level_operator", "level"))
    elif evidence.has_level:
        if arguments.get("level_operator", "") != _LEVEL_OPERATOR_NAMES[evidence.comparison]:
            invalid.append("level_operator")
        proposed_level = arguments.get("level")
        if (isinstance(proposed_level, bool) or not isinstance(proposed_level, (int, float))
                or float(proposed_level) != evidence.level):
            invalid.append("level")
    if evidence.difficulty_conflict:
        invalid.append("difficulty")
    elif evidence.has_difficulty:
        if arguments.get("difficulty", "") != evidence.difficulty:
            invalid.append("difficulty")
    elif evidence.has_level and arguments.get("difficulty", ""):
        invalid.append("difficulty")
    return tuple(dict.fromkeys(invalid))


def validate_arguments(arguments: dict[str, Any], capability: Capability, question: str,
                       repository: SongRepository, *,
                       entity_evidence: tuple[EntityEvidence, ...] = ()) -> ValidationResult:
    """Ground user-supplied filters separately from any host-supplied identity."""
    if (type(entity_evidence) is not tuple or len(entity_evidence) > 60
            or any(type(item) is not EntityEvidence for item in entity_evidence)):
        return ValidationResult(None, OutcomeCode.INVALID_ARGUMENTS, ('entity_evidence',))
    invalid = capability.invalid_fields(arguments)
    if invalid:
        return ValidationResult(None, OutcomeCode.INVALID_ARGUMENTS, invalid)
    intent = capability.intent
    expanded, mismatches = grounded_catalog(arguments, intent, question, repository)
    if mismatches is not None:
        return ValidationResult(expanded, OutcomeCode.INVALID_ARGUMENTS if mismatches else OutcomeCode.SUCCESS,
                                mismatches)
    # Preserve the user's page and single-rarity filter even without extended filters.
    page = split_page(question)[1]
    if arguments.get("page", 1) != page:
        return ValidationResult(None, OutcomeCode.INVALID_ARGUMENTS, ("page",))
    rarity = arguments.get("rarity")
    if intent in {"card", "support_card"}:
        try:
            expected_rarity = split_card_rarity(question)[1]
        except ValueError:
            return ValidationResult(None, OutcomeCode.INVALID_ARGUMENTS)
        if rarity != expected_rarity:
            return ValidationResult(None, OutcomeCode.INVALID_ARGUMENTS, ("rarity",))
    if intent == "song":
        invalid = _song_condition_mismatches(arguments, question)
        if invalid:
            return ValidationResult(None, OutcomeCode.INVALID_ARGUMENTS, invalid)

    term = arguments.get("query", "")
    difficulty = arguments.get("difficulty", "")
    comparison = arguments.get("level_operator", "")
    level = arguments.get("level")
    skill_query = arguments.get("skill_query", "")
    skill_kind = arguments.get("skill_kind", "")
    normalized_question = normalize(question)
    if skill_query and normalize(skill_query) not in normalized_question:
        return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
    kind_words = {"leader": ("队长", "leader"), "live": ("live",), "gekisou": ("激奏",)}
    if skill_kind and not any(
        normalize(word) in normalized_question for word in kind_words[skill_kind]
    ):
        return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
    # Exact level and all-difficulty filters require the grounded catalog form.
    if difficulty == "ALL" or comparison == "eq":
        return ValidationResult(None, OutcomeCode.INVALID_ARGUMENTS)
    read_anchor = (_evidence_anchor(intent, term, repository, entity_evidence)
                   if term.strip() and entity_evidence else AnchorResult(None))
    if read_anchor.entity is not None:
        # A read identity never proves historical chart/card values. Check
        # before lexical anchors: version digits can resemble short song IDs.
        temporal = (('date', r'\d{4}(?:-|/|年)\d{1,2}(?:-|/|月)\d{1,2}日?'),
                    ('version', r'(?:\d+\.\d+(?:\.\d+)?\s*(?:版|版本)|(?:版本?|version|ver\.?|\bv)\s*\d+\.\d+(?:\.\d+)?)'),
                    ('date', r'历史|歷史|以前|旧版|舊版|当时|當時|截至|截止'))
        invalid = tuple(dict.fromkeys(field for field, pattern in temporal if re.search(pattern, question, re.I)))
        if invalid:
            return ValidationResult(None, OutcomeCode.INVALID_ARGUMENTS, invalid)
    anchor = find_anchor(
        intent, question, repository,
        explicit_card_ids=intent == "card" and bool(skill_query or skill_kind),
    )
    if anchor.ambiguous:
        return ValidationResult(None, OutcomeCode.AMBIGUOUS)
    source_grounded = False
    if anchor.entity is None and term.strip() and entity_evidence:
        if read_anchor.ambiguous:
            return ValidationResult(None, OutcomeCode.AMBIGUOUS)
        if read_anchor.entity is not None:
            if intent == 'chart':
                song_anchor = find_anchor('song', question, repository)
                if song_anchor.ambiguous:
                    return ValidationResult(None, OutcomeCode.AMBIGUOUS)
                if song_anchor.entity is not None and song_anchor.entity.kind == 'band':
                    song = next(row for row in repository.songs if row.id == read_anchor.entity.value)
                    if song.band.casefold() != song_anchor.entity.value.casefold():
                        return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
            anchor, source_grounded = read_anchor, True
    if anchor.entity is None and intent == "chart":
        return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
    if (intent == "card" and anchor.entity is None and "技能" in question
            and not (skill_query or skill_kind)):
        # A structurally valid "which cards' skill ..." question cannot be
        # turned into an unfiltered catalog listing by omitting its predicate.
        return ValidationResult(None, OutcomeCode.INVALID_ARGUMENTS)
    if term.strip() and not source_grounded:
        if resolve_entity(intent, term, repository) is None:
            return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
        proposed = find_anchor(intent, term, repository)
        if proposed.ambiguous or proposed.entity != anchor.entity:
            return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
    symbol = {"gte": ">=", "gt": ">", "lte": "<=", "lt": "<"}.get(comparison, "")
    display = str(anchor.entity.value) if anchor.entity else ""
    spec = QuerySpec(
        intent, anchor.entity, difficulty, symbol,
        float(level) if comparison else None, display_name=display,
        skill_query=skill_query.strip(), skill_kind=skill_kind, page=page, rarity=rarity,
    )
    return ValidationResult(spec, OutcomeCode.SUCCESS)
