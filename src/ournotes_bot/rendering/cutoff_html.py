# L3
# Input: Captured song or arena boards, their comparison windows and scoped artwork loaders.
# Output: One roster model per image, shared by HTML and Pillow.
# Pos: Rendering / Regular leaderboards.
# Effects: Bounded optional artwork reads. No ranking or player history reads.
"""A board owns its observations, positions, profiles and scale."""
from io import BytesIO

from PIL import Image

from ..domain.regions import REGIONS
from .catalog_layout import card_level
from .haneoka_theme import ATTRIBUTE_MARK, RARITY
from .html_sheet import HtmlSheet
from .night_board import rank_suffix
from .ranking_header import decorate_event
from .ranking_insights import artwork
from .ranking_profiles import profile_budget, roster_profiles
from .ranking_html_assets import attach, region_hours, resolve


def _slots(detail):
    result = {}
    for item in detail.get("cards", ()):
        slot = item.get("slot")
        if type(slot) is not int or not 0 <= slot < 5 or slot in result:
            return {}
        result[slot] = item
    return result


def _card(item, key, catalog, art):
    identity = item.get(key + "CardId")
    if type(identity) is not int or identity <= 0:
        return None
    rank = item.get(key + "Rank")
    entry = {"id": identity, "rank": rank if type(rank) is int and 0 <= rank <= 5 else None}
    card = catalog.get(identity)
    if card:
        progress = rank if key == "support" else item.get(key + "AwakeCount")
        entry.update(art=art.get(card.thumbnail_url), rarity=RARITY.get(card.rarity),
                     attr=ATTRIBUTE_MARK.get(card.card_type), level=card_level(card, item.get(key + "Exp"), progress))
    return entry


def _exact(value):
    """A decimal string survives the renderer's JSON parser above JS safe integers."""
    return str(value) if value is not None and abs(value) >= 2**53 else value


def _requests(details, catalogs):
    # The HTML original uses the game's 384x512 and 512x288 thumbnails for the
    # 78x104 and 104x58 deck cells. The full illustration has another crop.
    requests = {}
    for detail in details:
        items = [(0, detail.get("favoriteMemberCardId"))]
        for pair in _slots(detail).values():
            items.extend(((0, pair.get("memberCardId")), (1, pair.get("supportCardId"))))
        for kind, identity in items:
            card = catalogs[kind].get(identity)
            if card and card.thumbnail_url:
                requests[card.thumbnail_url] = (512, 288) if kind else (384, 512)
    return requests


def _roster_art(files, requests, load, compact):
    if not compact or not load:
        return resolve(files, requests, load)

    def small(url, size):
        # The encoded loader returns source bytes. Keep at least twice the
        # deck cell resolution without decoding full-size cards in Chromium.
        target = {(384, 512): (168, 224), (512, 288): (208, 117)}.get(size, size)
        raw = load(url, target)
        if not isinstance(raw, bytes):
            return raw
        with Image.open(BytesIO(raw)) as art:
            if art.width <= target[0] and art.height <= target[1]:
                return raw
            art.thumbnail(target, Image.Resampling.LANCZOS)
            buffer = BytesIO()
            art.save(buffer, 'WEBP', quality=92, method=2)
            return buffer.getvalue()

    return resolve(files, requests, small)


def _thumbnails(detail):
    return tuple((detail.get("profileCard") or {}).get("thumbnailUrls", ()))


def _identity(detail, catalogs, art):
    member, support = catalogs
    rank_exp = detail.get("rankExp")
    level = None
    if member and type(rank_exp) is int:
        curve = next(iter(member.values())).catalog.get("player_levels", ())
        level = max((v["rank"] for v in curve if v["exp"] <= rank_exp), default=None)
    slots = _slots(detail)
    cards = []
    if slots:
        for i in range(5):
            item = slots.get(i, {})
            cards.append({"member": _card(item, "member", member, art),
                          "support": _card(item, "support", support, art)})
    power = detail.get("totalPower")
    return dict(playerLevel=level, totalPower=power if type(power) is int and power > 0 else None,
                favorite=_card(detail, "favoriteMember", member, art), cards=cards)


def _changes(stats, position):
    row = stats.rows.get(position) if stats else None
    return dict(previous=row.previous if row else None, best=row.best if row else None,
                entry=row.entry if row else "", gains=[_exact(v) for v in row.gains] if row else [None] * 12)


def _clock(stats, observed):
    return dict(observed=observed, priorStamp=stats.prior_stamp if stats else None,
                endAt=stats.observed if stats else observed, step=stats.step if stats else None)


