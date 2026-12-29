"""Prepare a tool batch and dispatch only the reads admitted by its caller."""

from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass

from ..domain.model_calls import ModelError, require


@dataclass(frozen=True, slots=True)
class ReadHooks:
    """Operations bound to the current request, never the backend or its ledger."""

    execute: Callable[[int, tuple, dict], Awaitable[tuple[dict, tuple]]]
    check: Callable[[tuple], None]
    run_reads: Callable[[list[Coroutine]], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ToolWindow:
    remaining: int
    deadline: float
    closing: bool
    model_limit: bool
    reserve_chapter: bool

    def allocate(self, calls, trace_call, take_tool):
        """Reserve in request order. Even refused calls retain their trace slot."""
        slots = []
        traces = []
        used = 0
        for index, call in enumerate(calls):
            trace = trace_call(index, call)
            traces.append(trace)
            if self.closing:
                trace.reason = 'closing'
            elif used >= self.remaining:
                trace.reason = 'tool_call_limit'
            elif trace.queued >= self.deadline:
                trace.reason = 'tool_deadline'
            elif self.model_limit:
                trace.reason = 'model_call_limit'
            elif take_tool is not None and not take_tool():
                trace.reason = 'proactive_limit'
            if trace.reason:
                slots.append(('exhausted', None))
            elif self.reserve_chapter and call.name == 'story_search' and used + 2 > self.remaining:
                trace.reason = 'chapter_read_requires_slot'
                slots.append(('chapter_slot', None))
            else:
                used += 1
                slots.append(('run', call))
        return slots, traces, used


def assistant_tool_batch(result, seen, output_ids):
    """Validate replays and prepare one transcript message without dispatching tools."""
    calls = []
    batch_seen = {}
    for call in result.tool_calls:
        signature = (call.name, call.arguments)
        require(call.id not in seen or seen[call.id][0] == signature, 'tool_call_conflict')
        require(call.id not in batch_seen or batch_seen[call.id] == signature, 'tool_call_conflict')
        if call.id not in seen and call.id not in batch_seen:
            batch_seen[call.id] = signature
            calls.append(call)

    # Encrypted provider items belong only to this transcript, never to ChatStore.
    items = result.output_items or (result.tool_calls[0].response_items if len(result.tool_calls) == 1 else ())
    if items:
        output_ids = dict(output_ids)
        fresh = []
        for item in items:
            item_id = item.get('id')
            if item_id and item_id in output_ids:
                require(output_ids[item_id] == item, 'model_protocol_error')
                continue
            if item_id:
                output_ids[item_id] = item
            if item.get('type') != 'function_call' or item.get('call_id') not in seen:
                fresh.append(item)
        items = tuple(fresh)
    message = {
        'role': 'assistant', 'content': None, 'response_items': items, 'reasoning_content': result.reasoning_content,
        'tool_calls': [{'id': call.id, 'type': 'function', 'function': {'name': call.name, 'arguments': call.arguments}}
                       for call in calls],
    }
    return calls, message, output_ids


_PARALLEL_READS = frozenset((
    'calculate', 'knowledge_search', 'knowledge_read', 'site_search', 'site_read',
    'story_search', 'story_read', 'read_entity_fields', 'song_analysis', 'activity_schedule', 'web_search',
))


@dataclass(frozen=True, slots=True)
class _ReadGroups:
    independent: tuple[int, ...]
    site: tuple[int, ...]
    web: tuple[int, ...]
    story: tuple[int, ...]
    knowledge: tuple[int, ...]

    async def dispatch(self, calls, leases, options, hooks: ReadHooks):
        """Run admitted reads, retaining per-call lease additions for ordered delivery."""
        results = {}
        # A handle is usable only after the model saw its result. Fact windows
        # are shared, so repeated fact reads stay in their original serial group.
        story_handles = options['story_handles']
        issued_handles = dict(story_handles)
        pending_handles = {}

        async def run_one(index):
            hooks.check(leases)
            kwargs = options
            if calls[index].name in ('story_read','story_search'):
                kwargs = dict(options, story_handles=dict(issued_handles))
            output, current = await hooks.execute(index, leases, kwargs)
            hooks.check(current)
            if kwargs is not options:
                pending_handles[index] = {key: value for key, value in kwargs['story_handles'].items()
                                          if key not in issued_handles}
            results[index] = (output, tuple(item for item in current if item not in leases))

        async def run_serial(indices):
            for index in indices:
                await run_one(index)

        coros = [run_one(index) for index in self.independent]
        for indices in (self.site, self.web, self.story, self.knowledge):
            if indices:
                coros.append(run_serial(indices))
        await hooks.run_reads(coros)
        # A failed, cancelled or revoked batch must not publish any new handles.
        for index in sorted(pending_handles):
            for key, value in pending_handles[index].items():
                story_handles.setdefault(key, value)
        return results


def parallel_read_groups(slots, registry, *, proactive_evidence, story_fact, validate):
    """Group only admitted reads. A disabled or stateful call keeps the entire batch sequential."""
    if proactive_evidence or len(slots) < 2:
        return None
    independent, site, web, story, knowledge = [], [], [], [], []
    count = 0
    for index, (kind, call) in enumerate(slots):
        if kind != 'run':
            continue
        name = call.name
        if name not in _PARALLEL_READS or name not in registry:
            return None
        count += 1
        if name in ('site_search', 'site_read'):
            site.append(index)
        elif name == 'web_search':
            web.append(index)
        elif name in ('knowledge_search', 'knowledge_read'):
            knowledge.append(index)
        elif story_fact and name == 'story_read':
            story.append(index)
        else:
            independent.append(index)
    if count < 2:
        return None
    # A malformed call must get its own recoverable result and host check before
    # a later sibling can start a potentially billable operation.
    for kind, call in slots:
        if kind == 'run':
            try:
                validate(call, registry)
            except ModelError as exc:
                if str(exc) in ('tool_unregistered', 'tool_arguments_invalid'):
                    return None
                raise
    return _ReadGroups(tuple(independent), tuple(site), tuple(web), tuple(story), tuple(knowledge))
