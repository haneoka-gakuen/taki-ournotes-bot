"""Resolve ranking media once. All URLs stop at the application loader."""
from io import BytesIO
import time

from ..domain.query_cancellation import thread_cancel_event
from ..domain.query_policy import CURRENT_CONTENT_DEADLINE

from .haneoka_theme import prepared_render_assets
from .html_sheet import register_artwork


def artwork_time(maximum):
    """Skip optional media after cancellation and reserve the final two seconds for drawing."""
    stop = thread_cancel_event.get()
    if stop is not None and stop.is_set():
        return 0
    deadline = CURRENT_CONTENT_DEADLINE.get()
    return maximum if deadline is None else max(0, min(maximum, deadline - time.monotonic() - 2))


def attach(files, image):
    """Register encoded originals or a lossless copy of an owned source image."""
    if image is None:
        return None
    return register_artwork(files, image, source="ranking")


def resolve(files, requests, load, *, synchronous=False):
    if not load:
        return {}

    def acquire(url, size):
        image = load(url, size) if artwork_time(1) else None
        return BytesIO(image) if isinstance(image, bytes) else image

    paths = {}
    items = list(requests.items())
    for i in range(0, len(items), 12):
        with prepared_render_assets(items[i:i + 12], acquire, synchronous=synchronous) as images:
            for (url, _), image in images.items():
                paths[url] = attach(files, image.getvalue() if isinstance(image, BytesIO) else image)
    return paths


def region_hours(region):
    return int(region.tz.utcoffset(None).total_seconds() / 3600)
