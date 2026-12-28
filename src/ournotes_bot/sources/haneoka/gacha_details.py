# L3
# Input: Release-pinned, single-server gacha batches, point history and SP exchanges.
# Output: Compact optional cache projection and immutable pool-specific facts.
# Pos: Sources / Haneoka information catalog.
# Effects: Logs invalid pool or exchange data. The catalog owner handles transport and persistence.
from collections import Counter
from dataclasses import replace
from math import fsum, isclose
import logging

from ...domain.info_catalog import CardRef, GachaDraw, GachaOffer, GachaPoolSize, GachaPrize, GachaRate, GachaItem
from .catalog_records import integer
from .catalog_text import language, localized
from .schedule_notices import jp_exchange_period, jp_sp_pool, jp_sp_product, jp_sp_ticket, jp_terms

logger = logging.getLogger(__name__)
INVALID = (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError)
KINDS = {'MemberCard': 2, 'SupportCard': 3, 'Item': 1, 'Degree': 17, 'Background': 18}
NON_CARD = frozenset({1, 17, 18})


def _key(prize):
    return (prize['resourceType'], prize['resourceId'], prize.get('rarity') or 0,
            prize.get('rate'), prize.get('pickup'), prize.get('count'))


def _complete_mass(values, expected):
    """A known, complete probability mass; tolerate only numeric rounding, never renormalize."""
    values = tuple(values)
    return bool(values) and all(type(v) in (int, float) and 0 <= v <= 1 for v in values) and isclose(
        fsum(values), expected, rel_tol=1e-8, abs_tol=1e-9)


def compact_pool(row):
    groups = row.get('rates') or []
    if groups and Counter(map(_key, row['rewards'])) != Counter(
            _key(p) for group in groups for p in group['prizes']):
        raise ValueError('gacha rewards disagree with rate groups')
    rates = []
    total_weight = sum(integer(group['weight']) for group in groups)
    if groups and total_weight <= 0:
        raise ValueError('invalid gacha total weight')
    # A missing/non-boolean publication flag is not permission to show odds.
    show = row.get('showPrizeRatio') is True and bool(groups)
    for group in groups:
        kind = KINDS[group['resourceType']]
        rarity = integer(group['rarity'])
        if not group['prizes'] or any(p['resourceType'] != kind or (p.get('rarity') or 0) != rarity
                                      for p in group['prizes']):
            raise ValueError('wrong gacha rate group')
        weight = integer(group['weight'])
        expected = weight / total_weight
        if show and (not _complete_mass((group.get('rate'),), expected)
                     or not _complete_mass((prize.get('rate') for prize in group['prizes']), expected)):
            show = False
        rates.append([kind, rarity, len(group['prizes']), weight])
    ticket = row.get('ticketItem') or {}
    return {
        'id': row['id'], 'ticket': ticket.get('id'),
        'ticketName': ticket.get('name', []), 'ticketImage': ticket.get('image'),
        'appeal': row.get('appeal') or [],
        'rates': rates, 'totalWeight': total_weight, 'showPrizeRatio': show, 'warning': row.get('warning') or [], 'rule': row.get('guaranteeRule'),
        'items': [[r['resourceType'], r['resourceId'], r['name'], r.get('image'), r['count'], r.get('rate')]
                  for r in row['rewards'] if r['resourceType'] in NON_CARD],
        'rewards': [[r['resourceType'], r['resourceId'], r.get('rarity'), r.get('rate'), r.get('pickup')]
                    for r in row['rewards']],
        'draws': [{key: option[key] for key in ('drawCount', 'currency', 'currencyImage', 'price', 'gachaPoint',
                                                'limitCount', 'resetType', 'monthlyPassIds', 'firstPrice',
                                                'guaranteedCount', 'guaranteedRarity', 'guaranteedType')
                   if key in option} for option in row.get('drawOptions', [])],
    }


def _rate(value):
    if value is not None and (type(value) not in (int, float) or not 0 <= value <= 1):
        raise ValueError('invalid gacha rate')
    return value


def _rates(detail, counts):
    totals = Counter()
    weights = Counter()
    for kind, rarity, count, weight in detail.get('rates', ()):
        kind = integer(kind, 1)
        if kind not in KINDS.values():
            raise ValueError('unknown gacha resource type')
        key = kind, integer(rarity)
        totals[key] += integer(count, 1)
        weights[key] += integer(weight)
    if not totals:
        return ()
    total_weight = sum(weights.values())
    expected = detail.get('totalWeight', 10000)
    if counts != totals or not total_weight or type(expected) is not int or total_weight != expected:
        raise ValueError('invalid gacha composition')
    return tuple(GachaRate(kind, rarity, totals[kind, rarity], weights[kind, rarity], total_weight)
                 for kind, rarity in sorted(totals, key=lambda key: (key[1], key[0])))