def _sheet(model, files):
    count = len(model["boards"])
    dense = len(model["positions"]) > 40
    columns = (3 if count == 3 else min(2, count)) if dense and not model.get("grouped") else 1
    if model.get("grouped") and model["mode"] == "overview":
        columns = count
    model.update(columns=columns, dense=dense)
    width = (1584 if dense else 1680) if columns == 1 else 3200 if columns == 2 else 4816
    if model.get("grouped") and columns > 1:
        width = columns * 1680 + (columns - 1) * 24
    # Cap the first browser raster near the area that survives the final
    # chat byte budget. Match the renderer's 1/64 DPR grid to avoid resampling.
    rows = len(model["positions"])
    groups = (count + columns - 1) // columns
    height = 512 + groups * (180 + rows * (174 if dense else 220))
    height += model.get("insightHeight", 0)
    height += sum(max(b.get("insightHeight", 0) for b in model["boards"][i:i + columns])
                  for i in range(0, count, columns))
    scale = min(1, round(64 * (36_000_000 / (width * height)) ** .5) / 64)
    return HtmlSheet("cutoff", model, files, width, scale)


def _profile_order(rows, target):
    """Prioritize downloads near the selected rank without reordering the board."""
    if target is not None:
        rows = sorted(rows, key=lambda item: abs(item[0] - target))
    return (reference for _, reference in rows)


def _event_page(answer, boards, *, assets, load, server_label, catalogs, catalog,
                song_bands, load_profile, pages, budget):
    event = answer.event
    ranks = answer.ranks
    files = {}
    details = [[b.player_detail(p) or {} for p in ranks] for b in boards]
    compact = len(ranks) * len(boards) >= 96

    def observation(board):
        stamp = getattr(board, "observed_ms", None) or board.fetched_ms
        if stamp:
            return (board.source, getattr(board, "provider", None) or "", event.event_id, stamp)
        return None

    rows = ((p, (b.player_id(p), observation(b), _thumbnails(d)))
            for b, group in zip(boards, details) for p, d in zip(ranks, group))
    references = _profile_order(rows, answer.request.target_rank)
    requests = _requests((d for group in details for d in group), catalogs)
    art, profiles = roster_profiles(files, event.server, references, load_profile, compact,
                                    lambda: _roster_art(files, requests, load, compact), budget)
    region = REGIONS[event.server]
    model = {
        "event": {"id": event.event_id, "title": event.title, "start": event.start_ms,
                  "end": event.end_ms, "state": answer.event_status_label, "active": event.status == "nowOn",
                  "banner": attach(files, assets.get(event.banner)) if event.banner else None},
        "region": server_label, "server": event.server, "timezone": region.zone_label, "zone": region_hours(region),
        "arena": False, "pages": pages, "filter": answer.request.dates.label if answer.request.dates else "",
        "positions": list(ranks), "selection": answer.request.target_rank, "boards": [],
        "mode": {"near": "near", "range": "list", "trend": "overview", "discrete": "detail"}[answer.request.mode],
    }
    decorate_event(model["event"], catalog, event.server, event.source, event.metadata_version, files, load)
    for board, group in zip(boards, details):
        total = board is answer.total
        points = answer.request.board_scope == "points"
        stats = answer.movement(board)
        song = None
        if not total and not points:
            jacket = board.song.jacket
            song = {"id": board.song.music_id, "title": board.song.title or f"曲目 {board.song.music_id}",
                    "band": (song_bands or {}).get(str(board.song.music_id)),
                    "cover": attach(files, assets.get(jacket)) if jacket else None}
        observed = getattr(board, "observed_ms", None) or board.fetched_ms
        rows = []
        saved = answer.missing_history(board)
        history = artwork((saved,), files) if saved else {}
        if history:
            model['hasInsights'] = True
        if saved and not any(board.score(p) is not None for p in ranks):
            model["boards"].append(dict(title=song["title"] if song else "总榜", song=song, rows=[],
                                        status="", **_clock(None, None), **history))
            continue
        if reason := answer.unavailable_song(board):
            label = "数据已过期" if reason == "stale" else "暂未获取"
            model["boards"].append(dict(title=f"{label}　{song['title']}", song=song, rows=[],
                                        status="", **_clock(None, None)))
            continue
        for p, detail in zip(ranks, group):
            score = board.score(p)
            rank = board.display_ranks[p - 1] if p <= len(board.display_ranks) else None
            rows.append(dict(position=p, rank=rank, suffix=rank_suffix(rank),
                             profileId=board.player_id(p), name=board.player_name(p) or "",
                             score=_exact(score), abnormal=answer.abnormal_score(board, score),
                             gap=_exact(answer.gap(board, p)), thumbnail=profiles.get((board.player_id(p), _thumbnails(detail))),
                             **_changes(stats, p), **_identity(detail, catalogs, art)))
        model["boards"].append(dict(title="活动积分榜" if points else song["title"] if song else "总榜", song=song, rows=rows,
                                    status="", **_clock(stats, observed), **history))
    model["notes"] = []
    return _sheet(model, files)


