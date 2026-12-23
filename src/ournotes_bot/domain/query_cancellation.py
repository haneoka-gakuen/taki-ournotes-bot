# L3: Optional cooperative cancellation signal for synchronous query work.
import asyncio
from contextvars import ContextVar
from collections.abc import Callable
from threading import Event


thread_cancel_event: ContextVar[Event | None] = ContextVar('thread_cancel_event', default=None)
music_deadline: ContextVar[float | None] = ContextVar('music_deadline', default=None)


# Bound only inside a shared leaderboard thumbnail worker. Other callers,
# including standalone player lookups, have no cancellation registration.
profile_read: ContextVar[Callable[[asyncio.Task], None] | None] = ContextVar(
    'profile_read', default=None)


def register_profile_read():
    register = profile_read.get()
    if register is not None:
        register(asyncio.current_task())
