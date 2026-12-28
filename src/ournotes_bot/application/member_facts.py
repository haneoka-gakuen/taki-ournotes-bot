"""Bind visible members, level gains and event bonuses to a single catalog publication."""
import logging
from datetime import datetime
from math import floor
from struct import pack, unpack

from ..domain.info_catalog import CardRef
from ..domain.regions import CURRENT_REGION
from ..sources.haneoka.catalog_assets import event_banner_path
from ..sources.haneoka.catalog_text import language
from ..sources.haneoka.schedule_notices import notice_period
from ..rendering.member_html.facts import attributes


logger = logging.getLogger(__name__)
_RELATION_ERRORS = (KeyError, ValueError, IndexError, TypeError, OSError)


def attr(n):
    return 'attr-' + ['', 'Red', 'Blue', 'Green', 'Yellow', 'Purple'][n] + '.png'

def emblem(b):
    return 'band_Icon_mygo.png' if b == 1 else f'band-{b}-emblem.png'

def band_name(b, i, locale):
    return language(i['bands'][str(b)]['bandName'], locale)

def day(stamp):
    return datetime.fromtimestamp(stamp / 1000, CURRENT_REGION.get().tz)

# The reviewed member themes display five training and rank stages. Checking
# only a contiguous prefix would misreport a truncated table as the maximum.
_STAGE_COUNT = 5


def _ordered(rows, key, length):
    rows = sorted(rows, key=lambda row: row[key])
    if len(rows) != length or any(
        type(row[key]) is not int or row[key] != index
        for index, row in enumerate(rows, 1)
    ):
        raise ValueError(f"incomplete member progression: {key}")
    return rows


def _stages(prog, table, key, group):
    return _ordered(
        (entry["raw"] for entry in prog[table] if entry["raw"]["_group"] == group),
        key, _STAGE_COUNT,
    )


def f32(v):
    return unpack('<f', pack('<f', v))[0]


def growth(c, prog):
    t = _stages(prog, "memberCardAwake", "_awakeCount", c["memberCardAwakeGroup"])
    a = _stages(prog, "memberCardRanks", "_rank", c["memberCardRankGroup"])
    limits = _ordered(
        (entry["raw"] for entry in prog["memberCardLevelLimits"]
         if entry["raw"]["_rarity"] == c["rarity"]),
        "_awakeCount", len(t),
    )
    caps = [entry["_limitLevel"] for entry in limits]
    if (any(type(value) is not int or value < 1 for value in caps)
            or any(left >= right for left, right in zip(caps, caps[1:]))):
        raise ValueError("inconsistent member training limits")
    cap = caps[-1]
    levels = _ordered(
        (row for row in prog["memberCardLevels"] if row["group"] == c["memberCardLevelGroup"]),
        "level", cap,
    )
    stats = []
    curve = {}
    st = []
    for key, rate, label, color in [('performance', 'performanceRate', '表演', '#FF8899'), ('technique', 'technicRate', '技巧', '#77BBDD'), ('visual', 'visualRate', '形象', '#FFDD88')]:
        mx = c['stat'][key]
        raw = '_' + rate
        if not t[0][raw] == a[0][raw] == 0:
            raise ValueError('inconsistent member data')
        curve[key] = [floor(f32(f32(mx * r[rate]) / 10000)) for r in levels]
        init, base = (curve[key][0], curve[key][-1])
        tx = floor(f32(f32(t[-1][raw] / 10000) * f32(mx)))
        ax = floor(f32(f32((mx * a[-1][raw] + 2 ** 31) % 2 ** 32 - 2 ** 31) / 10000))
        stats.append(dict(label=label, initial=init, max=base, color=color))
        st.append(dict(key=key, initial=init, base=base, trainingBonus=tx, awakeningBonus=ax, full=base + tx + ax))
    if not all((len({row['_performanceRate'], row['_technicRate'], row['_visualRate']}) == 1 for row in (t[-1], a[-1]))):
        raise ValueError('inconsistent member data')
    g = dict(trainingRateBp=t[-1]['_performanceRate'], awakeningRateBp=a[-1]['_performanceRate'], trainingStage=len(t), trainingBonus=sum((r['trainingBonus'] for r in st)), awakeningStage=len(a), awakeningBonus=sum((r['awakeningBonus'] for r in st)), total=sum((r['full'] for r in st)), maxLevel=cap, stats=st)
    return (stats, g, curve)

def localized_name(row, peer, locale):
    if not peer or peer['title'][0] != row['title'][0]:
        return row['title'][0]
    return language(peer['title'], locale)

