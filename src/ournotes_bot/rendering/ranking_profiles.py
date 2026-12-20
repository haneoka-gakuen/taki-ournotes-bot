# L3
# Input: Only current, same-row profile references and their public loader.
# Output: Bounded static thumbnails for the two leaderboard renderers.
# Pos: Rendering / optional leaderboard artwork.
# Effects: Limited anonymous reads. Short-lived in-process derivatives only.
"""Share slow profile reads without making the scoreboard wait for every image."""
import asyncio
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from io import BytesIO
import logging
from threading import RLock
from time import monotonic

from PIL import Image

from ..domain.query_cancellation import profile_read, thread_cancel_event
from .ranking_html_assets import artwork_time, attach

_CONCURRENCY = 8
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

    def wanted(self):
        with _lock:
            return any(waiter.remaining() for waiter in self.waiters)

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
        # Set once at dispatch. Each reply independently bounds its own wait.
        token = profile_read.set(transfer.register)
        try:
            raw = load(server, url, 7.5)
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
                _recent[key] = (transfer.finished + 30, data)
                if len(_recent) > 128:
                    _recent.popitem(last=False)
            transfer.future.set_result(data)


def _submit(key, load, server, url, compact, budget):
    global _workers
    with _lock:
        now = monotonic()
        while _recent and next(iter(_recent.values()))[0] <= now:
            _recent.popitem(last=False)
        if not budget.remaining():
            return None
        if key in _recent:
            return _recent[key][1]
        if key in _pending:
            _pending[key].waiters.add(budget)
            return _pending[key]
        if not budget.left or len(_pending) + len(_retiring) >= 32:
            return None
        budget.left -= 1
        if _workers < _CONCURRENCY:
            _pool.submit(_drain)
            _workers += 1
        task = _Transfer(key, budget)
        _pending[key] = task
        _queued[key] = (load, server, url, compact)
        return task


def roster_profiles(files, server, rows, load, compact, prepare_art, budget=None):
    """Start first pages before deck artwork. Only the caller writes the sheet."""
    if not load:
        return prepare_art(), {}
    budget = budget or profile_budget()
    groups = {}
    for owner, stamp, urls in rows:
        if owner and urls:
            groups.setdefault((owner, urls), set()).add(stamp)
    profiles = {}
    art = None
    for index in range(max((len(urls) for _, urls in groups), default=1)):
        tasks = {}
        try:
            for group, stamps in groups.items():
                owner, urls = group
                if group in profiles or index >= len(urls):
                    continue
                # A changed observation, owner, region or link set must be fetched anew.
                key = object()
                if all(stamps):
                    identity = (server, owner, urls, sorted(stamps), compact, index)
                    key = sha256(repr(identity).encode()).digest()
                task = _submit(key, load, server, urls[index], compact, budget)
                if isinstance(task, bytes):
                    profiles[group] = attach(files, task)
                elif task is not None:
                    tasks[group] = task
            if index == 0:
                art = prepare_art()
            pending = {transfer.future for transfer in tasks.values()}
            while pending and (left := budget.remaining()):
                _, pending = wait(pending, timeout=min(left, .1))
            for group, transfer in tasks.items():
                if budget.stop and budget.stop.is_set():
                    break
                task = transfer.future
                if not task.done() or task.cancelled():
                    continue
                if task.exception():
                    _log.debug("Profile loader failed: %s", type(task.exception()).__name__)
                elif task.result() and transfer.finished <= budget.deadline:
                    profiles[group] = attach(files, task.result())
        finally:
            for transfer in tasks.values():
                transfer.leave(budget)
        if not budget.left or not budget.remaining() or len(profiles) == len(groups):
            break
    return art, profiles
