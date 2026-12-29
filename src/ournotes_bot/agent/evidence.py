"""Project one tool result without publishing unaccepted references to later calls."""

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
