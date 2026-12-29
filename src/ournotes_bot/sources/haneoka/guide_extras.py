"""Public, release-pinned details used only by the background activity guide."""
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
import logging
import re

from ...domain.activity_infographic import exact_id, source_date, source_name
from ...domain.activity_guide import (
    ITEM, MEMBER, STICKER, SUPPORT, RankingRewards, event_special_rewards, event_special_rewards_pending,
    positive, ranking_rewards,
)
from ...domain.guide_missions import (
    Campaign, TicketMissions, campaign_groups, event_tickets, mission_currency, new_year_campaign, starter_missions,
)
from ...domain.info_catalog import CHALLENGE_EVENT, TRIAL_EVENT
from ..errors import ChartDataError
from .catalog_assets import asset_url
from .schedule_notices import notice_period


logger = logging.getLogger(__name__)
_DATA_ERRORS = (ChartDataError, OSError, AttributeError, KeyError, TypeError, ValueError)
_LANGUAGES = {'tw': 'zh-Hant', 'kr': 'ko', 'en': 'en'}


@dataclass(frozen=True)
class Ticket:
    pool: str
    image: str
    until: int
    levels: tuple[int, int]
    scores: tuple[int, ...]


@dataclass(frozen=True)
class GuideExtras:
    banners: dict[tuple[str, str], str] = field(default_factory=dict)
    pass_stickers: tuple[tuple[int | None, str], ...] = ()
    # The key is (music ID or 0 for overall, rank). A value of 0 is never a song.
    ranks: dict[tuple[int, int], str] = field(default_factory=dict)
    stickers: tuple[tuple[str, str], ...] = ()
    ticket: Ticket | None = None
    mission_totals: tuple[int, int] | None = None
    pending: bool = False
    ranking: RankingRewards | None = None
    mission_tickets: TicketMissions | None = None
    campaign: Campaign | None = None
    starter: tuple[tuple[int, int, int], ...] = ()
    starter_icons: dict[int, str] = field(default_factory=dict)
    acquisition: dict[tuple[int, int], str] = field(default_factory=dict)
    prizes: tuple['PoolPrize', ...] = ()


def _pool_banners(pool, data, banners):
    key, base = pool['id'], pool['image']
    data.image(base)
    if data.identity['server'] == 'intl':
        variants = pool.get('imageVariants', {}).get(base, {})
        for region, language in _LANGUAGES.items():
            path = variants.get(language)
            if path and path == base.removesuffix('.png') + f'({language}).png':
                data.image(path)
                banners[key, region] = path


@dataclass(frozen=True)
class PoolPrize:
    kind: int
    id: int
    count: int
    image: str
    name: str
    rare: bool


def _item_prizes(pool, data):
    """Keep each catalogue identity, including equal IDs across different kinds."""
    rows = {}
    for group in pool['rates']:
        for prize in group['prizes']:
            kind, ident, count = (positive(prize[field]) for field in ('resourceType', 'resourceId', 'count'))
            name = source_name(prize['name'])
            if (kind not in (ITEM, STICKER) or not name or not prize['image']
                    or (kind, ident) in rows or len(rows) >= 64):
                raise ValueError('invalid item pool prize')
            data.image(prize['image'])
            rare = kind == STICKER and name.endswith(('(レア)', '（レア）'))
            rows[kind, ident] = PoolPrize(kind, ident, count, prize['image'], name, rare)
    if not rows:
        raise ValueError('empty item pool')
    if data.event['id'] == '10':
        expected = {(STICKER, n) for n in range(302, 315)} | {(ITEM, n) for n in (3, 5, 6, *range(7, 22))}
        if rows.keys() != expected:
            raise ValueError('incomplete New Year prize list')
    return tuple(rows[key] for key in sorted(rows))


