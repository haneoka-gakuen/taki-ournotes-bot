# L3: Backend-owned refresh, traits and optional history sampling; no platform connection.
import asyncio
import logging
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from ..config import read_flag
from ..domain.query_cancellation import thread_cancel_event
from ..sources.haneoka.authorized_assets import prefetch
from ..sources.cutoff_sampler import HistorySampler
from .point_sampling import configure_point_sampler

logger = logging.getLogger(__name__)


class _CatalogWatch:
    """Wake the existing catalog loop, never run a second publisher."""

    interval = 60
    retry_interval = 120

    def __init__(self, repository):
        self.repository = repository
        self.loop = asyncio.get_running_loop()
        self.wake = asyncio.Event()
        self.retry_at = 0
        self.deferred = False
        self.expected = ()

    def differs(self, identities):
        saved = self.repository.capture_catalog().source_snapshot or {}
        published = saved.get('identities', {})
        return any(published.get(item['server'], {}).get(key) != item[key]
                   for item in identities for key in ('releaseId', 'sourceId'))

    def hint(self, identity):
        # Arena callers may run on query threads and hold an older snapshot.
        if self.differs((identity,)) and not self.wake.is_set():
            try:
                self.loop.call_soon_threadsafe(self.wake.set)
            except RuntimeError:
                if not self.loop.is_closed():
                    raise

    def changed(self):
        if self.repository.capture_catalog().cache_state == 'unsaved':
            return True
        identities = self.repository.public_queries.catalog_releases()
        if self.differs(identities.values()):
            self.expected = tuple(identities.values())
            return True
        return False

    def refresh(self, function):
        if self.repository.capture_catalog().cache_state == 'unsaved':
            self.deferred = True
        try:
            result = function()
        except Exception:
            self.refreshed({'code': 'error'})
            raise
        self.refreshed(result)
        return result

    def refreshed(self, result):
        code = result['code']
        expected, self.expected = self.expected, ()
        if code in ('fresh', 'cached'):
            self.deferred = False
            if expected and self.differs(expected):
                self.retry_at = time.monotonic() + self.interval
            return
        delay = self.repository.public_queries.release_delay()
        if delay or code in ('unsaved', 'rate_limited'):
            self.deferred = True
        self.retry_at = time.monotonic() + (delay or result.get('retry_after', self.retry_interval))

    async def wait(self, delay, owner):
        due = time.monotonic() + delay
        poll = time.monotonic() + self.interval
        while True:
            now = time.monotonic()
            if now >= due:
                return
            if now < self.retry_at:
                await asyncio.sleep(min(due, self.retry_at) - now)
                continue
            if self.deferred:
                return
            if now < poll:
                try:
                    await asyncio.wait_for(self.wake.wait(), min(poll, due) - now)
                except asyncio.TimeoutError:
                    pass
            hinted = self.wake.is_set()
            self.wake.clear()
            if time.monotonic() >= due:
                return
            try:
                changed = await finish_thread(owner.execute, self.changed, 'check_catalog_release',
                                              executor=owner._catalog_pool)
            except Exception as exc:
                # Don't let repeated queries defeat the source's retry window.
                self.retry_at = time.monotonic() + max(60, getattr(exc, 'retry_after', None) or 0)
                logger.warning('Catalog release check failed type=%s', type(exc).__name__)
                continue
            if changed:
                return
            poll = time.monotonic() + self.interval
            if hinted:
                self.retry_at = time.monotonic() + 10


def _practice_priority():
    # Linux schedules native threads independently. Do not change the host
    # process priority on platforms that lack this distinction.
    import os
    import sys
    if sys.platform == 'linux':
        try:
            tid = threading.get_native_id()
            os.setpriority(os.PRIO_PROCESS, tid, max(10, os.getpriority(os.PRIO_PROCESS, tid)))
        except OSError:
            pass


async def drain_task(task, *, on_cancel=None):
    """Keep ownership until task settles, then propagate the caller's cancellation."""
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.done() and task.cancelled():
                raise
            if not cancelled and on_cancel is not None:
                on_cancel()
            cancelled = True
        except BaseException:
            if cancelled:
                raise asyncio.CancelledError() from None
            raise
    if cancelled:
        raise asyncio.CancelledError()
    return result


