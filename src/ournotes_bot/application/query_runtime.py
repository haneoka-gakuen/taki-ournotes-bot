# L3: Current-view query and deterministic detail orchestration; no chat runtime.
# Input: Backend-owned work, captured context and query gate.
# Output: PreparedReply; preserves expiry/evidence checks before and after source IO.
# Effects: Bounded source reads/rendering, no model client, knowledge writer or QQ.
import time
from dataclasses import replace

from ..data import DataError
from ..domain.regions import CURRENT_REGION
from ..domain.model_calls import ModelError, require
from .backend_protocol import ProtocolError
from . import replies


def confirmed_page(backend, work):
    snapshot = backend.conversations.snapshots.get(work.anchor.snapshot_id)
    require(snapshot is not None and 0 <= work.anchor.page < len(snapshot.pages), 'context_expired')
    return snapshot.pages[work.anchor.page]


def check_query_work(backend, work, deadline, leases=()):
    require(not backend.recovery_revoked, 'execution_timeout')
    require(work.active and time.monotonic() < deadline, 'execution_timeout')
    require(time.monotonic() < work.content_deadline, 'context_expired')
    if work.anchor:
        require(time.monotonic() < work.anchor.expires and work.anchor.snapshot_id in backend.conversations.snapshots, 'context_expired')
    if work.lease:
        require(backend.contexts.active(work.lease), 'context_expired')
    require(backend.valid_evidence(leases), 'knowledge_revoked')


def query_failure(code):
    text = {'context_expired': '上次话题已过期，请重新说明问题。',
            'knowledge_revoked': '依据资料已变化，这次回答已停止。请重新提问。',
            'source_unavailable': '当前资料核实失败，请稍后重试。',
            'query_busy': '当前查询较多，请稍后重试。',
            'execution_timeout': '这次查询处理超时，请稍后重试。'}
    return replies.PreparedReply(text.get(code, '查询暂时不可用，请稍后重试。'),
                                 business_status=code, parse_origin='policy', processing_route='local')


class QueryRuntime:
    def __init__(self, backend):
        self.backend = backend

    def check(self, work, deadline, leases=()):
        check_query_work(self.backend, work, deadline, leases)

    def evidence(self, work):
        if not work.anchor:
            return ()
        return tuple(confirmed_page(self.backend, work).evidence)

    async def current_repository(self):
        try:
            owner = self.backend.query_repository()
            view = await self.backend.gate.run(owner.current_query_view)
            require(not isinstance(view, replies.PreparedReply), 'query_busy')
            region = CURRENT_REGION.get()
            if region.catalog != 'jp':
                view = await self.backend.gate.run(replies.regional_view, view, region)
                require(not isinstance(view, replies.PreparedReply), 'source_unavailable')
            return view
        except (DataError, OSError, ValueError, KeyError, TypeError):
            raise ModelError('source_unavailable') from None

    async def followup(self, work, context, operation, *, validate=None, failure=query_failure):
        validate = validate or self.check
        try:
            leases = self.evidence(work)
            validate(work, work.content_deadline, leases)
            repository = await self.current_repository()
            validate(work, work.content_deadline, leases)
            reply = await self.backend.gate.prepare_followup(context, operation, repository)
            return replace(reply, evidence=leases) if leases else reply
        except (ModelError, ProtocolError) as exc:
            return failure(exc.code if isinstance(exc, ProtocolError) else str(exc))