def _ticket_pool(event, currency, identity, resource, check_cancelled):
    """An index row has no ticket ID. Resolve concurrent ticket pools before choosing one."""
    entries = resource('gacha', identity, 8_000_000)['entries']
    if not isinstance(entries, dict) or len(entries) > 2000:
        raise ValueError('invalid activity gacha index')
    start, end = source_date(event['startAt']), source_date(event['endAt'])
    candidates = [(key, row) for key, row in entries.items() if row.get('category') == 'ticket'
                  and source_date(row.get('startAt')) == start
                  and (source_date(row.get('endAt')) or 0) >= end]
    if len(candidates) > 12:
        raise ValueError('too many matching ticket pools')
    matches = []
    for key, row in candidates:
        check_cancelled()
        if exact_id(row['id']) != key:
            raise ValueError('mismatched ticket index')
        pool = resource('gacha/'+key, identity)
        if (pool['id'] != key or pool['image'] != row['image'] or pool['category'] != 'ticket'
                or source_date(pool['startAt']) != start
                or source_date(pool['endAt']) != source_date(row['endAt'])):
            raise ValueError('mismatched ticket detail')
        if (pool.get('ticketItem') or {}).get('id') == currency:
            matches.append(pool)
    if len(matches) > 1:
        raise ValueError('ambiguous activity ticket pool')
    return matches[0] if matches else None


def _reviewed_trial(event, server, master):
    # The public team builder includes objectives, but omits MasterTryLevelReward,
    # MasterTryMusicTotalScoreReward and mission payouts. Only attach the reviewed
    # event 8 terms for notices JP 129 / intl 100004 and the same 120 objectives.
    if event['eventType'] != TRIAL_EVENT or event['id'] != '8' or not master:
        return False
    notice = notice_period(server, TRIAL_EVENT, 8, source_name(event['title']),
                           source_date(event['startAt']) / 1000, source_date(event['endAt']) / 1000)
    if not notice or event.get('eventItem', {}).get('resourceId') != 73:
        return False
    rows = [r for r in master.get('trialMissions', ()) if r['eventId'] == 8]
    raw = json.dumps(sorted(rows, key=lambda r: r['id']), sort_keys=True, separators=(',', ':'))
    return sha256(raw.encode()).hexdigest() == '013a752300d202ddc0d07e011ea7e2bdfc682d2bdc570ffe9eec299ebff08ca8'


def _pass_band(master, suffix):
    # Keep the sticker even if its version cannot be matched to one of the five bands.
    bands = (master or {}).get('bands')
    if not isinstance(bands, dict):
        return None
    for n in range(1, 6):
        row = bands.get(str(n))
        if isinstance(row, dict) and row.get('bandId') == n:
            label = source_name(row.get('bandName'))
            if label and suffix == label+' ver.':
                return n
    return None


def _stickers(entries, data, reviewed):
    event, identity = data.event, data.identity
    title = source_name(event['title'])
    prefix = (f"/assets/{identity['server']}/Assets/AddressableResources/Image/Degree/Event/"
              f"01_{int(event['id']):05d}/degree_event_")
    ranks, stickers, passes = {}, {}, {}
    terms = {20000217: '试炼 Lv.10', 20000218: 'EX 3', 20000219: 'EX 5', 20000220: '三曲总分 4,500 万'}
    if not title or not isinstance(entries, dict) or len(entries) > 20_000:
        raise ValueError('invalid activity sticker catalog')
    for key, row in entries.items():
        path, name = row.get('image') or '', source_name(row.get('name'))
        if (row.get('degreeType') != 4 or not path.startswith(prefix) or title not in name
                or source_date(row.get('releasedAt')) != source_date(event['startAt'])):
            continue
        ident = row['stickerId']
        if key != exact_id(ident):
            raise ValueError('inconsistent activity sticker ID')
        asset_url(path, identity['releaseId'])
        if 'プレミアムミッションパス' in source_name(row.get('description')):
            band = _pass_band(data.master, name.partition(title)[2].strip())
            passes[int(ident)] = (band, path)
        elif event['eventType'] == TRIAL_EVENT and path.startswith(prefix + 'try_'):
            label = terms.get(ident) if reviewed else None
            if not label:
                label = name.partition('/')[2].strip()
            if label:
                stickers[ident] = (label, path)
        elif event['eventType'] == CHALLENGE_EVENT:
            board, _, suffix = name.partition('/')[2].rpartition(' ')
            match = re.fullmatch(r'(?:([1-3])位|TOP([1-9][0-9]{0,6}))', suffix)
            if not match:
                continue
            if board == '総合ランキング':
                song_id = 0
            else:
                song = re.fullmatch(r'([1-9][0-9]+)_[0-9]+\.png', path[len(prefix):])
                if not song or not data.master:
                    continue
                song_id = int(song[1])
                if source_name(data.master['songs'].get(str(song_id), {}).get('musicTitle')) != board:
                    continue
            slot = (song_id, int(match[1] or match[2]))
            if slot in ranks:
                raise ValueError('ambiguous activity sticker rank')
            ranks[slot] = path
    if len(stickers) > 40 or len(ranks) > 120 or len(passes) > 12:
        raise ValueError('activity sticker count limit')
    premium = tuple(passes[k] for k in sorted(passes))
    return premium, ranks, tuple(stickers[k] for k in sorted(stickers))


