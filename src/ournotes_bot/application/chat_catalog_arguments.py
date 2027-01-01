# L3: Lower typed catalog reads to the same immutable filters used by direct queries.
# Effects: Resolve local identities only. Display labels are never parsed as commands.
from ..data import character_identity, normalize
from ..domain.bounds import Bounds
from ..domain.card_query import CardFilters, CardRequest
from ..query.card_catalog import card_entity_filters, card_tag_id
from ..query.song_parameters import LevelCondition, SongFilter
from ..structured_query import QuerySpec, matching_skills


CARD_FIELDS = {"colors": "type", "rarities": "rarity", "live_categories": "live",
               "gekisou_categories": "gekisou", "tags": "tags",
               "characters": "character", "bands": "band"}
CARD_FILTER_KEYS = ("rarity", *CARD_FIELDS)
OPERATORS = {"gte": ">=", "gt": ">", "lte": "<=", "lt": "<", "eq": "="}


def card_filters(args, repository, *, support, subject=None):
    """Resolve one name at a time. The query string cannot supply filter syntax."""
    values = {}
    if subject:
        if subject.kind in ("character", "band"):
            values[subject.kind] = [str(subject.value)]
        elif subject.kind == ("support_card" if support else "card"):
            values["title_ids"] = [int(subject.value)]
        else:
            raise ValueError("query")
    for field, key in CARD_FIELDS.items():
        items = args.get(field)
        if not items:
            continue
        if key in ("character", "band"):
            for name in items:
                resolved = card_entity_filters(name, repository, support=support, dimension=key)
                values.setdefault(key, []).extend(getattr(resolved, key))
        elif key == "tags":
            values[key] = [card_tag_id(value, repository, allow_id=True) for value in items]
        else:
            values[key] = items
    if args.get("rarity") is not None:
        if "rarity" in values:
            raise ValueError("rarity")
        values["rarity"] = [args["rarity"]]
    return CardFilters(**{k: tuple(dict.fromkeys(v)) for k, v in values.items()})


def card_conditions(filters):
    """Compare user-selected values independently of spelling and OR-set order."""
    result = {}
    for key, values in filters.conditions():
        if key == "character":
            values = tuple(normalize(character_identity(name)) for name in values)
        elif key == "band":
            values = tuple(normalize(name) for name in values)
        result[key] = frozenset(values)
    return result


def card_spec(args, repository, intent, filters, *, subject, page, requested=None):
    support = intent == "support_card"
    skill = args.get("skill_query", "").strip()
    kind = args.get("skill_kind", "")
    simple = QuerySpec(intent, subject, page=page, rarity=args.get("rarity"),
                       skill_query=skill, skill_kind=kind,
                       display_name=str(subject.value) if subject else "")
    if not any(args.get(field) for field in CARD_FIELDS):
        return simple
    # Reduce text and kind together, on the same skill of the same card.
    matches = None
    if skill or kind:
        matches = tuple(card.id for card in repository.cards if matching_skills(card, simple))
    label = requested.query if requested is not None else " ".join(
        f"{key}={'/'.join(map(str, values))}" for key, values in filters.conditions())
    request = CardRequest(support, page=page, query=label, filters=filters, matched_title_ids=matches)
    return QuerySpec(intent, page=page, card_request=request)


def song_filter(args, subject):
    operator = args.get("level_operator", "")
    level = args.get("level")
    difficulty = args.get("difficulty")
    levels = ()
    if difficulty or operator:
        bounds = (Bounds(level if operator in ("eq", "gte", "gt") else None,
                         level if operator in ("eq", "lte", "lt") else None,
                         operator == "gt", operator == "lt") if operator else None)
        levels = (LevelCondition((difficulty,) if difficulty else (), bounds),)
    return SongFilter(colors=tuple(args.get("colors", ())), mode=args.get("mission_mode", ""),
                      missions=tuple(args.get("missions", ())), levels=levels,
                      ids=(int(subject.value),) if subject and subject.kind == "song" else (),
                      bands=(str(subject.value),) if subject and subject.kind == "band" else ())
