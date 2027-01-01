# L3: One schema for catalog calls and typed, read-only search parameters.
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
from ..domain.model_calls import ModelError, require
from ..domain.card_query import CardFilters
from ..domain.attributes import attribute_id
from ..query.card_catalog import LIVE, MEMBER_LIVE
from ..query.song_query import parse_filter
from ..query.skill_filters import mentions_skill_scope
from ..query.entity_lexicon import AnchorResult, EntityRef, card_number_mentions, find_anchor, resolve_entity
from ..query.song_conditions import extract_song_conditions
from ..structured_query import QuerySpec
from .chat_catalog_arguments import CARD_FIELDS, OPERATORS, card_conditions, card_filters, card_spec, song_filter
from .chat_catalog_evidence import UnresolvedSong, catalog_conditions, color_conditions, protected_text


def obj(properties,required=()):
    return {'type':'object','properties':properties,'required':list(required),'additionalProperties':False}


def enum(values): return {'type':'string','enum':list(values)}
def string(limit=50): return {'type':'string','maxLength':limit}
def array(item,limit=16): return {'type':'array','items':item,'maxItems':limit}


PARAMETERS={
    'query':string(),'difficulty':enum(('', 'EASY','NORMAL','HARD','EXPERT','ALL')),
    'level_operator':enum(('', 'gte','gt','lte','lt','eq')),
    'level':{'type':['integer','null'],'minimum':1,'maximum':40},
    'page':{'type':'integer','minimum':1,'maximum':100},'integer_level':{'type':'boolean'},
    'skill_query':string(30),'skill_kind':enum(('', 'leader','live','gekisou')),
    'rarity':{'type':['integer','null'],'enum':[None,2,3,4]},
    'rarities':array({'type':'integer','enum':[2,3,4,10,20]}),
    'colors':array({'type':'integer','enum':[1,2,3,4,5]}),
    'mission_mode':enum(('', 'contains','all','pure','mixed','exact')),
    'missions':array(enum(('JUST','COMBO','LUCK')), 3),
    'live_categories':array(enum(LIVE)),
    'gekisou_categories':array(enum(('JUST','COMBO','LUCK'))),
    **{key:array(string()) for key in ('tags','characters','bands')},
}


def canonicalize_codes(args):
    """Normalize finite catalog codes on the decoded call only. Leave free text intact."""
    if not isinstance(args, dict):
        return
    for field, values in args.items():
        schema = PARAMETERS.get(field, {})
        if not isinstance(values, list) or len(values) > schema.get('maxItems', 0):
            continue
        codes = {code.lower(): code for code in schema.get('items', {}).get('enum', ()) if isinstance(code, str)}
        if codes:
            args[field] = [codes.get(v.lower(), v) if isinstance(v, str) and v.isascii() else v for v in values]


