"""Report allocator totals and release free Linux heap pages off the event loop."""
import ctypes
import logging
import os
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)
_MIB = 1024 * 1024


class _Mallinfo2(ctypes.Structure):
    # glibc malloc.h. The older mallinfo uses int fields and is not compatible.
    _fields_ = [(name, ctypes.c_size_t) for name in (
        'arena', 'ordblks', 'smblks', 'hblks', 'hblkhd', 'usmblks', 'fsmblks',
        'uordblks', 'fordblks', 'keepcost')]


def _resident_kib():
    with Path('/proc/self/statm').open('rb') as stream:
        pages = int(stream.read().split()[1])
    return pages * os.sysconf('SC_PAGE_SIZE') // 1024


def maintain_heap():
    """Best effort only, called by the existing minute maintenance worker."""
    if sys.platform != 'linux':
        return
    try:
        libc = ctypes.CDLL(None)
        info = libc.mallinfo2
        info.argtypes = []
        info.restype = _Mallinfo2
        trim = libc.malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        stats = info()
        # Free bytes include pages returned earlier. Avoid repeatedly walking
        # small heaps and only report actual changes in the process RSS.
        before = _resident_kib()
        if stats.fordblks < 64 * _MIB:
            if before >= 1024 * 1024:
                logger.info('Heap sample used_mib=%d free_mib=%d mapped_mib=%d rss_kib=%d',
                            stats.uordblks // _MIB, stats.fordblks // _MIB,
                            stats.hblkhd // _MIB, before)
            return
        started = time.monotonic()
        released = trim(0)
        elapsed = (time.monotonic() - started) * 1000
        logger.info('Heap maintenance used_mib=%d free_mib=%d mapped_mib=%d '
                    'rss_before_kib=%d rss_after_kib=%d released=%d elapsed_ms=%.1f',
                    stats.uordblks // _MIB, stats.fordblks // _MIB,
                    stats.hblkhd // _MIB, before, _resident_kib(), released, elapsed)
    except (AttributeError, OSError, ValueError, IndexError, ctypes.ArgumentError):
        # Missing glibc symbols or procfs must not affect service housekeeping.
        return
