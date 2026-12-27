# L3
# Input: Only current, same-row profile references and their public loader.
# Output: Bounded static thumbnails for the two leaderboard renderers.
# Pos: Rendering / optional leaderboard artwork.
# Effects: Limited anonymous reads. Short-lived in-process derivatives only.
"""Share slow profile reads without making the scoreboard wait for every image."""
import asyncio
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from hashlib import sha256
from io import BytesIO
import logging
from threading import Condition, RLock
from time import monotonic

from PIL import Image

from ..domain.query_cancellation import profile_read, thread_cancel_event
from .ranking_html_assets import artwork_time, attach

_CONCURRENCY = 8
_CACHE_SECONDS = 300
_CDN_START_WINDOW = 1.5
_pool = ThreadPoolExecutor(max_workers=_CONCURRENCY, thread_name_prefix="profile")
_lock = RLock()
_pending = {}
_retiring = set()
_queued = OrderedDict()
_workers = 0
_recent = OrderedDict()
_current = ContextVar("ranking_profile_budget", default=None)
_log = logging.getLogger(__name__)


class ProfileBudget:
    def __init__(self):
        self.left = 24
        self.deadline = None
        self.stop = thread_cancel_event.get()

    def remaining(self):
        if self.stop and self.stop.is_set():
            return 0
        if self.deadline is None:
            # artwork_time already reserves two seconds. Reserve another two for large sheets.
            self.deadline = monotonic() + max(0, artwork_time(11) - 2)
        return max(0, self.deadline - monotonic())


@contextmanager
def profile_scope():
    token = _current.set(ProfileBudget())
    try:
        yield
    finally:
        _current.reset(token)


def profile_budget():
    return _current.get() or ProfileBudget()


class _Transfer:
    def __init__(self, key, budget):
        self.key = key
        self.waiters = {budget}
        self.future = Future()
        self.finished = None
        self.http = None

    def register(self, task):
        with _lock:
            if _pending.get(self.key) is not self or not self.wanted():
                raise asyncio.CancelledError
            self.http = task
            task.add_done_callback(self._unregister)

    def _unregister(self, task):
        with _lock:
            if self.http is task:
                self.http = None

    def wanted(self, minimum=0):
        with _lock:
            return any(waiter.remaining() > minimum for waiter in self.waiters)

    def leave(self, budget):
        with _lock:
            self.waiters.discard(budget)
            # Art preparation may outlive a failed download and its queued retry.
            if self.waiters or _pending.get(self.key) is not self:
                return
            del _pending[self.key]
            if _queued.pop(self.key, None) is not None:
                self.future.cancel()
                return
            # The key can be retried immediately. The old worker still counts
            # towards both limits until its own HTTP cleanup has returned.
            _retiring.add(self)
            if self.http is not None:
                self.http.get_loop().call_soon_threadsafe(self.http.cancel)


def _read(load, server, url, compact, transfer):
    try:
        # A queued CDN read can reach the worker just before the sheet closes.
        # A later caller sharing this transfer may still have a full window.
        if server != "jp" and not transfer.wanted(_CDN_START_WINDOW):
            return None
        # Set once at dispatch. Each reply independently bounds its own wait.
        token = profile_read.set(transfer.register)
        try:
            raw = load(server, url, 7.5 if server == "jp" else 9)
        finally:
            profile_read.reset(token)
        if not raw or len(raw) > 4_000_000 or not transfer.wanted():
            return None
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as image:
            if image.width * image.height > 6_000_000 or getattr(image, "is_animated", False):
                return None
            image.thumbnail((306, 172) if compact else (612, 344), Image.Resampling.LANCZOS)
            buffer = BytesIO()
            image.save(buffer, "WEBP", quality=88, method=2)
            return buffer.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        _log.debug("Invalid profile image")
        return None


def _drain():
    # Only eight drainers enter the executor. Keep queued URLs here so that
    # the last waiter can immediately reclaim their slots and references.
    global _workers
    while True:
        with _lock:
            if not _queued:
                _workers -= 1
                return
            key, args = _queued.popitem(last=False)
            transfer = _pending[key]
        error = None
        try:
            data = _read(*args, transfer) if transfer.wanted() else None
        except asyncio.CancelledError:
            data = None
        except Exception as exc:
            error = exc
        with _lock:
            _retiring.discard(transfer)
            if _pending.get(key) is transfer:
                del _pending[key]
            if error is not None:
                transfer.future.set_exception(error)
                continue
            transfer.finished = monotonic()
            if transfer.wanted() and isinstance(key, bytes) and data and len(data) <= 131072:
                _recent[key] = (transfer.finished + _CACHE_SECONDS, data)
                if len(_recent) > 128:
                    _recent.popitem(last=False)
            transfer.future.set_result(data)


