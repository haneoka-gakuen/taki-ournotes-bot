# L3
# Input: One selected challenge period, its captured regional catalog and approved artwork loaders.
# Output: The activity list's band and attribute groups for that period, without card rows.
# Pos: Rendering / Shared event headers for rankings and player observations.
# Effects: Resolves optional artwork only. Never refreshes the catalog or the standings.
from ..domain.info_catalog import CHALLENGE_EVENT
from ..domain.regions import REGIONS
from .activity_sheet import shared_targets
from .event_gacha_html import event_boosters
from .night_assets import icon
from .ranking_html_assets import attach, resolve


def matched_activity(catalog, server, ident, start, end, version):
    """International regions share a resource release, but do not share a time slot."""
    if not catalog or not start or not end:
        return None
    source = REGIONS[server].catalog
    calendar = getattr(catalog, 'activity_calendars', {}).get(source)
    if not calendar or version not in ('', 'unknown', calendar.release):
        return None
    record = next((r for r in calendar.records if str(r.id) == str(ident)
                   and r.release == calendar.release and r.event_type_id == CHALLENGE_EVENT), None)
    if not record:
        return None
    saved = catalog.source_snapshot or {}
    row = saved.get('documents', {}).get(source, {}).get('events', {}).get(str(ident), {})
    index = {'jp': 0, 'en': 1, 'tw': 2, 'kr': 4}[server]
    starts, ends = row.get('startAt') or (), row.get('endAt') or ()
    if any(starts[1:]) or any(ends[1:]):
        if index >= min(len(starts), len(ends)) or (starts[index], ends[index]) != (start, end):
            return None
    else:
        # A single calendar window belongs to this catalog (jp or intl). Require an exact match.
        if (record.start_at is None or record.end_at is None or
                (round(record.start_at*1000), round(record.end_at*1000)) != (start, end)):
            return None
    return record


def decorate_event(event, catalog, server, source, version, files, load):
    if source != 'haneoka':
        return
    record = matched_activity(catalog, server, event['id'], event['start'], event['end'], version)
    if record is None:
        return
    groups = shared_targets(record)
    logos = {url: (320, 144) for (color, _), targets in groups if not color for url, _ in targets if url}
    art = resolve(files, logos, load)
    boosters = event_boosters(groups, art.get)
    for group in boosters:
        if group['type'] == 'colors':
            for item in group['items']:
                image = icon('event/' + item['src'], (96, 96))
                try:
                    item['src'] = attach(files, image)
                finally:
                    if image is not None:
                        image.close()
    event.update(boosters=boosters, originalTitle=record.names.get('ja'))


def decorate_watch(sheet, periods, catalog, load):
    """Resolve each period once, including when several players share a history page."""
    model = sheet.model
    events = [model['event']] if model['event'] else [
        event for player in model['histories'] for event in player['periods']]
    by_id = {period.identity: period for period in periods}
    resolved = {}
    for event in events:
        period = by_id.get(event['id'])
        if period is None:
            continue
        if period.identity not in resolved:
            decorate_event(event, catalog, period.server, period.source, period.metadata_version, sheet.assets, load)
            resolved[period.identity] = {k: event[k] for k in ('boosters', 'originalTitle') if k in event}
        else:
            event.update(resolved[period.identity])
