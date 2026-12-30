"""One opt-in JP PT experiment shared by the backend and QQ entry points."""
import time

from ..config import read_flag
from ..domain.point_lines import active_points
from ..domain.public_queries import PublicQueryError
from ..query.ranking_positions import PT_POSITIONS
from ..sources.arena_store import PAUSE_BYTES, arena_free_bytes
from ..sources.moenotes_events import SourceError
from ..sources.point_experiment import PointExperiment


def configure_point_sampler(repository, settings):
    if (not read_flag('OURNOTES_PT_EXPERIMENT', False)
            or getattr(settings, 'cutoff_source', None) != 'haneoka'):
        return None
    store = PointExperiment(settings.cache_file.with_name('pt-experiment-v1.sqlite3'))
    repository.point_experiment = store
    return PointSampler(repository, store)


class PointSampler:
    interval = 100

    def __init__(self, repository, store):
        self.repository = repository
        self.store = store

    def sample_points(self):
        if arena_free_bytes(self.store.path) < PAUSE_BYTES:
            return dict(code='storage_low')
        self.store.expire()
        deadline = time.monotonic()+25
        try:
            event = self.repository.event_cutoffs.event('jp', deadline)
        except SourceError as exc:
            return dict(code=exc.code)
        if (event.source != 'haneoka' or event.server != 'jp' or event.provider not in (None, 'official')
                or (event.stale and not active_points(event, self.store.clock()))
                or event.point_ranking_enabled is not True
                or event.status != 'nowOn' or event.point_ranking_status != 'collecting'
                or not event.start_ms or not event.end_ms
                or not event.start_ms <= self.store.clock()*1000 < event.end_ms
                or not self.store.bind(event)):
            return dict(code='empty')
        samples = {}
        errors = []
        client = self.repository.public_queries
        fixed = sorted({(p-1)//100*100+1 for p in PT_POSITIONS})
        phase = int((self.store.clock()*1000-event.start_ms)//(self.interval*1000)) % 3
        extra = [p for p in range(1, 1001, 100) if p not in fixed]
        windows = (fixed, extra[:4], extra[4:])[phase]
        pages = []
        for first in windows:
            try:
                page = client.event_point_page(event, first, deadline, background=True)
            except PublicQueryError as exc:
                errors.append(exc.status)
                if exc.status == 'rate_limited':
                    break
                continue
            if first <= 1000:
                pages.append((first, page))
            for entry in page:
                if entry.position in PT_POSITIONS and entry.server_ms < event.end_ms:
                    samples[entry.position] = (entry.observed_ms, entry.value)
        count = self.store.record(event, samples, pages)
        coverage = sum(value is not None for _, value in samples.values())
        complete = (coverage == len(PT_POSITIONS) if not phase else
                    len(pages) == len(windows) and all(p for _, p in pages))
        return dict(code='ready' if complete else 'partial',
                    event=event.event_id, written=count, coverage=coverage, errors=errors)