def dates(eid, e, server):
    lo, hi = (e['startAt'][0] // 1000, e['endAt'][0] // 1000)
    note = notice_period(server, e['eventType'], eid, e['title'][0], lo, hi)
    if note:
        lo, hi = (note.start_at, note.end_at)
    return {name: datetime.fromtimestamp(ts, CURRENT_REGION.get().tz).isoformat() for name, ts in [('startAt', lo), ('endAt', hi)]}


def _event(key, ident, band, document, intl, locale, identity):
    event = document['events'][key]
    if event.get('__contentPreview') is True:
        return None
    rows = [effect['raw'] for effect in event['effects'] if effect['raw']['_resourceTypeConstraint'] == 2]
    if not any(row['_memberCardId'] == ident for row in rows):
        return None
    card = document['cards'][str(ident)]
    targets = {'_memberCardId': ident, '_bandId': band, '_cardType': card['cardType'],
               '_characterId': card['characterId']}
    match = [r for r in rows if all(r[t] in (0, x) for t, x in targets.items())]
    if any(r['_tagId'] for r in match):
        raise ValueError('inconsistent member data')
    scopes = sorted({r['_eventBonusType'] for r in match})
    if not scopes or any(s not in (0, 1, 2) for s in scopes):
        raise ValueError('unsupported event scope')

    def values(scope, only):
        totals = [sum(r[f'_rank{lv}EffectValue'] for r in match
                      if r['_eventBonusType'] == scope and (not only or r['_memberCardId'] == ident)) / 100
                  for lv in range(1, 6)]
        return [int(x) if x.is_integer() else x for x in totals]

    if not all(values(scopes[0], only) == values(other, only) for only in (False, True) for other in scopes):
        raise ValueError('inconsistent member data')
    bonuses = dict(scope='、'.join(['活动 PT', '活动徽章', '本卡活动综合力'][s] for s in scopes),
                   ranks='卡牌 Rank 1 → 5', rows=[dict(name=name, values=values(scopes[0], only))
                                               for name, only in [('合计', False), ('其中专属', True)]])
    attrs = sorted({r['_cardType'] for r in rows if r['_cardType']})
    bands = sorted({r['_bandId'] for r in rows if r['_bandId']})
    marks = dict(attributes=[dict(name=attributes[a], image=attr(a)) for a in attrs],
                 bands=[dict(name=band_name(a, intl, locale), image=emblem(a)) for a in bands])
    pt = [r['raw']['_eventPoint'] for r in event['rewards'] if r['resourceType'] == 2 and r['resourceId'] == ident]
    if bool(pt) != (card['type'] == 'event'):
        raise ValueError('inconsistent member data')
    name = localized_name(event, intl['events'].get(key), locale)
    result = dict(id=int(key), name=name, role='加成', cardBonuses=bonuses, targets=marks,
                  **dates(int(key), event, identity['server']))
    if pt:
        result.update(isReward=True, rewardLabel=f'累计 {min(pt):,} PT 获得本卡')
    return result


def relates(card, band, catalog, asset, locale):
    snapshot = catalog.source_snapshot
    server = card.catalog['server']
    document, intl = snapshot['documents'][server], snapshot['documents']['intl']
    identity = snapshot['identities'][server]
    events, gachas = [], []
    event_ids = (link['id'] for link in card.catalog['relations'] if link['kind'] == '相关活动')
    for key in sorted(event_ids, key=int):
        try:
            event = _event(key, card.id, band, document, intl, locale, identity)
            if event is None:
                continue
            event['banner'] = asset(f'event-{key}.png', event_banner_path(document, identity, key))
            events.append(event)
        except _RELATION_ERRORS as exc:
            logger.warning('Member relation omitted card=%s event=%s error=%s', card.id, key, type(exc).__name__)

    ref = CardRef(2, card.id)
    pools = (pool for pool in catalog.gachas if ref in pool.featured_cards
             or (pool.limited_member_ticket and any(p.card == ref for p in pool.prizes)))
    for pool in sorted(pools, key=lambda pool: pool.id):
        key = str(pool.id)
        try:
            row = document['gacha'][key]
            name = localized_name(row, intl['gacha'].get(key), locale)
            rec = dict(id=pool.id, name=name, banner=asset(f'gacha-{key}.png', row['image']))
            if card.catalog['acquisition'] == 'birthday':
                rec.update(role='生日限定精选')
            gachas.append(rec)
        except _RELATION_ERRORS as exc:
            logger.warning('Member relation omitted card=%s gacha=%s error=%s', card.id, key, type(exc).__name__)
    return dict(events=events, gachas=gachas)
