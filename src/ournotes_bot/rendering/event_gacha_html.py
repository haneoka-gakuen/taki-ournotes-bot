"""Activity and recruitment HTML models for an already-authorized InfoView."""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
import re

from ..domain.info_catalog import CHALLENGE_EVENT, TRIAL_EVENT, event_song_attribute, track_level
from ..query.contracts.info import InfoView
from .activity_sheet import curves, facts, last_bonus, mode, shared_targets, status, times, zone
from .event_gacha_layout import CATEGORY, TYPES, dates, stamp
from .gacha_sheet import compact_shop, percent, recruitment_zone, shop_offers, split_lineup
from .haneoka_theme import ATTRIBUTE_MARK, RARITY
from .html_sheet import HtmlSheet, register_artwork
from .night_assets import icon

_LANES = {2: "member", 3: "support"}
_KINDS = {1: "Item", 2: "MemberCard", 3: "SupportCard", 17: "Degree", 18: "Background"}


def _title(record, locale):
    return record.title if locale == "zh" else record.names.get(locale) or record.title


def _date(v):
    return v.replace("  ", " ")


def _period(record, offset):
    start, end = dates(record, offset)
    return dict(start=_date(start), end=_date(end))


def _attribute(value):
    return f"assets/type{value}.png" if value in TYPES else ""


def _color(value):
    return dict(id=value, label=TYPES.get(value, ""), src=_attribute(value))


def _band(image, label, src):
    match = re.search(r"/Band/([0-9]+)/", image)
    return dict(id=int(match[1]) if match else label, label=label, src=src(image))


def _event_card(key, fact, src):
    kind, ident = key
    return dict(id=ident, kind=_LANES[kind], src=src(fact.image_url) if fact else "",
                rarity=RARITY.get(fact.card_rarity) if fact else None,
                attr=ATTRIBUTE_MARK.get(fact.card_attribute) if fact else None)


def _event_cards(record, src):
    by_id = {f.reference: f for f in facts(record, "加成") if f.reference}
    for f in facts(record, "奖励"):
        if f.reference:
            by_id.setdefault(f.reference, f)
    featured, rewards = [], []
    for target, origin, cards in ((featured, "当期精选", record.featured_cards), (rewards, "PT", record.pt_cards),
                                  (rewards, "徽章兑换", record.exchange_cards)):
        for ref in cards:
            key = ref.resource_type, ref.id
            fact = by_id.get(key)
            target.append(dict(_event_card(key, fact, src), origin=origin, bonus=last_bonus(fact) if fact else None))
    return dict(featured=featured, rewards=rewards)


def _rewards(record, src):
    lookup = {f.reference: f for f in facts(record, "加成") if f.reference}
    groups = defaultdict(dict)
    for name, cards in (("累计 PT", record.pt_cards), ("徽章兑换", record.exchange_cards)):
        for ref in cards:
            key = ref.resource_type, ref.id
            groups[name][key] = lookup.get(key)
    for f in facts(record, "奖励"):
        if not f.preview or f.group == "活动称号":
            continue
        name = "累计 PT" if f.reward_pt is not None else "徽章兑换" if f.reward_label == "兑换" else f.group
        key = f.reference or (f.title, f.image_url)
        if not groups[name].get(key):
            groups[name][key] = f
    return [dict(_event_card(key, f, src) if key[0] in _LANES else dict(src=src(f.image_url), label=f.title),
                 source=name)
            for name, group in groups.items() for key, f in group.items()]


def _bonus_tables(record, src):
    rows = defaultdict(list)
    special = []
    for (axis, tiers), slots in curves(record):
        for lane, targets in slots.items():
            items = []
            for f in targets:
                if f.reference:
                    kind = "card"
                    items.append(_event_card(f.reference, f, src))
                elif f.bonus_attribute and f.simple_target:
                    kind = "attribute"
                    items.append(_color(f.bonus_attribute))
                else:
                    kind = "band"
                    label = (f.bonus_band_names or f.bonus_character_names or (f.title,))[0]
                    items.append(_band(f.image_url, label, src))
            row = dict(target=kind, values=list(tiers), items=items)
            if isinstance(axis, tuple):
                special.append([dict(kind=_LANES.get(lane, ""), caption=axis[1], rows=[row])])
            else:
                rows[lane].append(row)
    common = [dict(kind=_LANES[lane], benefit="PT" if lane == 2 else "徽章", rows=rows[lane])
              for lane in sorted(rows)]
    return ([common] if common else []) + special