def _pool(record, detail, documents, image):
    if str(detail['id']) != str(record.id):
        raise ValueError('gacha identity mismatch')
    ticket = detail['ticket']
    if ticket is not None:
        ticket = integer(ticket, 1)
    prizes, pickups, known = {}, set(record.pickup_cards), True
    # Older compact caches did not persist the game's publication flag.
    show = detail.get('showPrizeRatio') is True
    items, expected_item_rates = [], Counter()
    for item in detail.get('items', ()):
        # Old schema-2 cache rows contain only the original Item resource.
        kind, key, name, path, count, rate = item if len(item) == 6 else (1, *item)
        if type(kind) is not int or kind not in NON_CARD:
            raise ValueError('unknown non-card gacha prize')
        rate = _rate(rate)
        expected_item_rates[kind, integer(key, 1), rate] += 1
        items.append(GachaItem(integer(key, 1), language(name), image(path), integer(count, 1),
                               rate if show else None, localized(name), kind))
    items = tuple(items)
    counts = Counter()
    mass = {}
    item_rates = Counter()
    for kind, identity, rarity, rate, up in detail['rewards']:
        kind = integer(kind, 1)
        rate = _rate(rate)
        if kind in NON_CARD:
            if rarity not in (0, None):
                raise ValueError('unexpected non-card prize rarity')
            counts[kind, 0] += 1
            mass.setdefault((kind, 0), []).append(rate)
            item_rates[kind, integer(identity, 1), rate] += 1
            continue
        if kind not in (2, 3):
            raise ValueError('unknown gacha prize type')
        card = CardRef(kind, integer(identity, 1))
        if card in prizes:
            raise ValueError('duplicate gacha reward')
        key = kind, integer(rarity, 1)
        counts[key] += 1
        mass.setdefault(key, []).append(rate)
        prizes[card] = GachaPrize(card, rarity, rate if show else None)
        if up is True:
            pickups.add(card)
        if type(up) is not bool:
            known = False
    if item_rates != expected_item_rates:
        raise ValueError('incomplete item prizes')
    rates = _rates(detail, counts)
    # Independently check cached rows; older or partial data cannot certify odds.
    show = show and bool(rates) and all(_complete_mass(mass.get((r.resource_type, r.rarity), ()),
                                                  r.weight / r.total_weight) for r in rates)
    if not show:
        items = tuple(replace(item, rate=None) for item in items)
        prizes = {card: replace(prize, rate=None) for card, prize in prizes.items()}
    if not pickups.issubset(prizes):
        raise ValueError('gacha pickup missing from rewards')
    draws = tuple(GachaDraw(integer(d['drawCount'], 1), language(d['currency']), integer(d['price']),
                            integer(d['gachaPoint']), integer(d['limitCount']), integer(d['resetType']),
                            tuple(integer(k, 1) for k in d['monthlyPassIds']), image(d.get('currencyImage')),
                            integer(d.get('firstPrice', 0), -1), integer(d.get('guaranteedCount', 0)),
                            integer(d.get('guaranteedRarity', 0)), integer(d.get('guaranteedType', 0)))
                  for d in detail['draws'])
    relations = record.available_relations | {'detail'}
    size = None
    if prizes and rates:
        size = GachaPoolSize(len(prizes), sum(card.resource_type == 2 for card in prizes),
                             all(p.rarity == 4 for p in prizes.values()))
    if prizes:
        prizes = {card: value for card, value in prizes.items()
                  if str(card.id) in documents.get('cards' if card.resource_type == 2 else 'support-cards', {})}
        if not pickups.issubset(prizes):
            pickups.intersection_update(prizes)
            relations -= {'pickup_cards'}
        elif known:
            relations |= {'pickup_cards'}
        else:
            relations -= {'pickup_cards'}
    warning = language(detail.get('warning', []), 'ja') if detail.get('rule') == 'slot' else ''
    return replace(record, prizes=tuple(prizes.values()), pool_size=size, draws=draws, ticket_id=ticket,
                   ticket_title=language(detail.get('ticketName', [])), ticket_image=image(detail.get('ticketImage')),
                   rates=rates, items=items, slot_rule=warning, show_prize_ratio=show,
                   ticket_from_event=bool(ticket and 'イベント報酬' in language(detail['appeal'], 'ja')),
                   pickup_cards=tuple(sorted(pickups)), available_relations=relations)