async def run_reads(coros, stopped):
    """Fail the batch on a host error, after every owned read has stopped."""
    tasks = [asyncio.create_task(coro) for coro in coros]
    # The model scheduler shields its worker to retain late billing. A revoked
    # delivery still needs to interrupt the worker's outstanding tool reads.
    async def interrupt():
        await stopped.wait()
        for task in tasks:
            task.cancel()

    watcher = asyncio.create_task(interrupt())
    try:
        await asyncio.gather(*tasks)
    finally:
        watcher.cancel()
        for task in tasks:
            task.cancel()
        await drain_task(asyncio.gather(watcher, *tasks, return_exceptions=True))


async def finish_thread(function, *args, executor=None):
    # The awaiting owner stays registered even after repeated cancellation.
    stop = threading.Event()
    token = thread_cancel_event.set(stop)
    try:
        if executor is None:
            task = asyncio.create_task(asyncio.to_thread(function, *args))
        else:
            task = asyncio.get_running_loop().run_in_executor(
                executor, copy_context().run, function, *args)
    finally:
        thread_cancel_event.reset(token)
    return await drain_task(task, on_cancel=stop.set)


class RuntimeTasks:
    def __init__(self, repository, settings, knowledge=None, infographic=None, *, refresh_catalog_on_start=False,
                 arena_sampler=None):
        self.repository = repository
        self.arena_sampler = arena_sampler
        self.point_sampler = configure_point_sampler(repository, settings)
        self.knowledge = knowledge
        self.infographic = infographic
        self._infographic_pool = (ThreadPoolExecutor(max_workers=1, thread_name_prefix='taki-infographic')
                                  if infographic is not None else None)
        self.refresh_catalog_on_start = refresh_catalog_on_start
        # Large Haneoka rebuilds must reuse the same worker's allocator arenas.
        self._catalog_pool = (ThreadPoolExecutor(max_workers=1, thread_name_prefix='taki-catalog')
                              if getattr(repository, 'data_source', None) == 'haneoka' else None)
        self._practice_pool = None
        if (self._catalog_pool and callable(getattr(repository, 'practice_publication', None))
                and getattr(settings, 'chart_source', None) == 'haneoka'
                and read_flag('OURNOTES_SONG_PRACTICE', True)
                and read_flag('OURNOTES_PRACTICE_REFRESH', True)):
            from .song_practice_index import PracticeRefresh
            self.practice = PracticeRefresh(repository)
            self._practice_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='taki-practice',
                                                      initializer=_practice_priority)
        self.tasks = []
        self.named_tasks = {}
        self.closing = False
        self.resource_locks = {}
        self.observations = {}
        self.observation_lock = threading.Lock()
        self.sampler = (HistorySampler(repository.event_cutoffs, servers=settings.cutoff_sampling_servers,
                                      interval=settings.cutoff_sampling_interval)
                        if settings.cutoff_sampling_enabled else None)
        repository.cutoff_sampler = self.sampler

    def execute(self, function, name=None):
        name=name or function.__name__
        with self.resource_locks.setdefault(name,threading.Lock()):
            with self.observation_lock:
                previous=self.observations.get(name,{})
                self.observations[name]={**previous,'last_attempt_at':time.time(),'running':True}
            try:
                result=function()
                code=result.get('code') if isinstance(result,dict) else None
                success=code in (None,'fresh','cached','synchronized','upstream_unchanged','ready','empty')
                with self.observation_lock:
                    current=self.observations[name]
                    if name in ('sample_arena', 'sample_points'):
                        current['last_result'] = result
                    if name == 'refresh_practice' and code == 'superseded':
                        success = True
                    if name == 'refresh_practice' and 'server' in result:
                        current['last_result'] = result
                        current['coverage'] = {f'{server}/{diff}': list(counts)
                                               for (server, diff), counts in self.practice.coverage.items()}
                        if result['attempts'] and result['code'] == 'partial' and not result['missing']:
                            success = True
                    current.update(running=False,last_finished_at=time.time(),last_error_code=None if success else code,
                        consecutive_failures=0 if success else current.get('consecutive_failures',0)+1)
                    if success:current['last_successful_at']=time.time()
                return result
            except Exception as exc:
                with self.observation_lock:
                    current=self.observations[name]
                    current.update(running=False,last_finished_at=time.time(),last_error_code=type(exc).__name__,
                        consecutive_failures=current.get('consecutive_failures',0)+1)
                raise

    async def loop(self, function, interval, aligned=False, *, immediate=False, fixed_rate=False):
        name=function.__name__
        start = time.monotonic() if fixed_rate else None
        watch = None
        public = getattr(self.repository, 'public_queries', None)
        if (function == self.refresh_catalog and self._catalog_pool is not None
                and callable(getattr(public, 'catalog_releases', None))):
            watch = _CatalogWatch(self.repository)
            public.on_arena_release = watch.hint
        try:
            while True:
                delay=interval-time.time()%interval if aligned and not immediate else 0
                if fixed_rate and not immediate:
                    delay = interval - (time.monotonic() - start) % interval
                immediate=False
                with self.observation_lock:
                    self.observations.setdefault(name,{})['next_run_at']=time.time()+delay
                if delay and watch:
                    await watch.wait(delay, self)
                elif delay:
                    await asyncio.sleep(delay)
                try:
                    if function == self.refresh_catalog and self._catalog_pool is not None:
                        refresh = (lambda: watch.refresh(function)) if watch else function
                        await finish_thread(self.execute, refresh, name, executor=self._catalog_pool)
                    elif function == self.refresh_practice:
                        await finish_thread(self.execute, function, executor=self._practice_pool)
                    elif function == self.refresh_activity_infographic:
                        # Reuse one allocator arena for the large background canvases.
                        await finish_thread(self.execute, function, executor=self._infographic_pool)
                    else:
                        await finish_thread(lambda:self.execute(function))
                except Exception as exc:
                    logger.error('Background refresh failed type=%s',type(exc).__name__)
                if not aligned and not fixed_rate:
                    with self.observation_lock:
                        self.observations[name]['next_run_at']=time.time()+interval
                    await asyncio.sleep(interval)
        finally:
            if watch and public.on_arena_release == watch.hint:
                public.on_arena_release = None
            with self.observation_lock:
                self.observations.setdefault(name,{}).update(running=False,next_run_at=None)

    def synchronize_catalog(self,force,expected):
        def sync():
            report = self.repository.synchronize_catalog(force, expected)
            if report and report["code"] not in ("refresh_failed_cached", "snapshot_changed", "no_available_data"):
                prefetch(self.repository)
            return report
        if self._catalog_pool is None:
            return self.execute(sync, 'refresh_catalog')
        # The console invokes this synchronous entry on its own operation worker.
        return self._catalog_pool.submit(copy_context().run, self.execute, sync, 'refresh_catalog').result()

    def observation_snapshot(self):
        with self.observation_lock:
            result = {key: dict(value) for key,value in self.observations.items()}
        return {'refreshes': result, 'observation_scope':'current_process','tasks':{name:{'alive':not task.done()} for name,task in self.named_tasks.items()},'sampling': {'enabled': self.sampler is not None,
            'state': self.sampler.last_state if self.sampler else None,
            'servers': list(self.sampler.servers) if self.sampler else None,
            'interval_seconds': self.sampler.interval if self.sampler else None,
            'observation':self.sampler.observation_snapshot() if self.sampler else None}}

    def refresh_catalog(self):
        if self._catalog_pool is not None:
            public = getattr(self.repository, 'public_queries', None)
            if public is not None and (retry := public.release_delay()):
                return {'code': 'rate_limited', 'retry_after': retry}
            self.repository.refresh(scheduled=True)
        else:
            self.repository.refresh()
        prefetch(self.repository)
        snapshot = self.repository.capture_catalog()
        log = logger.info if snapshot.cache_state in ('fresh','cached') else logger.warning
        log('Catalog refresh state=%s songs=%d jp_release=%s intl_release=%s saved_at=%s',
            snapshot.cache_state, len(snapshot.songs), snapshot.metadata.get('data_version'),
            snapshot.metadata.get('text_version'), snapshot.last_successful_sync_at)
        return {'code':snapshot.cache_state}

    def refresh_practice(self):
        def available():
            refresh = self.resource_locks.get('refresh_catalog')
            return not self.closing and not (refresh and refresh.locked())
        return self.practice.advance(time.monotonic(), available=available)

    def refresh_song_rates(self):
        publication = self.repository.practice_publication()
        if publication is None:
            return {'code': 'empty'}
        complete = True
        for server, identity in publication.snapshot['identities'].items():
            if self.closing or self.repository.practice_publication() is not publication:
                return {'code': 'snapshot_changed'}
            songs = publication.snapshot['documents'][server]['songs']
            if not self.repository.song_metrics.warm_rates(identity, songs):
                complete = False
        return {'code': 'ready' if complete else 'partial'}

    def watch_knowledge(self):
        return self.knowledge.watch()

    def refresh_knowledge(self):
        return self.knowledge.refresh()

    def refresh_activity_infographic(self, *, rebuild=False):
        if rebuild:
            return self.execute(lambda: self.infographic.refresh_all(rebuild=True), 'refresh_activity_infographic')
        return self.infographic.refresh_all()

    def start(self):
        return self.recover()

    def recover(self):
        if self.closing:raise RuntimeError('runtime_closing')
        restored,unchanged=[],[]
        definitions={'catalog':(self.refresh_catalog,1800,True),'traits':(self.repository.refresh_song_traits,300,False)}
        if (self._catalog_pool and callable(getattr(self.repository, 'practice_publication', None))
                and callable(getattr(getattr(self.repository, 'song_metrics', None), 'warm_rates', None))
                and read_flag('OURNOTES_SONG_SELECTION', True)):
            definitions['song_rates'] = (self.refresh_song_rates, 60, False)
        if self._practice_pool is not None:
            definitions['song_practice'] = (self.refresh_practice, 5, False)
        if self.arena_sampler is not None:
            definitions['arena_sampling'] = (self.arena_sampler.sample_arena, self.arena_sampler.interval, False)
        if self.point_sampler is not None:
            definitions['point_sampling'] = (self.point_sampler.sample_points, self.point_sampler.interval, False)
        if self.infographic is not None:
            definitions['activity_infographic'] = (self.refresh_activity_infographic, 60, False)
        if self.knowledge is not None:
            definitions.update(knowledge_watch=(self.watch_knowledge, 1, False),
                               knowledge_refresh=(self.refresh_knowledge, 30, False))
        for name,(function,interval,aligned) in definitions.items():
            old=self.named_tasks.get(name)
            if old is not None and not old.done():
                unchanged.append(name);continue
            if old is not None and not old.cancelled():old.exception()
            fixed = name in ('arena_sampling', 'point_sampling')
            self.named_tasks[name]=asyncio.create_task(self.loop(function,interval,aligned,
                immediate=fixed or name=='catalog' and self.refresh_catalog_on_start,
                fixed_rate=fixed));restored.append(name)
        if self.sampler:
            old=self.named_tasks.get('sampling')
            if old is None or old.done():
                self.named_tasks['sampling']=self.sampler.start();restored.append('sampling')
            else:unchanged.append('sampling')
        self.tasks=list(self.named_tasks.values())
        return {'code':'background_tasks_checked','restored':restored,'unchanged':unchanged,'sampling_enabled':self.sampler is not None}

    def request_stop(self):
        self.closing=True
        if self.sampler:
            self.sampler.stop()
        for task in self.tasks:
            task.cancel()

    async def close(self):
        self.request_stop()
        try:
            await drain_task(asyncio.gather(*self.tasks, return_exceptions=True))
        finally:
            self.tasks.clear()
            self.named_tasks.clear()
            if self._catalog_pool is not None:
                # Operations.quiesce owns any in-flight manual sync. Keep the event loop free.
                self._catalog_pool.shutdown(wait=False)
            if self._practice_pool is not None:
                self._practice_pool.shutdown(wait=False)
            if self._infographic_pool is not None:
                self._infographic_pool.shutdown(wait=False)