def check_schema(value,schema):
    if 'anyOf' in schema:
        for candidate in schema['anyOf']:
            try: check_schema(value,candidate);return
            except ModelError: pass
        raise ModelError('invalid_argument')
    types=schema['type'];types=types if isinstance(types,list) else [types]
    kind='null' if value is None else 'boolean' if type(value) is bool else 'integer' if type(value) is int else 'number' if type(value) is float else 'string' if type(value) is str else 'array' if type(value) is list else 'object' if type(value) is dict else 'invalid'
    require(kind in types or kind=='integer' and 'number' in types,'invalid_argument')
    require('enum' not in schema or value in schema['enum'],'invalid_argument')
    if kind=='object':
        require(not set(value)-set(schema['properties']) and set(schema['required'])<=set(value),'invalid_argument')
        for key,item in value.items(): check_schema(item,schema['properties'][key])
    elif kind=='array':
        require(schema.get('minItems',0)<=len(value)<=schema['maxItems'],'invalid_argument')
        for item in value: check_schema(item,schema['items'])
    elif kind=='string': require(len(value)<=schema.get('maxLength',100),'invalid_argument')
    elif kind in ('integer','number'):
        require(schema.get('minimum',-10**15)<=value<=schema.get('maximum',10**15),'invalid_argument')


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

    @property
    def parameters(self):
        params = {k: PARAMETERS[k] for k in self.allowed_parameters}
        if self.intent == "card":
            params["live_categories"] = array(enum(MEMBER_LIVE))
            params["rarities"] = array({"type": "integer", "enum": [2, 3, 4, 20]})
        elif self.intent == "support_card":
            params["rarities"] = array({"type": "integer", "enum": [2, 3, 4, 10]})
        elif self.intent == "chart":
            params["difficulty"] = enum(d for d in PARAMETERS["difficulty"]["enum"] if d != "ALL")
        return params

    def invalid_fields(self, arguments: object) -> tuple[str, ...]:
        if not isinstance(arguments, dict):
            return ("arguments",)
        params = self.parameters
        invalid = []
        for key, value in arguments.items():
            try:
                check_schema(value, params[key])
            except (KeyError, ModelError):
                invalid.append(key)
        if invalid:
            return tuple(invalid)
        if self.intent == "chart" and not arguments.get("query", "").strip():
            invalid.append("query")
        for key in ("tags", "characters", "bands"):
            if any(not v.strip() for v in arguments.get(key, ())):
                invalid.append(key)
        if arguments.get("rarity") is not None and arguments.get("rarities"):
            invalid.extend(("rarity", "rarities"))
        if is_skill_placeholder(arguments.get("skill_query", "")):
            invalid.append("skill_query")
        if self.intent == "song":
            operator, level = arguments.get("level_operator"), arguments.get("level")
            if bool(operator) != (level is not None):
                invalid.extend(("level_operator", "level"))
            if arguments.get("integer_level") and level is None:
                invalid.append("integer_level")
            mode, missions = arguments.get("mission_mode"), arguments.get("missions")
            if bool(mode and mode != "mixed") != bool(missions):
                invalid.extend(("mission_mode", "missions"))
            elif missions and mode in ("pure", "exact") and len(missions) != (1 if mode == "pure" else 3):
                invalid.append("missions")
        return tuple(dict.fromkeys(invalid))


