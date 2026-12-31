"""Bounded, single-use standby slots for a Hermes pilot lane."""

import asyncio
from itertools import count
import logging
from time import monotonic

from .backend_protocol import ProtocolError


logger = logging.getLogger(__name__)


async def drain_standby(*operations):
    """Keep the route paused until every sibling has stopped, even on failure."""
    results = await asyncio.gather(*operations, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result


async def _close(worker):
    await worker.close()


class StandbyLane:
    def __init__(self, prepare, capacity, *, compact=False, close_worker=_close):
        self.prepare = prepare
        self.close_worker = close_worker
        self.capacity = capacity
        self.compact = compact
        self.enabled = False
        self.running = 0
        self.ready = []
        self.initializing = set()
        self.waiting = []
        self.sequence = count()
        self.changed = asyncio.Condition()

    def start(self):
        self.enabled = True
        self.refill()

    def refill(self):
        target = 1 - self.running if self.compact else 2
        while self.enabled and len(self.ready)+len(self.initializing)<target:
            task = asyncio.create_task(self.prewarm())
            self.initializing.add(task)
            task.add_done_callback(self._prepared)

    def _prepared(self, task):
        # Freeze can precede stop by the duration of an active request. A
        # failed cleanup in that window still belongs to the pending drain.
        if task.cancelled() or task.exception() is None:
            self.initializing.discard(task)

    async def prewarm(self):
        if not self.enabled:  # Refill queued before the switch, not yet started.
            return
        try:
            worker = await self.prepare()
        except (OSError, asyncio.TimeoutError):
            if self.enabled:
                logger.warning('Hermes standby initialization failed')
            return
        async with self.changed:
            if self.enabled:
                self.ready.append(worker)
                self.changed.notify_all()
                return
        await self.close_worker(worker)

    async def wait_for_refill(self, ended, deadline):
        """On the single recheck, join only an existing compact prewarm.

        Do not queue behind a live turn, take a model slot, or cancel the
        shared initializer when this candidate is replaced.
        """
        if not self.compact or not self.enabled or self.ready or self.running:
            return
        pending = {task for task in self.initializing if not task.done()}
        remaining = min(8.0, deadline - monotonic())
        if not pending or remaining <= 0:
            return
        stopped = asyncio.create_task(ended.wait())
        try:
            await asyncio.wait(pending | {stopped}, timeout=remaining,
                               return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopped.cancel()
            await asyncio.gather(stopped, return_exceptions=True)

    async def claim(self, deadline, *, priority, wait):
        async with self.changed:
            ticket = (priority, next(self.sequence))
            self.waiting.append(ticket)
            try:
                while self.enabled:
                    if monotonic()>=deadline:
                        break
                    if self.ready and self.running<self.capacity and ticket==min(self.waiting):
                        worker = self.ready.pop(0)
                        if worker.alive:
                            self.running += 1
                            self.refill()
                            return worker
                        await self.close_worker(worker)
                        continue
                    self.refill()
                    if not wait:
                        if (self.compact and self.capacity > 0 and not self.running and not self.ready
                                and any(not task.done() for task in self.initializing)):
                            raise ProtocolError('chat_hermes_refilling', 503)
                        break
                    try:
                        await asyncio.wait_for(self.changed.wait(), deadline-monotonic())
                    except asyncio.TimeoutError:
                        break
                raise ProtocolError('chat_hermes_busy', 503)
            finally:
                self.waiting.remove(ticket)
                self.changed.notify_all()

    async def release(self, worker):
        try:
            await self.close_worker(worker)
        finally:
            async with self.changed:
                self.running -= 1
                if self.enabled:
                    self.refill()
                self.changed.notify_all()

    async def stop(self):
        async with self.changed:
            self.enabled = False
            ready, self.ready = self.ready, []
            self.changed.notify_all()
        pending = tuple(self.initializing)
        try:
            await drain_standby(*(self.close_worker(worker) for worker in ready), *pending)
        finally:
            self.initializing.difference_update(task for task in pending if task.done())
