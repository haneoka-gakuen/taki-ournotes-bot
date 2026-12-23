# L3: Bind a public song selection to a delivered conversation and a current catalog.
# Effects: scoped chat records and read-only queries on the existing backend gate.
import json
import re

from ..domain.regions import CURRENT_REGION, REGIONS
from ..domain.query_cancellation import music_deadline
from ..natural_query.native_tools import chat_query_question
from ..query.song_selection import answer_selection, parse_selection, shared_scope_requested
from .replies import PreparedReply


async def run_song_query(runtime, work, deadline, leases, function, args, *, catalog=False, extra=()):
    # The metrics reader independently verifies the selected public server.
    # Only release dates and entity resolution require a full catalog view.
    repository = runtime.backend.query_repository()
    if catalog or getattr(repository, 'data_source', None) != 'haneoka':
        repository = await runtime.current_repository()
    runtime.check(work, deadline, leases)
    token = music_deadline.set(deadline)
    try:
        return await runtime.backend.gate.run(function, args, repository, *extra)
    finally:
        music_deadline.reset(token)


async def song_scope_reply(agent, work, question, history, preview, valid_source, deadline):
    request = work.request
    rows = [json.loads(item['content']) for item in history]
    question = chat_query_question(question)
    prior = agent.tasks.song_selection(request, rows, preview, valid_source,
                                       share=shared_scope_requested(question))
    plan = parse_selection(question, prior[0].selection if prior else None,
                           shared=bool(prior and prior[2]))
    if plan is None:
        return None
    sources = {}
    if plan.continued:
        task, answer, shared = prior
        sources = {**task.source_messages, answer['message_id']: answer['timestamp_ms']}
        if not sources.keys() <= {row['message_id'] for row in rows}:
            return PreparedReply('上次的选曲条件已失效，请再告诉我难度和范围。', business_status='context_expired')
    selected = [(item, row) for item, row in zip(history, rows)
                if row['message_id'] == request.message_id or row['message_id'] in sources]
    if not work.quote_turn_only:
        work.chat_task = agent.tasks.begin(request, valid_source, inherit=False)
        if not plan.issue and not request.policy.haneoka_unpublished:
            work.chat_task.selection = plan
            work.chat_task.source_messages.update(sources)
        agent.audit(agent.store.begin, work, [item for item, _ in selected])
        agent.bind_memory(work, [row for _, row in selected])
    stats = {}
    runtime = agent.runtime
    if plan.clarification():
        text = answer_selection(plan, None, stats)
    else:
        token = CURRENT_REGION.set(REGIONS[plan.region])
        try:
            text = await run_song_query(runtime, work, deadline, (), answer_selection, plan,
                                        catalog=plan.goal == 'latest', extra=(stats,))
            if isinstance(text, PreparedReply):
                return text
        finally:
            CURRENT_REGION.reset(token)
    runtime.check(work, deadline, ())
    status = stats.get('status', 'ok')
    if not work.quote_turn_only:
        event = dict(name='song_selection', goal=plan.goal, status=status, server=plan.server,
                     scope_origin='current' if not plan.continued else 'shared' if prior[2] else 'followup')
        for key in ('visible_count', 'matched_count', 'analyzed_count', 'displayed_count'):
            if type(stats.get(key)) is int:
                event[key] = stats[key]
        if re.fullmatch(r'r-[0-9a-f]{20}', stats.get('release') or ''):
            event['release'] = stats['release']
        agent.audit(agent.store.event, work.delivery, 'selection/1', 'tool', event)
        agent.audit(agent.store.generated, work.delivery, text)
    return PreparedReply(text, parse_origin='policy', processing_route='local',
                         business_status='success' if status in ('ok', 'clarify') else status)