def _track(song, src, event_type, all_attribute):
    levels = dict(song.visible_levels)
    attribute = event_song_attribute(song.attribute, event_type)
    return dict(id=song.id, title=song.title, cover=src(song.image_url), regular=_attribute(song.regular_attribute),
                event=all_attribute if attribute == 99 else _attribute(attribute), allAttribute=attribute == 99,
                levels=[track_level(levels.get(k)) for k in ("EASY", "NORMAL", "HARD", "EXPERT")])


def event_boosters(groups, src):
    return [dict(type="colors" if color else "logos", rate=rate,
                 items=[_color(t) if color else _band(*t, src) for t in targets])
            for (color, rate), targets in groups]


def _event(view, row, record, src, locale, all_attribute=''):
    sheet, schedule = view.activity_sheet, row.schedule
    start, end = times(schedule)
    base = dict(id=record.id if record else schedule.identity.split()[-1],
                title=_title(record, locale) if record else view.title,
                originalTitle=record.names.get("ja") if record else view.title,
                mode=mode(record), zone=zone(sheet), server=sheet.server, start=start, end=end,
                status=status(schedule) if sheet.has_status and not sheet.stale else "")
    if view.layout == "list":
        boosters = event_boosters(shared_targets(record), src)
        return dict(base, banner=src(record.image_url), boosters=boosters, cards=_event_cards(record, src))
    tracks = [_track(song, src, record.event_type_id, all_attribute)
              for song in record.trial_songs or record.challenge_songs] if record else []
    tracks.extend(dict(id=r.song_id, title=r.title, cover=src(r.image_url), regular="", event="", levels=[])
                  for r in view.rows if r.kind == "song")
    links = []
    if record:
        for f in facts(record, "卡池"):
            if f.group == "关联卡池":
                links.append(dict(id=f.gacha_id, title=f.title, category=CATEGORY.get(f.gacha_category, ""),
                                  banner=src(f.image_url), start=_date(stamp(f.gacha_start_at, sheet.offset)),
                                  end=_date(stamp(f.gacha_end_at, sheet.offset))))
    return dict(base, tracks=tracks, pools=links, banner=src(view.hero_url or (record.image_url if record else "")),
                rewards=_rewards(record, src) if record else [], tables=_bonus_tables(record, src) if record else [])


def _pool_header(record, row, src, locale, stale, offset):
    state = {"时间窗内": "开放中", "尚未开始": "未开始", "已结束": "已结束"}.get(row.schedule.status, "")
    return dict(id=record.id, title=_title(record, locale),
                type="免费十连" if record.free_ten else CATEGORY.get(record.category, ""),
                limited=record.limited, banner=src(record.image_url), state="" if stale or row.schedule.stale else state,
                **_period(record, offset))


def _pool_face(faces, kind, ident, src, locale, image="", rarity=None):
    face = faces.get((kind, ident))
    number = face.rarity if face and face.rarity else rarity
    return dict(kind=_KINDS[kind], id=ident, name=_title(face, locale) if face else "",
                src=src((face.image if face else "") or image), rarity=number, grade=RARITY.get(number),
                attr=ATTRIBUTE_MARK.get(face.attribute) if face else None)


def _lineup(pool, sheet, faces, src, locale):
    ticket = pool.category == "ticket"
    sections, others = split_lineup(pool, sheet)
    groups, rest = defaultdict(list), defaultdict(list)
    for title, prizes in sections:
        for p in prizes:
            face = _pool_face(faces, p.card.resource_type, p.card.id, src, locale, rarity=p.rarity)
            prob = "" if ticket or not pool.show_prize_ratio else percent(p.rate)
            if title:
                face["pickupTitle"] = title
            groups[face["kind"], p.rarity, prob].append(dict(face, up=p.card in pool.pickup_cards, prob=prob))
    for p in others:
        face = _pool_face(faces, p.card.resource_type, p.card.id, src, locale, rarity=p.rarity)
        rest[face["kind"], p.rarity].append(face)
    lineup = dict(picks=list(groups.values()), rest=list(rest.values()))
    if sheet.pickup_groups:
        lineup["pickupTitles"] = [title for title, _ in sections]
        lineup["picks"].sort(key=lambda group: group[0]["kind"])
    return lineup


