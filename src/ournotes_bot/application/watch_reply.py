# L3
# Input: A captured WatchAnswer, same-repository assets and the configured renderer.
# Output: Complete image pages paired with their own text fallbacks.
# Pos: Application / Personal ranking media.
# Effects: Reads trusted artwork and same-region public thumbnails, never stores a player image.
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from io import BytesIO
from time import monotonic

from PIL import Image

from ..data import Card, SupportCard
from ..domain.public_queries import arena_catalog
from ..domain.regions import REGIONS
from ..rendering.event_cutoff_visuals import load_artwork
from ..rendering.ranking_header import decorate_watch
from ..rendering.ranking_html_assets import artwork_time
from ..rendering.ranking_profiles import ProfileBudget, roster_profiles
from ..rendering.player_watch import build_watch, paginate, periods, profiles, report_profiles
from ..sources.haneoka.arena_profiles import profile_pages, profile_thumbnail
from ..sources.haneoka.ranking_art import cards_for


def _thumbnails(answer):
    if answer.mode in ('periods', 'speed'):
        # Reports can span many players. Share one budget and keep only
        # reduced images. Without a per-player stamp the cache stays local.
        files = {}
        groups = (profile_pages(answer.region, d.get('profileCard'))
                  for d in (*profiles(answer), *report_profiles(answer)))
        references = ((urls[0], None, urls) for urls in groups if urls)
        budget = ProfileBudget()
        # HTML capture stops five seconds before delivery. Leave drawing time as well.
        budget.deadline = monotonic() + max(0, artwork_time(8) - 5)
        _, photos = roster_profiles(files, answer.region, references, profile_thumbnail, True,
                                    lambda: None, budget)
        return {first: files[path] for (first, _), path in photos.items()}

    urls = tuple(dict.fromkeys(urls[0] for detail in profiles(answer)
                               if (urls := profile_pages(answer.region, detail.get('profileCard')))))

    def read(url):
        timeout = artwork_time(3)
        data = profile_thumbnail(answer.region, url, timeout) if timeout else None
        if data:
            try:
                with Image.open(BytesIO(data), formats=('WEBP', 'PNG', 'JPEG')) as image:
                    if image.width * image.height <= 8_000_000 and not getattr(image, 'is_animated', False):
                        image.load()
                        return data
            except (OSError, ValueError, Image.DecompressionBombError):
                return None
        return None

    if not urls or not artwork_time(1):
        return {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {url: pool.submit(copy_context().run, read, url) for url in urls}
        return {url: job.result() for url, job in jobs.items()}


def render_watch(answer, repository, *, load, capture):
    if not capture:
        from ..rendering.watch_pillow import render as capture
    snapshot = getattr(repository, 'capture_catalog', None)
    catalog = snapshot() if snapshot else None
    saved = catalog.source_snapshot if catalog else None
    if answer.arena and not answer.points:
        saved = arena_catalog(saved, REGIONS[answer.region].catalog, answer.arena_release, answer.arena_source_id)
    records = cards_for(saved, answer.region)
    catalogs = tuple({key: cls(**value) for key, value in values.items()}
                     for cls, values in zip((Card, SupportCard), records))
    pages = tuple(paginate(answer))
    thumbnails = _thumbnails(answer)
    for index, page in enumerate(pages, 1):
        assets = {}
        try:
            for period, rows in periods(page):
                urls = tuple(dict.fromkeys(url for url in (period.art, *(row.board.art for row in rows))
                                           if url and url not in assets))
                if urls and artwork_time(1):
                    assets.update(load_artwork(repository.event_cutoffs, period, urls))
            sheet = build_watch(page, catalogs=catalogs, assets=assets, load=load, thumbnails=thumbnails,
                                page=index, pages=len(pages))
            if not page.arena:
                same_region = (period for period, _ in periods(page) if period.server == page.region)
                decorate_watch(sheet, same_region, catalog, load)
            yield page.text, capture(sheet)
        finally:
            for asset in assets.values():
                if asset is not None:
                    asset.close()