def _offers(shops, currency_type, parse_time, image):
    for key, shop in shops.items():
        currency = shop['currency']
        if str(shop['id']) != key or integer(currency['resourceType']) != currency_type:
            raise ValueError('exchange identity mismatch')
        for product in shop['products']:
            reward = product['reward']
            kind = integer(reward['resourceType'], 1)
            name = language(reward.get('name', []), 'ja')
            sticker = kind == 17 and reward.get('kind') == 'Degree' and name.startswith('[ステッカー]')
            background = kind == 18 and reward.get('kind') == 'Background'
            if kind not in ((2, 3) if currency_type == 7 else (1,)) and not (
                    currency_type == 7 and (sticker or background)):
                continue
            if product.get('paymentSteps') or product.get('paymentStepResourceCounts'):
                continue
            starts = [parse_time(row.get('startAt')) for row in (shop, product)]
            ends = [parse_time(row.get('endAt')) for row in (shop, product)]
            start, end = max(filter(None, starts), default=None), min(filter(None, ends), default=None)
            if start is not None and end is not None and start >= end:
                logger.warning('交换所 %s 商品与开放时间不相交', key)
                continue
            yield GachaOffer(integer(int(key), 1), currency_type, integer(currency['resourceId'], 1),
                             kind, integer(reward['resourceId'], 1), integer(reward['count'], 1),
                             integer(product['cost'], 1), integer(product['limit']), integer(product['resetType']),
                             start, end, name, image(reward.get('image')))


def _intl_tickets(records, shops, offers, parse_time):
    # Link a product to its unique same-catalogue ticket. No JP shop numbers or
    # notice windows apply. A pool with an event ticket need not award SP seals.
    tickets = [r for r in records if r.category == 'ticket' and r.ticket_id]
    counts = Counter(r.ticket_id for r in tickets)
    by_item = {r.ticket_id: r for r in tickets if counts[r.ticket_id] == 1}
    result = {}
    for offer in offers:
        ticket = by_item.get(offer.reward_id)
        if not ticket:
            continue
        linked = replace(offer, ticket_pool_id=ticket.id)
        result.setdefault(ticket.id, []).append(linked)
        shop = shops[str(offer.shop_id)]
        name = language(shop['currency'].get('name', []), 'ja')
        start = parse_time(shop.get('startAt'))
        if not start or start != ticket.start_at:
            continue
        # Use the exact original currency name and raw opening, before any
        # correction to the star pool. Time or a shared featured card alone
        # cannot prove that a ticket belongs in a particular pool's shop.
        pools = [r for r in records if r.category == 'stars' and r.names.get('ja')
                 and name == r.names['ja'] + ' SPシール' and r.start_at == start]
        if len(pools) == 1:
            result.setdefault(pools[0].id, []).append(linked)
    return result


def with_gacha_details(records, documents, identity, parse_time, image):
    data = documents.get('gacha-details')
    server = identity.get('server')
    if server not in ('jp', 'intl') or not isinstance(data, dict) or data.get('identity') != identity:
        return records
    jp = server == 'jp'
    pools = data.get('pools', {})
    updated = []
    for record in records:
        try:
            if str(record.id) in pools:
                record = _pool(record, pools[str(record.id)], documents, image)
        except INVALID:
            logger.warning('卡池 %d 详情无效，沿用列表资料', record.id)
        updated.append(jp_terms(record) if jp else record)
    tickets = {r.ticket_id: r.id for r in updated if jp and jp_sp_ticket(r)}
    for section, kind in (('points', 7), ('sp', 1)):
        if section not in data:
            continue
        links = {}
        try:
            offers = tuple(_offers(data[section], kind, parse_time, image))
            if jp:
                offers = tuple(replace(p, notice=jp_exchange_period(p),
                                       ticket_pool_id=tickets.get(p.reward_id) if jp_sp_product(p) else None)
                               for p in offers)
            elif kind == 1:
                links = _intl_tickets(updated, data[section], offers, parse_time)
        except INVALID:
            logger.warning('卡池兑换资料无效，跳过 %s', section)
            continue
        for index, record in enumerate(updated):
            relations = record.available_relations | {section}
            if kind == 7:
                related = tuple(p for p in offers if p.currency_id == record.id
                                and (p.reward_type in (17, 18) or str(p.reward_id) in
                                     documents.get('cards' if p.reward_type == 2 else 'support-cards', {})))
            elif not jp:
                related = tuple(links.get(record.id, ()))
            elif jp_sp_pool(record):
                related = tuple(p for p in offers if jp_sp_product(p) and p.reward_id in tickets)
                if len(tickets) < 2:
                    relations |= {'partial_sp_links'}
            elif record.category == 'ticket':
                related = tuple(p for p in offers if p.reward_id == record.ticket_id
                                and (p.shop_id != 200001 or (jp_sp_ticket(record) and jp_sp_product(p))))
            else:
                related = ()
            updated[index] = replace(record, offers=record.offers + related, available_relations=relations)
    return updated