def _offer(o, offset):
    return dict(cost=o.cost, limit=o.limit, count=o.quantity, reset=o.reset_type, **_period(o, offset))


def _shop(pool, sheet, faces, src, locale, offset):
    groups = defaultdict(list)
    visible = shop_offers(pool)
    for o in visible:
        if o.currency_type == 7:
            if o.reward_type in _LANES:
                item = _pool_face(faces, o.reward_type, o.reward_id, src, locale, o.image_url)
            elif o.reward_type == 7:
                item = dict(id=o.reward_id, kind="GachaPoint", name="招募点数", src="")
            else:
                item = dict(id=o.reward_id, kind=_KINDS.get(o.reward_type, ""), name=o.title, src=src(o.image_url))
            groups[o.currency_type, o.shop_id, dates(o, offset)].append(dict(item, **_offer(o, offset)))
        elif o.currency_type == 1:
            pools = [t for t in sheet.tickets if t.ticket_id == o.reward_id and o.ticket_pool_id in (None, t.id)]
            for t in pools or [None]:
                name = _title(t, locale).split(" SP贴纸交换所招募券专用 ")[-1].removesuffix("招募") if t else o.title
                groups[o.currency_type, o.shop_id, dates(o, offset)].append(dict(
                    id=t.id if t else None, kind="Ticket", src=src(o.image_url or (t.ticket_image if t else "")),
                    name=name.replace("SSR", "SSR "), useBy=_period(t, offset)["end"] if t else "", **_offer(o, offset)))
    compact = compact_shop(pool, visible)
    shops = [dict(points=k == 7, goods=values, end=_date(window[1])) for (k, _, window), values in groups.items()]
    # Renderers predating GachaPoint assume every compact entry is a card.
    if compact and any(o.reward_type == 7 for o in visible):
        return dict(shops=shops, compactShop=False, compactPointCards=True)
    return dict(shops=shops, compactShop=compact)


def _ticket(pool, events, src, locale, offset):
    deals = [_offer(o, offset) for o in pool.offers if o.currency_type == 1 and o.reward_id == pool.ticket_id]
    ticket = {}
    if pool.ticket_from_event and pool.ticket_obtain_until:
        label = ""
        if len(events) == 1 and (events[0].notice or events[0]).end_at == pool.ticket_obtain_until:
            event = events[0]
            label = f"第 {event.id} 期" + ("演出试炼" if event.event_type_id == TRIAL_EVENT else "活动")
        ticket = dict(obtain=_date(stamp(pool.ticket_obtain_until, offset)), reward=pool.ticket_reward_count, label=label)
    elif pool.ticket_sale or deals:
        sale = _period(pool.ticket_sale, offset) if pool.ticket_sale else None
        name = _title(pool, locale).removesuffix("招募") + "礼包"
        ticket = dict(sale=sale, deals=deals, name=name)
    elif pool.category == "ticket" and pool.ticket_id:
        ticket = dict(id=pool.ticket_id)
    if ticket:
        ticket["src"] = src(pool.ticket_image)
    return ticket