def cutoff_sheets(answer, *, assets, load, server_label, display_time=None, timezone_label=None,
                  catalogs=({}, {}), song_bands=None, load_profile=None, catalog=None):
    budget = profile_budget()
    if answer.point_board is not None:
        yield _point_sheet(answer.event, answer.point_board, catalogs, load, load_profile, budget)
        if not answer.boards and not answer.total:
            return
    boards = ((answer.total,) if answer.total else ()) + answer.boards
    visible = [b for b in boards if any(b.score(i) is not None for i in answer.ranks)
               or answer.unavailable_song(b) or answer.missing_history(b)]
    # Standard challenges fit on one sheet, including four full top-100 tables.
    per_page = 4 if len(answer.ranks) > 40 else max(4, 204 // len(answer.ranks))
    count = (len(visible) + per_page - 1) // per_page
    for i in range(count):
        yield _event_page(answer, visible[i * per_page:(i + 1) * per_page], assets=assets, load=load, catalogs=catalogs,
                          catalog=catalog, song_bands=song_bands, server_label=server_label, load_profile=load_profile, budget=budget,
                          pages=f"{i + 1}/{count}" if count > 1 else "")


def _point_sheet(event, result, catalogs, load, load_profile, budget):
    files = {}
    profiles, details = dict(result.profiles), dict(result.details)
    # PT has no score deck. Only the favourite card belongs to the public profile.
    requests = _requests((dict(d, cards=[]) for d in details.values()), catalogs)
    refs = ((r.position, (profiles.get(r.position), ('points', event.event_id, r.observed_ms),
                         _thumbnails(details.get(r.position, {})))) for r in result.rows)
    art, photos = roster_profiles(files, event.server, _profile_order(refs, result.target), load_profile,
                                  False, lambda: resolve(files, requests, load), budget)
    players = {}
    for row in result.rows:
        p = row.position
        info = details.get(p, {})
        uid = profiles.get(p)
        players[p] = dict(profileId=uid, name=row.name or "", rank=row.rank,
                          thumbnail=photos.get((uid, _thumbnails(info))),
                          **_identity(dict(info, cards=[]), catalogs, art))
    if result.lines:
        from .point_lines import point_sheet
        return point_sheet(event, result.lines, players, files)
    from .arena_panels import position_summary

    region = REGIONS[event.server]
    heading, changes = position_summary(result, event.server, event.end_ms, event=True)
    rows = []
    for row in result.rows:
        gap, gains = changes[row.position]
        rows.append(dict(position=row.position, suffix=rank_suffix(row.rank), **players[row.position],
                         score=_exact(row.ap), gap=_exact(gap), gains=[_exact(v) for v in gains]))
    board = dict(title="累计 PT", rows=rows, song=None, status="")
    return _sheet(dict(arena=True, eventPoints=True, pages="", filter="", **heading,
                       event=dict(id=event.event_id, title=event.title, start=event.start_ms, end=event.end_ms),
                       server=event.server, region=region.label, zone=region_hours(region), timezone=region.zone_label,
                       positions=[r.position for r in result.rows], selection=result.target, boards=[board],
                       mode={"lines": "detail", "board": "list"}.get(result.view, result.view), notes=[]), files)


def build_cutoff(answer, **options) -> HtmlSheet | None:
    return next(cutoff_sheets(answer, **options), None)


def _league_assets(views, files, load, load_profile, compact):
    from itertools import zip_longest

    requests, queues = {}, []
    for view in views:
        sheet = view.arena
        result = sheet.standings
        players = dict(sheet.players)
        catalogs = sheet.card_catalogs or ({}, {})
        details = ({**(a.favorite or {}), "cards": a.cards} for a in players.values())
        requests.update(_requests(details, catalogs))
        for player in players.values():
            if player.avatar:
                requests.setdefault(player.avatar, (260, 260))
            if player.attribute and not catalogs[0]:
                requests[player.attribute] = (68, 68)
        rows = ((r.position, (players[r.position].profile_id, ("arena", result.season_id, r.observed_ms)
                              if r.observed_ms else None, players[r.position].thumbnails))
                for r in result.rows if r.position in players)
        queues.append(list(_profile_order(rows, result.target)))
    # Share one deadline and interleave priorities so a cold cache serves every league.
    references = (ref for group in zip_longest(*queues) for ref in group if ref)
    return roster_profiles(files, views[0].arena.region, references, load_profile, compact,
                           lambda: _roster_art(files, requests, load, compact), budget=profile_budget())


def _league(view, files, art, profiles, clocks, window):
    from .arena_panels import solo_summary
    from .ranking_insights import artwork, overview_artwork
    from .night_assets import icon

    sheet = view.arena
    result = sheet.standings
    region = REGIONS[sheet.region]
    band = next((b.name for b in sheet.bands if b.band == result.band), view.subtitle.partition(" · ")[0])
    catalogs = sheet.card_catalogs or ({}, {})
    players = dict(sheet.players)
    details = {p: {**(a.favorite or {}), "cards": a.cards} for p, a in players.items()}
    logo = icon("arena/media/" + ("" if sheet.region == "jp" else "intl-") +
                f"logo-{result.band}.png", (408, 210))
    logo_path = attach(files, logo)
    if logo is not None:
        logo.close()
    heading, changes = solo_summary(sheet, clocks=clocks)
    rows = []
    for row in result.rows:
        p = row.position
        player = players.get(p)
        extra = _identity(details.get(p, {}), catalogs, art)
        if player:
            extra.update(playerLevel=player.level, totalPower=player.power)
            if not extra["favorite"] and player.avatar:
                extra["favorite"] = dict(art=art.get(player.avatar), rarity=RARITY.get(player.rarity),
                                         icon=art.get(player.attribute))
        gap, gains = changes[p]
        rows.append(dict(position=p, rank=row.rank, suffix=rank_suffix(row.rank),
                         profileId=player.profile_id if player else None,
                         name=row.name or "", score=_exact(row.ap), gap=_exact(gap), abnormal=False,
                         thumbnail=profiles.get((player.profile_id, player.thumbnails)) if player else None,
                         previous=row.previous_rank, best=None, entry="", gains=[_exact(v) for v in gains], **extra))
        if row.ahead is not None or row.player_delta is not None:
            rows[-1]['comparisons'] = [v for v in (
                f'距前一位 {row.ahead:,}' if row.ahead is not None else '',
                f'近1小时 {row.player_delta:+,} AP' if row.player_delta is not None else '') if v]
    stamps = sorted({r.observed_ms for r in result.rows if r.observed_ms})
    observed = stamps[-1] if stamps else None
    summary = _clock(None, observed)
    if len(stamps) > 1:
        summary["observedFrom"] = stamps[0]
    board = dict(title=band, song=None, status="", rows=rows, **summary)
    model = {
        "arena": True, "band": result.band, "logo": logo_path, "pages": "", "filter": sheet.date_label,
        **heading,
        "event": {"id": sheet.season, "title": band, "start": sheet.start, "end": sheet.end,
                  "state": sheet.status, "active": sheet.status == "进行中", "banner": None},
        "server": sheet.region, "region": region.label, "zone": region_hours(region), "timezone": region.zone_label,
        "positions": [r.position for r in result.rows], "selection": result.target, "boards": [board],
        "mode": {"lines": "detail", "board": "list"}.get(result.view, result.view), "notes": [],
        **(overview_artwork(result, files, window) if window
           else artwork(result.blocks, files)),
    }
    return model


def build_arena_roster(view, load, load_profile):
    return arena_roster_sheet((view,), load, load_profile)


def arena_roster_sheet(views, load, load_profile):
    """Share one season header, time axis and reply-wide artwork budget."""
    from .arena_panels import overview_window

    files = {}
    window = overview_window(views) if len(views) > 1 else None
    clocks = ([], [])
    compact = sum(len(v.arena.standings.rows) for v in views) >= 96
    art, profiles = _league_assets(views, files, load, load_profile, compact)
    boards = []
    for view in views:
        model = _league(view, files, art, profiles, clocks, window)
        if len(views) == 1:
            return _sheet(model, files)
        board = model['boards'][0]
        board.update(band=model['band'], logo=model['logo'], color=model['color'],
                     insights=model.pop('insights', None), insightHeight=model.pop('insightHeight', 0))
        boards.append(board)
    # The last summary contains the complete span across all displayed leagues.
    model.update(grouped=True, boards=boards, logo=None, band=None, color='#91e8d5',
                 event=dict(model['event'], title=model['title']), hasInsights=True)
    return _sheet(model, files)
