"""Choose the next chat action from the authorized menu and the current turn budget."""

from dataclasses import dataclass

from ..domain.chat import TurnBudget


@dataclass(frozen=True, slots=True)
class RoundState:
    budget: TurnBudget
    index: int
    attempts: int
    operations: int
    staged: bool

    @property
    def closing_calls(self):
        # Staged replies still need both a participation decision and a generation.
        return self.attempts >= self.budget.model_calls - (2 if self.staged else 1)

    def must_close(self, forced, deadline, clock):
        return (forced or self.attempts >= self.budget.model_calls - 1
                or self.index == self.budget.model_calls - 1
                or self.operations >= self.budget.tool_calls or clock() >= deadline
                or self.closing_calls)

    def closing_reason(self, timed_out):
        if timed_out:
            return 'closing_time'
        if self.operations >= self.budget.tool_calls:
            return 'closing_tools'
        if self.closing_calls:
            return 'closing_calls'
        return None

    def plan(self, final, *, lookup, next_lookup, web_only, web_rounds):
        no_more_web = web_rounds >= self.budget.web_rounds or self.attempts + 3 > self.budget.model_calls
        if no_more_web and (web_only or next_lookup == 'web_search'
                            or self.index == 0 and lookup == 'web_search'):
            final = True
        # A required initial lookup still controls the no-evidence path on close.
        required = lookup if self.index == 0 else next_lookup if not final else ''
        can_read_chapter = (self.operations + 2 <= self.budget.tool_calls
                            and self.budget.model_calls - self.attempts >= 3)
        return AttemptPlan(final, required, web_only, no_more_web, can_read_chapter)


@dataclass(frozen=True, slots=True)
class AttemptPlan:
    final: bool
    required: str
    web_only: bool
    no_more_web: bool
    can_read_chapter: bool

    def tools(self, registry, *, focus_knowledge, chapter_lookup, proactive_evidence, starter=None):
        """Restrict only the supplied registry. Never grant tools missing from it."""
        active = {self.required: registry[self.required]} if self.required else registry
        if starter is not None and not self.required and not self.final:
            active = {name: registry[name] for name in starter if name in registry}
        if focus_knowledge and not self.required and 'knowledge_search' in registry:
            active = {'knowledge_search': registry['knowledge_search']}
        if self.web_only:
            active = {'web_search': registry['web_search']}
        if self.no_more_web and 'web_search' in active:
            active = {name: tool for name, tool in active.items() if name != 'web_search'}
        if chapter_lookup and 'story_search' in active and not self.can_read_chapter:
            active = {name: tool for name, tool in active.items() if name != 'story_search'}
        if proactive_evidence and not self.required:
            return {}
        return active


def needs_coverage_check(coverage, last_binding, *, has_task, checked, remaining_calls, staged):
    """One reminder for missing reads, only when a final reply can still be funded."""
    shown = last_binding == coverage and all(
        gap == 'knowledge' or gap.endswith('/knowledge')
        for item in coverage['items'] for gap in item['missing'])
    return (has_task and coverage['status'] != 'completed' and not checked and not shown
            and remaining_calls > (2 if staged else 1))


@dataclass(frozen=True, slots=True)
class FollowupMenu:
    """Options after one result exceeds the remaining tool-enabled input budget."""

    tool: str
    status: str
    required: str
    explicit: bool
    staged: bool
    last: bool

    def reduce_menu(self, registry, fits, *, focused, schedule, story_handles, mixed_values, knowledge_task):
        """Return the next menu, one-shot lookup focus, and whether to end retrieval."""
        region = self.tool == 'knowledge_search' and self.status == 'knowledge_context'
        if not self.staged and not self.required and not region:
            for name in (schedule, 'field_query', 'event_cutoff', 'chart_get', 'song_search',
                         'member_card_search', 'support_card_search', 'song_metrics'):
                if name in registry and name != self.tool:
                    registry = {key: tool for key, tool in registry.items() if key != name}
                    if fits(registry):
                        return registry, focused, False
        if region and not self.required and self.tool in registry:
            # Resolving the region still leaves its rules unread. Focus only the next attempt.
            focused = fits({self.tool: registry[self.tool]})
            if focused:
                return registry, True, False
        if (self.explicit and self.tool in ('story_search', 'story_read') and self.status == 'ok'
                and story_handles and 'story_read' in registry):
            for names in (('story_search', 'story_read'), ('story_read',)):
                registry = {key: registry[key] for key in names if key in registry}
                if fits(registry):
                    return registry, focused, False
        if self.last and self.explicit and not (self.staged or self.required or focused):
            if mixed_values and 'calculate' in registry:
                for names in (('knowledge_search', 'knowledge_read', 'read_entity_fields', 'site_read', 'calculate'),
                              ('calculate',)):
                    reduced = {key: registry[key] for key in names if key in registry}
                    if fits(reduced):
                        return reduced, focused, False
            if (self.tool == 'knowledge_search' and self.status == 'ok'
                    and 'research_task' in registry and knowledge_task):
                names = ('research_task', 'knowledge_search', 'knowledge_read')
                reduced = {key: registry[key] for key in names if key in registry}
                if fits(reduced):
                    return reduced, focused, False
        # Earlier siblings cannot decide to close for a later one.
        return registry, focused, self.last