def guide_extras(data, resource, check_cancelled):
    """Missing optional tables must not suppress a verified event or its scores."""
    event, identity = data.event, data.identity
    server = identity['server']
    pending = False
    try:
        if 'rewards' in event:
            event_special_rewards(event)
        # Both resource catalogs must supply the special table; do not
        # interpret a missing table as zero rewards. Regional selection is
        # evaluated by the individual renderer/worker, not this shared capture.
        pending = event_special_rewards_pending(event)
    except _DATA_ERRORS as exc:
        pending = True
        logger.warning('Activity special reward projection pending type=%s', type(exc).__name__)
    try:
        reviewed = _reviewed_trial(event, server, data.master)
    except _DATA_ERRORS:
        reviewed = False
        logger.warning('Activity trial terms do not match the captured tasks')
    try:
        catalog = resource('stickers', identity, 8_000_000)
        premium, ranks, stickers = _stickers(catalog['entries'], data, reviewed)
    except _DATA_ERRORS as exc:
        check_cancelled()
        pending = True
        premium, ranks, stickers = (), {}, ()
        logger.warning('Activity stickers pending type=%s', type(exc).__name__)
    ranking = None
    if data.master and event.get('eventType') == CHALLENGE_EVENT:
        try:
            ranking = ranking_rewards(event, data.master)
            if ranking:
                for slot, path in ranking.ranks.items():
                    if path:
                        if not path.startswith(f'/assets/{server}/'):
                            raise ValueError('foreign ranking sticker')
                        asset_url(path, identity['releaseId'])
                        if slot in ranks and ranks[slot] != path:
                            raise ValueError('conflicting ranking sticker')
                # A partial sticker index may omit a valid reward. Prefer
                # its verified reward path, then the matching catalog entry.
                ranks = {slot: path or ranks.get(slot, '') for slot, path in ranking.ranks.items()}
                pending = pending or not all(ranks.values())
        except _DATA_ERRORS as exc:
            ranking, pending = None, True
            logger.warning('Challenge ranking rewards pending type=%s', type(exc).__name__)
    # Only the tenth event has a reviewed completeness contract. Discover
    # corresponding mechanisms in later releases independently of their IDs.
    required = event.get('id') == '10' and event.get('eventType') == CHALLENGE_EVENT
    banners, ticket, acquisition = {}, None, {}
    links = (event.get('recruitments') or [])[:12]
    for kind, collection, id_key in ((MEMBER, 'cards', 'cardId'), (SUPPORT, 'support-cards', 'supportCardId')):
        try:
            refs = {positive(r['resourceId']) for link in links for r in link.get('featured', ())
                    if r.get('pickup') is True and r.get('resourceType') == kind}
            if not refs:
                continue
            cards = resource(collection, identity, 8_000_000)
            for ident in sorted(refs):
                card = cards[str(ident)]
                if card[id_key] != ident:
                    raise ValueError('mismatched featured card')
                acquisition[kind, ident] = card['type']
        except _DATA_ERRORS as exc:
            check_cancelled()
            logger.warning('Activity card categories pending type=%s', type(exc).__name__)
            pending = True
    for link in links:
        try:
            key = exact_id(link['id'])
            if server != 'intl' and not (reviewed and key == '36'):
                continue
            pool = resource('gacha/' + key, identity)
            base = link['image']
            start, end = source_date(link['startAt']), source_date(link['endAt'])
            if (pool['id'] != key or pool['image'] != base or source_date(pool['startAt']) != start
                    or not end or source_date(pool['endAt']) != end):
                raise ValueError('mismatched activity recruitment')
            if server == 'intl':
                _pool_banners(pool, data, banners)
            if reviewed and key == '36' and pool['category'] == 'ticket':
                item = pool['ticketItem']
                if item['id'] == 2000019 and item['image'].startswith(f'/assets/{server}/'):
                    asset_url(item['image'], identity['releaseId'])
                    ticket = Ticket(key, item['image'], end, (1, 5), (300000, 600000, 900000, 1200000, 1800000))
        except _DATA_ERRORS as exc:
            check_cancelled()
            pending = True
            logger.warning('Activity recruitment detail pending type=%s', type(exc).__name__)
    extra = GuideExtras(banners, premium, ranks, stickers, ticket, (300000, 300000) if reviewed else None,
                        pending or (required and not ranking), ranking, acquisition=acquisition)
    start, end = source_date(event.get('startAt')), source_date(event.get('endAt'))
    if (event.get('eventType') != CHALLENGE_EVENT or type(start) is not int
            or type(end) is not int or not 0 < start < end):
        return extra
    try:
        currency = mission_currency(event, data.master)
        pool = _ticket_pool(event, currency, identity, resource, check_cancelled) if currency else None
        if pool and not required:
            kinds = {p['resourceType'] for group in pool['rates'] for p in group['prizes']}
            if kinds and kinds <= {MEMBER, SUPPORT}:
                pool = None
        if pool:
            tickets = event_tickets(event, pool)
            if tickets.image:
                data.image(tickets.image)
            extra = replace(extra, mission_tickets=tickets)
            _pool_banners(pool, data, banners)
            banners[tickets.pool_id, 'default'] = pool['image']
            extra = replace(extra, prizes=_item_prizes(pool, data))
        elif required:
            raise ValueError('missing New Year ticket pool')
    except _DATA_ERRORS as exc:
        check_cancelled()
        logger.warning('Event mission tickets pending type=%s', type(exc).__name__)
        extra = replace(extra, pending=True)
    try:
        entries = resource('missions', identity, 4_000_000)['entries']
        daily, starter = campaign_groups(entries, event)
    except _DATA_ERRORS as exc:
        check_cancelled()
        logger.warning('Limited missions pending type=%s', type(exc).__name__)
        return replace(extra, pending=True)
    if daily:
        try:
            campaign = new_year_campaign(entries, event, data.master, daily)
            extra = replace(extra, campaign=campaign)
        except _DATA_ERRORS as exc:
            logger.warning('Staggered campaign pending type=%s', type(exc).__name__)
            extra = replace(extra, pending=True)
    if starter:
        try:
            goals = starter_missions(entries, event, starter)
            icons = {r['resourceId']: r['image'] for row in entries.values()
                     if row['kind'] == 'limited-mission' and row['groupId'] == starter for r in row['rewards']}
            for path in icons.values():
                if not data.image(path):
                    raise ValueError('missing starter ticket icon')
            extra = replace(extra, starter=goals, starter_icons=icons)
        except _DATA_ERRORS as exc:
            logger.warning('Start dash missions pending type=%s', type(exc).__name__)
            extra = replace(extra, pending=True)
    if required and not (extra.campaign and extra.starter):
        extra = replace(extra, pending=True)
    return extra