CAPABILITIES = {
    "song.search": Capability(
        "song.search", "song", "自主筛选歌曲并翻页。",
        ("query", "difficulty", "level_operator", "level", "integer_level", "colors", "mission_mode", "missions", "page"),
    ),
    "chart.get": Capability(
        "chart.get", "chart", "查询已明确歌曲的谱面等级或 Note 数。",
        ("query", "difficulty"),
    ),
    "member_card.search": Capability(
        "member_card.search", "card", "自主筛选成员卡并翻页，技能类型与关键词匹配同一技能。",
        ("query", "skill_query", "skill_kind", "rarity", "rarities", "colors", "live_categories", "gekisou_categories", "tags", "characters", "bands", "page"),
    ),
    "support_card.search": Capability(
        "support_card.search", "support_card", "自主筛选留影卡并翻页。",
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
    exploratory: bool = False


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


_LEVEL_OPERATOR_NAMES = {v: k for k, v in OPERATORS.items()}


def _song_condition_mismatches(arguments, question, evidence):
    invalid = []
    if evidence.level_conflict or evidence.decimal_level(question):
        invalid.extend(("level_operator", "level"))
    elif evidence.has_level:
        if arguments.get("level_operator", "") != _LEVEL_OPERATOR_NAMES[evidence.comparison]:
            invalid.append("level_operator")
        if arguments.get("level") != evidence.level:
            invalid.append("level")
    if evidence.difficulty_conflict:
        invalid.append("difficulty")
    elif evidence.has_difficulty:
        if arguments.get("difficulty", "") != evidence.difficulty:
            invalid.append("difficulty")
    return tuple(dict.fromkeys(invalid))


def _invalid(*fields):
    return ValidationResult(None, OutcomeCode.INVALID_ARGUMENTS, fields)


def _card_read(args, intent, repository, subject, requested, masked, page, exploratory):
    support = intent == "support_card"
    try:
        proposed = card_filters(args, repository, support=support, subject=subject)
    except ValueError:
        return _invalid("filters")
    if requested is not None:
        expected = requested.filters
        if requested.card_id is not None:
            expected = CardFilters(title_ids=(requested.card_id,))
    else:
        try:
            rarity = split_card_rarity(masked)[1]
        except ValueError:
            return _invalid("rarity")
        colors = tuple(code for word in re.findall(r".色",color_conditions(masked))
                       if (code := attribute_id(word)) is not None)
        expected = CardFilters(rarity=(rarity,) if rarity else (),type=colors)
    required = card_conditions(expected)
    supplied = card_conditions(proposed)
    if requested is None and subject and not exploratory:
        required.update(card_conditions(card_filters({}, repository, support=support, subject=subject)))
    if missing := tuple(k for k, v in required.items() if supplied.get(k) != v):
        return _invalid(*missing)
    # Extra predicates can always be read. Only confirm a list for display
    # when it preserves the user's constraints, including a skill predicate.
    skill = normalize(args.get("skill_query", ""))
    kind = args.get("skill_kind", "")
    asks_skill = not support and requested is None and "技能" in masked
    if skill or kind:
        words = normalize(masked)
        exploratory |= not asks_skill or skill not in words or bool(kind and not mentions_skill_scope(words, kind))
    elif asks_skill and not (subject and subject.kind == "card"):
        exploratory = True
    # A keyword search alone is not a structured list request.
    exploratory |= supplied != required or not supplied
    try:
        spec = card_spec(args, repository, intent, proposed, subject=subject, page=page,
                         requested=requested if not exploratory else None)
    except ValueError:
        return _invalid("skill_query")
    return ValidationResult(spec, OutcomeCode.SUCCESS, exploratory=exploratory)


def _song_read(args, repository, subject, requested, question, page, exploratory):
    typed = song_filter(args, subject)
    if requested is not None:
        req = requested.song_filter or parse_filter(requested.song_query, repository, force=True)
        exploratory |= requested.song_filter is not None
        if req.bands or req.categories or len(req.levels) > 1 or any(len(d) > 1 for d, _ in req.levels):
            return _invalid("query")
        if req.term:
            anchor = find_anchor("song", req.term, repository)
            if anchor.ambiguous or subject != anchor.entity:
                return _invalid("query")
        if req.colors and set(req.colors) != set(typed.colors):
            return _invalid("colors")
        if req.mode and (typed.mode != req.mode or
                         (req.missions != typed.missions if req.mode == "exact"
                          else sorted(req.missions) != sorted(typed.missions))):
            return _invalid("missions")
        if req.difficulty and req.difficulty != typed.difficulty:
            return _invalid("difficulty")
        if req.single_range and (req.single_range != typed.single_range or not args.get("integer_level")):
            return _invalid("level")
        exploratory |= (bool(subject) != bool(req.term) or bool(typed.colors) != bool(req.colors)
                         or bool(typed.mode) != bool(req.mode) or typed.levels != req.levels)
        if not exploratory:
            return ValidationResult(requested, OutcomeCode.SUCCESS)
    else:
        evidence = extract_song_conditions(question)
        invalid = _song_condition_mismatches(args, question, evidence)
        if invalid:
            return _invalid(*invalid)
        exploratory |= bool(typed.colors or typed.mode or typed.levels and not evidence.has_level
                            or typed.difficulty and not evidence.has_difficulty)
    if typed.colors or typed.mode or typed.levels and exploratory:
        spec = QuerySpec("song", page=page, song_filter=typed)
    else:
        spec = QuerySpec("song", subject, args.get("difficulty", ""), OPERATORS.get(args.get("level_operator"), ""),
                         args.get("level"), page=page, display_name=str(subject.value) if subject else "")
    return ValidationResult(spec, OutcomeCode.SUCCESS, exploratory=exploratory)


def validate_arguments(arguments: dict[str, Any], capability: Capability, question: str,
                       repository: SongRepository, *,
                       entity_evidence: tuple[EntityEvidence, ...] = ()) -> ValidationResult:
    """Keep explicit constraints. Other typed filters describe a private search, never a user instruction."""
    if (type(entity_evidence) is not tuple or len(entity_evidence) > 60
            or any(type(item) is not EntityEvidence for item in entity_evidence)):
        return _invalid("entity_evidence")
    invalid = capability.invalid_fields(arguments)
    if invalid:
        return _invalid(*invalid)
    intent = capability.intent
    # The local catalog cannot corroborate a historical value.
    temporal = (('date', r'\d{4}(?:-|/|年)\d{1,2}(?:-|/|月)\d{1,2}日?'),
                ('version', r'(?:\d+\.\d+(?:\.\d+)?\s*(?:版|版本)|(?:版本?|version|ver\.?|\bv)\s*\d+\.\d+(?:\.\d+)?)'),
                ('date', r'历史|歷史|以前|旧版|舊版|当时|當時|截至|截止'))
    invalid = tuple(dict.fromkeys(field for field, pattern in temporal if re.search(pattern, question, re.I)))
    if invalid:
        return _invalid(*invalid)
    prepared = protected_text(question, repository) if intent != "chart" else (question, {})
    masked = prepared[0].rstrip(" ？?。！!")
    text, explicit_page = split_page(masked)
    page = arguments.get("page", 1)
    parsed = catalog_conditions(question, repository, prepared=prepared) if intent != "chart" else None
    if isinstance(parsed, UnresolvedSong) and intent == "song":
        parsed = parsed.exploration
    if isinstance(parsed, str) and intent == "song":
        return _invalid("conditions")
    requested = parsed if isinstance(parsed, QuerySpec) and parsed.intent == intent else None
    if requested and requested.page != 1:
        explicit_page = requested.page
    stated_page = text != masked or explicit_page != 1
    if stated_page and page != explicit_page:
        return _invalid("page")
    exploratory = bool(parsed and not requested) or (page != 1 and not stated_page)
    term = arguments.get("query", "").strip()
    read = (_evidence_anchor(intent, term, repository, entity_evidence)
            if term and entity_evidence else AnchorResult(None))
    if read.ambiguous:
        return ValidationResult(None, OutcomeCode.AMBIGUOUS)
    anchor = (AnchorResult(None) if requested and requested.song_filter is None else find_anchor(
        intent, question, repository, explicit_card_ids=intent in ("card","support_card")
        and not masked.isdecimal()))
    if intent in ("card", "support_card"):
        mentioned = card_number_mentions(masked)
        if len(mentioned) > 1:
            # The agent can inspect one of the named cards without substituting it for the comparison.
            exploratory = True
            if (intent, term) in mentioned:
                anchor = AnchorResult(EntityRef(intent, int(term)))
    if anchor.ambiguous:
        return ValidationResult(None, OutcomeCode.AMBIGUOUS)
    subject = anchor.entity
    if term:
        if subject is None and read.entity:
            subject = read.entity
            # A detail read supplies identity, not a request to illustrate that identity.
            exploratory = True
            if intent == "chart":
                song_anchor = find_anchor("song", question, repository)
                if song_anchor.ambiguous:
                    return ValidationResult(None, OutcomeCode.AMBIGUOUS)
                if song_anchor.entity and song_anchor.entity.kind == "band":
                    song = next(row for row in repository.songs if row.id == subject.value)
                    if song.band.casefold() != song_anchor.entity.value.casefold():
                        return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
        else:
            if resolve_entity(intent, term, repository) is None:
                return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
            match = find_anchor(intent, term, repository)
            if not match.entity or match.ambiguous or subject and match.entity != subject:
                return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
            if not subject and match.entity.kind in ("song", "card", "support_card"):
                # A valid color or rarity does not establish an individual identity.
                named = find_anchor(intent, question, repository, explicit_card_ids=not masked.isdecimal()) if requested else anchor
                if named.ambiguous or named.entity != match.entity:
                    return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
            if not subject and not requested:
                exploratory = True
            subject = match.entity
    if intent == "chart":
        if not subject:
            return ValidationResult(None, OutcomeCode.UNKNOWN_ENTITY)
        return ValidationResult(QuerySpec(intent, subject, arguments.get("difficulty", ""),
                                          display_name=str(subject.value)), OutcomeCode.SUCCESS, exploratory=exploratory)
    if intent == "song":
        return _song_read(arguments, repository, subject, requested,
                          question, page, exploratory)
    return _card_read(arguments, intent, repository, subject, requested.card_request if requested else None,
                      masked, page, exploratory)