def _pool(view, src, locale, offset):
    sheet = view.gacha_sheet
    pool, = sheet.records
    faces = {(f.kind, f.id): f for f in sheet.cards}
    show_odds = pool.show_item_odds
    groups = [dict(kind=_KINDS[r.resource_type], count=r.count, rarity=r.rarity,
                   prob="" if not show_odds else percent(Decimal(r.weight) / r.total_weight))
              for r in pool.rates if r.resource_type in _KINDS]
    names = {"メンバーEXP": "成员经验", "スナップEXP": "留影经验", "コイン": "金币"} if locale == "zh" else {}
    items = [dict(id=p.id, kind=_KINDS[p.resource_type], name=names.get(p.title, _title(p, locale)) or f"#{p.id}", src=src(p.image_url),
                  quantity=p.count, prob="" if not show_odds else percent(p.rate)) for p in sorted(pool.items, key=lambda p: -p.id)]
    tens = [d for d in pool.draws if d.count == 10]
    minimum = bool(tens and pool.pickup_cards and "10回目は確定枠" in pool.slot_rule
                   and all(d.guarantee_count == 1 and d.guarantee_rarity == 3 and d.guarantee_type in (1, 4)
                           for d in tens))
    events = [dict(id=a.id, title=_title(a, locale), banner=src(a.image_url), **_period(a, offset)) for a in sheet.events
              if pool.category != "ticket" or pool.ticket_from_event]
    draws = [dict(drawCount=d.count, price=d.price, resetType=d.reset_type, limitCount=d.limit) for d in pool.draws]
    return dict(_pool_header(pool, view.rows[0], src, locale, sheet.stale, offset), category=pool.category, items=items,
                showPrizeRatio=pool.show_prize_ratio, singleDrawRates=pool.single_draw_rates,
                draws=draws, freeTen=pool.free_ten, minimum=minimum, events=events, groups=groups, campaign=pool.ticket_from_event,
                hideMix=bool(pool.category == "ticket" and pool.pool_size and pool.pool_size.all_ssr),
                ticket=_ticket(pool, sheet.events, src, locale, offset),
                **_lineup(pool, sheet, faces, src, locale), **_shop(pool, sheet, faces, src, locale, offset))


def _selection_date(label, locale):
    if locale == "ja":
        return label.replace("截至", "～").replace("起", "～").replace("不限日期", "全期間")
    if locale == "en":
        label = re.sub(r"(\d+)年(?=\d)", r"\1-", label).replace("年", "").replace("月", "")
        return (label.replace("截至", "≤ ").replace("不限日期", "All dates").replace("、", ", ")
                .replace("起", " onward"))
    return label


def build_event_gacha(view: InfoView, art, locale="zh") -> HtmlSheet | None:
    """Use only this view's selection. Catalog-only pool details are text replies."""
    sheet = view.activity_sheet or view.gacha_sheet
    if not sheet or not view.rows:
        return None
    directory = view.layout == "list"
    if view.gacha_sheet and not directory and (
        not sheet.records or "detail" not in sheet.records[0].available_relations
    ):
        return None
    assets, paths = {}, {}

    def src(url):
        if not url:
            return ""
        if url not in paths:
            data = art(url)
            if data:
                path = "/live/" + sha256(data).hexdigest() + ".png"
                assets[path] = data
                paths[url] = path
            else:
                paths[url] = ""
        return paths[url]

    slug = "event" if view.activity_sheet else "gacha"
    model = dict(locale=locale, list=directory, dateLabel=_selection_date(sheet.date_label, locale))
    if view.activity_sheet:
        model["utcOffset"] = f"{sheet.offset:+03d}:00"
    if view.gacha_sheet:
        region, offset = recruitment_zone(view.gacha_sheet)
        model.update(server=region.label, zone=region.zone_label, utcOffset=f"{offset:+03d}:00")
    if directory:
        entries = zip(sheet.records, view.rows, strict=True)
        if view.activity_sheet:
            model.update(heading=view.title.split(" · ")[-1].removesuffix("列表"),
                         entries=[_event(view, row, r, src, locale) for r, row in entries])
        else:
            faces = {(f.kind, f.id): f for f in sheet.cards}
            pools = []
            for r, row in entries:
                header = _pool_header(r, row, src, locale, sheet.stale, offset)
                header["picks"] = [_pool_face(faces, ref.resource_type, ref.id, src, locale)
                                   for ref in sorted(set(r.pickup_cards))]
                pools.append(header)
            model.update(heading=sheet.heading, entries=pools)
    elif view.activity_sheet:
        record = sheet.records[0] if sheet.records else None
        all_attribute = ''
        if record and record.event_type_id == CHALLENGE_EVENT and any(
            song.attribute == 99 for song in record.challenge_songs
        ):
            # The renderer only permits paths under its own template or /live.
            # Reuse the verified song asset, not an invented or duplicated icon.
            mark = icon('song/assets/attr99.png', (68, 68))
            if mark is not None:
                with mark:
                    all_attribute = register_artwork(assets, mark, source='event all attribute')
        model["detail"] = _event(view, view.rows[0], record, src, locale, all_attribute)
    else:
        model["detail"] = _pool(view, src, locale, offset)
    wide = directory or bool(view.activity_sheet)
    return HtmlSheet(slug, model, assets, 720 if wide else 520, 2 if wide else 3)
