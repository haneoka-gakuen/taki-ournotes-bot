"""Select a follow-up menu from the complete, admitted batch."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ToolRetentionPlan:
    retained_names: tuple[str, ...]
    force_final: bool
    focus_knowledge: bool
    reason: str
    next_bound: int
    next_limit: int
    tools_before: int
    next_menu: tuple[str, ...]

    @property
    def tools_after(self) -> int:
        return len(self.next_menu)


_AUXILIARY = ('activity_schedule', 'field_query', 'event_cutoff', 'chart_get',
              'song_search', 'member_card_search', 'support_card_search', 'song_metrics')
_GUIDE = ('guide_search', 'guide_read')
_KNOWLEDGE = ('knowledge_search', 'knowledge_read')
_SITE = ('site_search', 'site_read')
_RESEARCH = _GUIDE + _KNOWLEDGE + _SITE


def _followups(registry, succeeded, has_story_handles, has_card_and_knowledge):
    if has_story_handles and succeeded.intersection(('story_search', 'story_read')) and 'story_read' in registry:
        yield ('story_search', 'story_read')
        yield ('story_read',)

    if not any(name in registry or name in succeeded for name in (*_RESEARCH, 'read_entity_fields')):
        return
    yield (*_RESEARCH, 'calculate')
    guide = bool(succeeded.intersection(_GUIDE))
    knowledge = bool(succeeded.intersection(_KNOWLEDGE))
    site = bool(succeeded.intersection(_SITE))
    compact = ('guide_read',) if guide else ()
    if knowledge:
        compact += _KNOWLEDGE
    if site or 'site_search' in registry or 'site_read' in registry:
        compact += _SITE
    yield (*compact, 'calculate')

    # A card and its rule can already support a calculation without another read.
    if has_card_and_knowledge:
        yield (*_KNOWLEDGE, 'read_entity_fields', 'site_read', 'calculate')
        yield ('calculate',)
    if site or not (guide or knowledge):
        yield (*_SITE, 'calculate')
        yield _SITE
    if guide:
        yield ('guide_read', 'knowledge_search', 'calculate')
        yield ('guide_read',)
    if knowledge:
        yield _KNOWLEDGE
        yield ('knowledge_read',)
        yield ('knowledge_search',)
    if not site and (guide or knowledge):
        yield _SITE
    yield ('site_read',)
    yield ('site_search',)


def plan_next_tools(registry, measure, *, next_limit, succeeded_tools, had_knowledge_context,
                    has_story_handles, has_card_and_knowledge, next_lookup, explicit_text,
                    staged, activity_closing, already_force_final) -> ToolRetentionPlan:
    """Measure candidate menus against the same transcript, without editing the registry."""
    original = tuple(registry)

    def size(names):
        return measure([registry[name].wire() for name in names])

    def plan(names, reason, bound, *, final=False, focus=False, menu=None):
        return ToolRetentionPlan(names, final, focus, reason, bound, next_limit,
                                 len(original), names if menu is None else menu)

    if already_force_final:
        return plan(original, 'already_force_final', size(()), final=True)
    if activity_closing:
        return plan((), 'activity_closing', size(()), final=True)
    if next_lookup:
        bound = size((next_lookup,))
        if bound > next_limit:
            return plan((), 'next_lookup_input_budget', bound, final=True)
        return plan(original, 'all_fit', bound)

    bound = size(original)
    if bound <= next_limit:
        return plan(original, 'all_fit', bound)
    if had_knowledge_context and 'knowledge_search' in registry:
        menu = ('knowledge_search',)
        bound = size(menu)
        if bound > next_limit:
            return plan((), 'next_lookup_input_budget', bound, final=True)
        # Restrict just the confirmation step. Subsequent reads can use the original menu.
        return plan(original, 'focus_knowledge', bound, focus=True, menu=menu)
    if staged:
        return plan((), 'staged_input_budget', bound, final=True)

    remaining = original
    seen = {original}
    for drop in _AUXILIARY:
        if drop not in registry or drop in succeeded_tools:
            continue
        remaining = tuple(name for name in remaining if name != drop)
        if not remaining:
            break
        seen.add(remaining)
        bound = size(remaining)
        if bound <= next_limit:
            return plan(remaining, 'auxiliary_trimmed', bound)

    if explicit_text:
        for candidate in _followups(registry, succeeded_tools, has_story_handles, has_card_and_knowledge):
            names = tuple(name for name in candidate if name in registry)
            if not names or names in seen:
                continue
            seen.add(names)
            bound = size(names)
            if bound <= next_limit:
                return plan(names, 'core_subset_retained', bound)
    return plan((), 'next_tools_input_budget', bound, final=True)
