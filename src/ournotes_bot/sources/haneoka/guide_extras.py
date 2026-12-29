"""Public, release-pinned details used only by the background activity guide."""
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
import logging
import re

from ...domain.activity_infographic import exact_id, source_date, source_name
from ...domain.activity_guide import (
    RankingRewards, challenge_base_rewards, event_special_rewards, event_special_rewards_pending, ranking_rewards,
)
from ...domain.guide_missions import Campaign, TicketMissions, event_tickets, new_year_campaign, starter_missions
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
    challenge: tuple[int, tuple[tuple[int, int], ...]] | None = None
    mission_tickets: TicketMissions | None = None
    campaign: Campaign | None = None
    starter: tuple[tuple[int, int, int], ...] = ()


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
    banners, ticket = {}, None
    for link in (event.get('recruitments') or [])[:12]:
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
                versions = pool.get('imageVariants', {}).get(base, {})
                for region, language in _LANGUAGES.items():
                    path = versions.get(language)
                    if path and path == base.removesuffix('.png') + f'({language}).png':
                        asset_url(path, identity['releaseId'])
                        banners[key, region] = path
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
                        pending, ranking)
    new_year = event.get('id') == '10' and event.get('eventType') == CHALLENGE_EVENT
    if ranking or new_year:
        try:
            extra = replace(extra, challenge=challenge_base_rewards(event))
        except _DATA_ERRORS as exc:
            logger.warning('Challenge base rewards pending type=%s', type(exc).__name__)
            extra = replace(extra, pending=True)
    if not new_year:
        return extra
    if not ranking or not ranking.prisms:
        extra = replace(extra, pending=True)
    # These three campaigns have different counters and deadlines. Only
    # request their public same-release data for the corresponding event.
    try:
        pool = resource('gacha/49', identity)
        tickets = event_tickets(event, pool)
        if tickets.image:
            data.image(tickets.image)
        extra = replace(extra, mission_tickets=tickets)
    except _DATA_ERRORS as exc:
        check_cancelled()
        logger.warning('Event mission tickets pending type=%s', type(exc).__name__)
        extra = replace(extra, pending=True)
    try:
        entries = resource('missions', identity, 4_000_000)['entries']
    except _DATA_ERRORS as exc:
        check_cancelled()
        logger.warning('Limited missions pending type=%s', type(exc).__name__)
        return replace(extra, pending=True)
    try:
        extra = replace(extra, campaign=new_year_campaign(entries, event, data.master))
    except _DATA_ERRORS as exc:
        logger.warning('New Year missions pending type=%s', type(exc).__name__)
        extra = replace(extra, pending=True)
    try:
        extra = replace(extra, starter=starter_missions(entries, event))
    except _DATA_ERRORS as exc:
        logger.warning('Start dash missions pending type=%s', type(exc).__name__)
        extra = replace(extra, pending=True)
    return extra
