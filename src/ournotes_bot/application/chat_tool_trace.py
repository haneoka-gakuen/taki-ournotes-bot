# L3: Per-call measurements for retained ChatStore tool events.
# No tool arguments, response bodies, provider IDs or conversation IDs.
from dataclasses import dataclass, field
import time


@dataclass
class ToolTrace:
    """Snapshot the menu at dispatch. Later menu trimming only affects the next round."""

    name: str
    offered: bool
    ordinal: int
    scope: str
    queued: float = field(default_factory=lambda: time.monotonic())
    started: float | None = None
    ended: float | None = None
    reason: str = ''
    coverage: list = field(default_factory=list)

    def metrics(self, results):
        for result in results:
            meta = result.meta
            if meta.source is None:
                continue
            self.coverage.append(dict(server=meta.source.server, release=meta.source.release_id,
                                      matched=meta.coverage.eligible, complete=meta.coverage.complete,
                                      unknown=meta.coverage.unknown, shown=len(meta.rows),
                                      more=bool(meta.rows) and meta.coverage.eligible > len(meta.rows)))

    def reject(self, reason):
        """A dispatch check failed before the requested tool ran."""
        self.reason = reason
        self.started = None

    def execution_status(self, original):
        return original['status'] if self.started is not None else 'skipped'

    def event(self, original, projected):
        """Describe the transcript row, not an assertion of successful model delivery."""
        data = original.get('data')
        provenance = data if isinstance(data, dict) else {}
        source = {k: provenance[k] for k in ('source', 'server', 'release', 'text_release',
                                             'observed_at', 'source_revision') if k in provenance}
        now = time.monotonic()
        started = self.started if self.started is not None else (self.ended if self.ended is not None else now)
        ended = self.ended if self.ended is not None else now
        row = dict(name=self.name, offered=self.offered, ordinal=self.ordinal, scope=self.scope,
                   execution_status=self.execution_status(original),
                   status=projected['status'], source=source,
                   elapsed_ms=round((now-self.queued)*1000), queue_ms=round((started-self.queued)*1000),
                   execution_ms=round((ended-started)*1000), merge_ms=round((now-ended)*1000))
        if self.reason:
            row['execution_reason'] = self.reason
        if projected.get('reason') == 'tool_result_input_budget':
            row['transcript'] = 'tool_result_input_budget'
        elif projected['status'] == 'already_visible':
            row['transcript'] = 'already_visible'
        else:
            row['transcript'] = 'included'
        if self.coverage:
            row['coverage'] = self.coverage
        if self.name == 'site_search' and provenance.get('kind') == 'candidates':
            # total_in_snapshot counts keyword matches, not the full catalog.
            row['page'] = {k: provenance[k] for k in ('total_in_snapshot', 'page', 'more',
                                                     'excluded_without_verified_debut')
                           if type(provenance.get(k)) in (int, bool)}
            row['page']['shown'] = len(provenance.get('items', ()))
            if provenance.get('match_mode') in ('listing', 'id_exact', 'entity_exact', 'band_exact',
                                                'active_listing', 'recent_listing', 'substring',
                                                'token_all', 'token_ranked'):
                row['page']['match_mode'] = provenance['match_mode']
            if provenance.get('ordered_by') == 'available_at_desc':
                row['page']['ordered_by'] = 'available_at_desc'
        return row
