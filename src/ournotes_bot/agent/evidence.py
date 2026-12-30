"""Project one tool result without publishing unaccepted references to later calls."""

import json
from dataclasses import dataclass

from ..domain.knowledge import KnowledgeScope


@dataclass(frozen=True, slots=True)
class ToolEvidence:
    site_reading: tuple | None
    image_input: dict | None
    scope: KnowledgeScope | None
    context: tuple | None
    proofs: tuple
    key: frozenset | None


def _project_knowledge(name, output, proofs, lease, previous, narrow):
    keys = frozenset((proof.scope, proof.approved_set_revision, chunk.key, chunk.chunk_id, chunk.chunk_sha256)
                     for proof in proofs for chunk in proof.chunks)
    if not keys:
        return output, None
    if name == 'knowledge_search' and lease and isinstance(output.get('data'), str):
        output, keys = narrow(output, lease, previous, keys)
    if keys in previous:
        output = {'status': 'already_visible', 'previous_call': previous[keys],
                  'note': '资料范围、版本和片段均与前次相同。结合已有正文回答，或针对缺项改查。'}
    return output, keys


def project_result(name, output, *, previous, citations, narrow):
    """Consume internal fields before serialization. Only the caller commits a fitted result.

    A missing narrow function disables research deduplication. A missing citation
    table disables numbering, distinct from numbering a first set of references.
    """
    reading = output.pop('_site_reading', None)
    image = output.pop('_image_input', None)
    scope = output.pop('_knowledge_scope', None)
    lease = output.pop('_knowledge_lease', None)
    leases = output.pop('_knowledge_leases', ())
    context = output.pop('_knowledge_context', None)
    proofs = (lease,) if lease else leases
    key = None
    if narrow is not None and proofs:
        output, key = _project_knowledge(name, output, proofs, lease, previous, narrow)
    if citations is not None and output.get('evidence_refs'):
        numbers = {url: index for index, url in enumerate(citations, 1)}
        output = {**output, 'evidence_refs': [
            dict(ref, source_id='W' + str(numbers.setdefault(ref['url'], len(numbers) + 1)))
            for ref in output['evidence_refs']]}
    return output, ToolEvidence(reading, image, scope, context, proofs, key)


def merge_leases(current, additions):
    """Keep execution order, excluding permissions already held before this read."""
    return (*current, *(item for item in additions if item not in current))


TASK_READ_TOOLS = (
    'site_search', 'site_read', 'knowledge_search', 'knowledge_read', 'calculate', 'web_search',
    'catalog_info', 'support_card_search', 'member_card_search', 'song_search', 'chart_get', 'read_entity_fields',
)


@dataclass(frozen=True, slots=True)
class ReadProgress:
    """One visible result may add a reading, reopen a gap, or leave both unchanged."""

    reading: tuple | None = None  # Reference, label and server for the current tool.
    gap: str = ''
    recovered: bool = False


def read_progress(call, output, scope, site_reading):
    """Use the projected status. An oversized result may have been replaced before this point."""
    status = output.get('status')
    if status in ('no_results', 'missing', 'budget_exhausted', 'tool_timeout'):
        return ReadProgress(gap=f'{call.name}:{status}')
    if status not in ('ok', 'partial', 'already_visible'):
        return ReadProgress()
    if call.name in ('knowledge_search', 'knowledge_read'):
        # A search and a document read can recover one another. The task decides which gaps clear.
        ref = str(output.get('document_id') or call.name)
        server = str((scope.server if scope else '') or '')
        return ReadProgress((ref, '', server), recovered=status == 'ok')
    if call.name == 'calculate':
        ref = json.loads(call.arguments).get('description') or 'calc'
        return ReadProgress((ref, 'ok', ''))
    if call.name == 'site_search':
        args = json.loads(call.arguments)
        data = output.get('data') if isinstance(output.get('data'), dict) else {}
        ref = f"{args.get('resource', '')}:{args.get('query', '')}"
        return ReadProgress((ref, '', data.get('server', 'jp')))
    if call.name == 'site_read':
        return ReadProgress(site_reading or None)
    return ReadProgress((status, '', ''))


class BatchKnowledge:
    """Successful reads reusable only inside one admitted, serial knowledge group.

    Keys are exact validated arguments, including server, date, section and offset.
    The host rechecks every lease and the whole approved set before a replay.
    Never index another tool, an incomplete result or a failed lookup.
    """

    def __init__(self):
        self._issued = {}

    def remember(self, call, response):
        if call.name not in ('knowledge_search', 'knowledge_read'):
            return
        output, leases = response
        if output.get('status') != 'ok':
            return
        single = output.get('_knowledge_lease')
        proofs = (single,) if single else output.get('_knowledge_leases', ())
        if not proofs or not all(p.chunks and p in leases for p in proofs):
            return
        version = proofs[0].approved_set_revision
        if version and all(p.approved_set_revision == version for p in proofs):
            self._issued[call.name, call.arguments] = version, output, leases

    def replay(self, call, *, check, revision):
        hit = self._issued.get((call.name, call.arguments))
        if hit is None:
            return None
        version, output, leases = hit
        # Checking refreshes the host's view, including withdrawal and rollback floors.
        check(leases)
        if version != revision():
            return None
        # Projection consumes private keys. Each call needs its own result mapping.
        return dict(output), leases