def _submit(key, load, server, url, compact, budget, reserved=0):
    global _workers
    with _lock:
        now = monotonic()
        while _recent and next(iter(_recent.values()))[0] <= now:
            _recent.popitem(last=False)
        remaining = budget.remaining()
        if not remaining:
            return None
        if key in _recent:
            return _recent[key][1]
        if key in _pending:
            _pending[key].waiters.add(budget)
            return _pending[key]
        if server != "jp" and remaining <= _CDN_START_WINDOW:
            return None
        if budget.left <= reserved or len(_pending) + len(_retiring) >= 32:
            return None
        budget.left -= 1
        if _workers < _CONCURRENCY:
            _pool.submit(_drain)
            _workers += 1
        task = _Transfer(key, budget)
        _pending[key] = task
        _queued[key] = (load, server, url, compact)
        return task


class _Roster:
    def __init__(self, server, load, compact, budget):
        self.server = server
        self.load = load
        self.compact = compact
        self.budget = budget
        self.groups = {}
        self.ready = {}
        self.active = {}
        self.backups = {}
        self.unresolved = set()
        self.paused = OrderedDict()
        self.done = Condition(_lock)

    def key(self, group, index):
        owner, urls = group
        stamps = self.groups[group]
        if not all(stamps):
            return object()
        identity = (self.server, owner, urls, sorted(stamps), self.compact, index)
        return sha256(repr(identity).encode()).digest()

    def submit(self, group, index):
        if index == 1 and group in self.backups:
            self.ready[group] = self.backups.pop(group)
            return True
        urls = group[1]
        key = self.key(group, index)
        reserved = len(self.unresolved) if index > 1 else 0
        task = _submit(key, self.load, self.server, urls[index], self.compact, self.budget, reserved)
        if isinstance(task, bytes):
            self.ready[group] = task
        elif task is not None:
            if index == 0 and len(urls) > 1:
                backup = _recent.get(self.key(group, 1))
                if backup and backup[0] > self.budget.deadline:
                    # Keep the exact fallback even if the shared cache evicts it.
                    self.backups[group] = backup[1]
                else:
                    self.unresolved.add(group)
            self.active[group] = task
            task.future.add_done_callback(partial(self.finished, group, index))
        return task is not None

    def advance(self, group, start):
        for index in range(start, len(group[1])):
            if not self.budget.remaining() or self.submit(group, index):
                return
        # A later cached or shared page can still win without spending a slot.
        if start > 1 and start < len(group[1]) and 0 < self.budget.left <= len(self.unresolved):
            self.paused[group] = start

    def resume(self):
        while self.paused and self.budget.left > len(self.unresolved) and self.budget.remaining():
            group, index = self.paused.popitem(last=False)
            self.advance(group, index)

    def finished(self, group, index, future):
        with self.done:
            transfer = self.active.get(group)
            if transfer is None or transfer.future is not future:
                return
            del self.active[group]
            self.unresolved.discard(group)
            error = future.exception()
            if error is not None:
                _log.debug("Profile loader failed: %s", type(error).__name__)
            if error is None and future.result() and transfer.finished <= self.budget.deadline:
                self.ready[group] = future.result()
            else:
                self.advance(group, index + 1)
            self.resume()
            if not self.active:
                self.done.notify()

    def prepare(self, prepare_art):
        try:
            with self.done:
                deferred = [group for group in self.groups if not self.submit(group, 0)]
            art = prepare_art()
            with self.done:
                still_full = [group for group in deferred if not self.submit(group, 0)]
                for group in still_full:
                    self.advance(group, 1)
                while self.active and (left := self.budget.remaining()):
                    self.done.wait(timeout=min(left, .1))
                # A first page can miss the deadline before its callback tries page two.
                for group, backup in self.backups.items():
                    self.ready.setdefault(group, backup)
            return art
        finally:
            with self.done:
                while self.active:
                    _, transfer = self.active.popitem()
                    transfer.leave(self.budget)


def roster_profiles(files, server, rows, load, compact, prepare_art, budget=None):
    """Start first pages before deck artwork. Only the caller writes the sheet."""
    if not load:
        return prepare_art(), {}
    budget = budget or profile_budget()
    roster = _Roster(server, load, compact, budget)
    for owner, stamp, urls in rows:
        if owner and urls:
            roster.groups.setdefault((owner, urls), set()).add(stamp)
    art = roster.prepare(prepare_art)
    if budget.stop and budget.stop.is_set():
        return art, {}
    return art, {group: attach(files, roster.ready[group]) for group in roster.groups if group in roster.ready}
