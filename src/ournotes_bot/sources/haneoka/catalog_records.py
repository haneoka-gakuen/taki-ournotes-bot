# L3
# Input: Complete pinned JP Catalog entities/references and separately pinned intl text candidates.
# Output: Existing Song/Card/SupportCard/Skill records with JP values and explicit completeness.
# Pos: Sources / Haneoka Catalog deterministic conversion; see ../L2-2.md.
# Effects/Dependencies: Pure conversion and existing member-summary contracts, no network or QQ.

from __future__ import annotations

from datetime import datetime, timezone
import math
import re

from ...data import Card, Chart, Skill, Song, SupportCard
from .catalog_assets import asset_url, attribute_url
from .catalog_text import (UNKNOWN, LANGUAGES, description, effect_context, language, localized,
                           mechanics, original, references, translated)
from .chart_paths import chart_asset_url
from .live_score import LIVE_TYPES, member_live_projection
from .card_readings import tile_reading
from .member_list_skill import member_leader_projection, member_skill_projection
from .song_traits import SongTraits, MISSIONS, COLORS
from .song_release import availability, music_categories
from .support_list_skill import support_list_skill_copy, support_skill_projection


_JUST_WINDOW_EFFECT = 4004


def integer(value, minimum=0, maximum=2**53 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid Catalog integer")
    return value


def stamp(value):
    if not isinstance(value, list) or not value or value[0] is None:
        return ""
    return datetime.fromtimestamp(integer(value[0]) / 1000, timezone.utc).isoformat()


def identity(row, key, expected):
    if not isinstance(row, dict) or integer(row.get(key), 1) != expected:
        raise ValueError("Catalog entity identity mismatch")


def matching(row, other, id_field, fields):
    return bool(isinstance(other, dict) and row.get(id_field) == other.get(id_field)
                and all(row.get(key) == other.get(key) for key in fields))


def field(row, other, name, matched=True):
    return translated(row.get(name, []), (other or {}).get(name), matched=matched)


def _prepare_skill(jp, other, jp_refs, other_refs):
    matched = False
    try:
        matched = (isinstance(other, dict) and jp.get("id") == other.get("id")
                   and mechanics(jp, jp_refs) == mechanics(other, other_refs)
                   and original(jp.get("description")) == original(other.get("description")))
    except (ValueError, KeyError, TypeError):
        pass
    names = field(jp, other, "skillName", matched)
    templates = field(jp, other, "description", matched)
    # Referenced target names are text too; each carries its own Japanese/raw identity check.
    refs = {**jp_refs, "targets": dict(jp_refs["targets"])}
    if matched:
        for key, row in refs["targets"].items():
            peer = other_refs["targets"].get(key, {})
            refs["targets"][key] = {**row, "name": translated(row.get("name", []), peer.get("name"),
                                                              matched=row.get("raw") == peer.get("raw"))}
    return names, templates, refs


def _skill_description(kind, skill, template, refs, locale, level):
    # Official correction 2026-12-29: Fes leaders 77/78 Lv.2 display 7.25%
    # per teammate, not the rounded F1 reading. Use the same-release value and
    # its exact effect identity; leave the cap, other effects and F1 untouched.
    if kind in ("leader", "leaderSkill") and level == 2 and type(skill.get("id")) is int:
        effect_id = {77: 532, 78: 542}.get(skill.get("id"))
        if effect_id is not None:
            rows = [effect for effect in skill["effects"] if effect.get("level") == level]
            for index, row in enumerate(rows):
                identity = (row.get("effectId"), row.get("effectType"), row.get("effectValue"))
                if identity == (effect_id, 1500, 725) and all(type(value) is int for value in identity):
                    token = rf"(\{{\s*effects\[{index}\]\.value\s*/\s*100\s*:F)1(\s*\}})"
                    template = re.sub(token, r"\g<1>2\g<2>", template)
    return description(template, effect_context(skill, refs, locale, level))


def _render_skill(kind, jp, prepared, level):
    names, templates, refs = prepared
    descriptions, complete, chinese_language = {}, True, "ja/en"
    for locale, index in LANGUAGES.items():
        selected = next((i for i in (index, 0, 1) if i < len(templates) and templates[i].strip()), None)
        if selected is None:
            descriptions[locale], complete = UNKNOWN, False
            continue
        actual_locale = next((key for key, i in LANGUAGES.items() if i == selected), "ja")
        try:
            value, valid = _skill_description(kind, jp, templates[selected], refs, actual_locale, level)
        except (ValueError, KeyError, TypeError, IndexError):
            value, valid = UNKNOWN, False
        if not valid and selected != 0 and templates and templates[0]:
            selected = 0
            try:
                value, valid = _skill_description(kind, jp, templates[0], refs, "ja", level)
            except (ValueError, KeyError, TypeError, IndexError):
                value, valid = UNKNOWN, False
        descriptions[locale] = value
        if locale == "zh" and selected == 3:
            chinese_language = "zh"
        complete &= valid
    return Skill(kind, language(names) or "技能", descriptions["zh"],
                 {"name": localized(names), "description": descriptions}), complete, chinese_language


def skill_record(kind, jp, other, jp_refs, other_refs, level=5):
    return _render_skill(kind, jp, _prepare_skill(jp, other, jp_refs, other_refs), level)


def _conditional_levels(fact, skill, refs, row, band_ids, levels):
    """Use each level's actual effects only when all five describe the same condition."""
    if not fact or not all(valid for _, valid, _ in levels):
        return ()
    kind = fact.kind
    if not (fact.teammate_limit or kind == "liveSkill" and fact.band_id
            or kind == "gekisouSkill" and fact.effect == "纯团"
            or fact.song_bonus or fact.perfect_counts
            or fact.band_id and fact.effect in ("转G", "免伤", "保连", "回槽")):
        return ()

    def project(level):
        if kind == "leaderSkill":
            result = member_leader_projection(skill, refs, row, band_ids, level=level)
            return result[0] if result else None
        if kind in ("supportSkill", "gekisouSupportSkill"):
            return support_skill_projection(kind, skill, refs, level=level)
        bands = None
        if kind == "liveSkill":
            _, bands, summary = member_live_projection(skill, refs, level=level)
            if not summary:
                return None
        return member_skill_projection(kind, skill, refs, bands, level=level)[0]

    def shape(entry):
        return (entry.kind, entry.id, entry.effect, entry.mission, entry.band_id, entry.targets,
                entry.stats, entry.teammate_limit, entry.unit)

    series = tuple(project(level) for level in range(1, 5)) + (fact,)
    return series if all(entry and shape(entry) == shape(fact) for entry in series) else ()


def level1(row, progression, support):
    name = "supportCard" if support else "memberCard"
    levels = [r for r in progression.get(name + "Levels", [])
              if r.get("group") == row.get(name + "LevelGroup") and r.get("level") == 1]
    ranks = [r["raw"] for r in progression.get(name + "Ranks", [])
             if r["raw"].get("_group") == row.get(name + "RankGroup") and r["raw"].get("_rank") == 1]
    if len(levels) != 1 or len(ranks) != 1:
        return None
    values = []
    for field_name, rate in (("performance", "performanceRate"), ("technique", "technicRate"), ("visual", "visualRate")):
        base = integer(row["stat"][field_name])
        factor = integer(levels[0][rate]) + (0 if support else integer(ranks[0]["_" + rate]))
        value = base * factor // 10000
        values.append(value / 100 if support else value)
    return values


def category(kind, skill):
    if kind in {"gekisouSkill", "gekisouSupportSkill"}:
        return MISSIONS.get(skill.get("gekisouMissionType"))
    if kind == "leaderSkill":
        return None
    kinds = {e.get("effectType") for e in skill.get("effects", []) if e.get("level") == 5}
    # Explicit effect IDs, not Japanese prefixes or artwork; unknown mechanics stay unknown.
    score_types = {2000, 2004}
    if kind == "supportSkill":
        if kinds == {3003}:
            return "life_guard"
        # SNAP #76 applies score increases at cumulative PERFECT thresholds.
        score_types.add(2001)
    if kinds and kinds <= score_types:
        return "score"
    return LIVE_TYPES.get(next(iter(kinds))) if len(kinds) == 1 else None


def summary_skill(skill):
    # Entity batches emit integral seconds as JSON 5; the original skill resource
    # emits 5.0. Preserve the same numeric value for the existing strict fingerprint.
    effects = []
    for effect in skill["effects"]:
        raw = dict(effect.get("raw", {}))
        if "_activationTimeSecond" in raw:
            raw["_activationTimeSecond"] = float(raw["_activationTimeSecond"])
        item = {**effect, "raw": raw}
        if "activationTimeSecond" in item:
            item["activationTimeSecond"] = float(item["activationTimeSecond"])
        effects.append(item)
    return {**skill, "effects": effects}


def visibility(row, resource):
    """Only validated formal rows may supply card details, artwork or playable files."""
    if row is None:
        return "hidden"
    marker = row.get("__contentPreview", False)
    if type(marker) is not bool:
        raise ValueError("unknown Catalog visibility")
    if not marker:
        return "formal"
    if resource in ("cards", "support-cards"):
        if ("raw" in row) != ("assetId" in row):
            raise ValueError("card raw identity mismatch")
        if "raw" in row:
            raw = row["raw"]
            key = "cardId" if resource == "cards" else "supportCardId"
            if (not isinstance(raw, dict) or integer(raw.get("_id"), 1) != row[key]
                    or integer(raw.get("_assetID"), 1) != integer(row["assetId"], 1)):
                raise ValueError("card raw identity mismatch")
            return "conflict"
    elif resource == "songs" and any("file" in entry for entry in row["difficulty"]):
        from ..errors import ChartDataError
        raise ChartDataError("Conflicting preview chart file")
    return "preview"


def convert(documents, source_identity, fetched_at, *, stale=False, activities=(), zone=None):
    server = source_identity.get("server", "jp")
    if server not in {"jp", "intl"}:
        raise ValueError("unsupported catalog region")
    document, other = documents[server], documents["intl"]
    # Early schema-1 caches kept international cards for translations only.
    # Their missing growth tables leave level-one stats unknown.
    if server == "intl" and "progression" not in document:
        document = {**document, "progression": {}}
    refs, other_refs = references(document["skill-reference"]), references(other["skill-reference"])
    release, source_id = source_identity["releaseId"], source_identity["sourceId"]

    def names(resource, key, name, id_field, extra=()):
        row = document[resource].get(str(key))
        if row is None:
            return [], False
        identity(row, id_field, key)
        peer = other[resource].get(str(key))
        return field(row, peer, name, matching(row, peer, id_field, extra)), True

    songs = []
    for key, row in document["songs"].items():
        song_id = integer(int(key), 1)
        identity(row, "musicId", song_id)
        preview = visibility(row, "songs") == "preview"
        peer = other["songs"].get(key)
        matched = matching(row, peer, "musicId", ("bandIds",)) and original(row["musicTitle"]) == original((peer or {}).get("musicTitle"))
        title = field(row, peer, "musicTitle", matched)
        band_ids = row.get("bandIds")
        if band_ids is not None and not isinstance(band_ids, list):
            raise ValueError("invalid song band identity")
        bands = ([names("bands", integer(b, 1), "bandName", "bandId")[0] for b in band_ids]
                 if band_ids else [field(row, peer, "bandName", matched)])
        band = {locale: " / ".join(language(b, locale) or "未知乐队" for b in bands) for locale in LANGUAGES}
        charts, seen = [], set()
        for entry in row["difficulty"]:
            index = integer(entry["difficulty"], 0, 3)
            if index in seen or entry.get("difficultyName") != ("easy", "normal", "hard", "expert")[index]:
                raise ValueError("invalid chart difficulty")
            seen.add(index)
            display = entry.get("displayLevel", entry["playLevel"])
            if type(display) not in (int, float) or not 0 < display < 100:
                raise ValueError("invalid chart level")
            note_count = entry.get("noteCount")
            if note_count is not None:
                integer(note_count, 0, 1_000_000)
            # Public previews expose levels before any playable score exists.
            if preview:
                chart_file = ""
            else:
                chart_file = chart_asset_url(entry.get("file"), release, server)
            charts.append(Chart(("EASY", "NORMAL", "HARD", "EXPERT")[index], integer(entry["playLevel"], 1, 99),
                                float(display), note_count, chart_file))
        if seen != {0, 1, 2, 3}:
            raise ValueError("incomplete song difficulties")
        color = row.get("musicType")
        missions = (row.get("gekisou") or {}).get("missionTypes")
        if type(color) is not int or color not in COLORS:
            color = None
        if not isinstance(missions, list) or not missions or any(type(m) is not int or m not in MISSIONS for m in missions):
            missions = None
        credits = {name: field(row, peer, name, matched) for name in ("composer", "lyricist", "arranger")}
        charts.sort(key=lambda c: ("EASY", "NORMAL", "HARD", "EXPERT").index(c.difficulty))
        songs.append(Song(song_id, language(title), tuple(dict.fromkeys(t for t in title if t)), band["zh"],
                          *(language(credits[n]) for n in ("composer", "lyricist", "arranger")),
                          stamp(row.get("publishedAt")), asset_url(row["jacketUrl"], release),
                          tuple(charts),
                          {"title": localized(title), "band": band, **{k: localized(v) for k, v in credits.items()}},
                          SongTraits(color, tuple(MISSIONS[m] for m in missions) if missions else None, stale, release, source_id,
                                     attribute_url(document.get("ui-marks", {}), color, release, server)),
                          {**song_visual_fields(row,document,release),
                           **availability(row, charts, document.get('events', {}), activities, zone=zone, server=server),
                           'chart_source': {
                              'identity': dict(source_identity),
                              'song': {**{key:row[key] for key in ('musicId','musicTitle','jacketUrl')},
                                       'difficulty':[{key:entry.get(key) for key in ('difficulty','difficultyName','scoreId','playLevel','noteCount','file')}
                                                     for entry in row['difficulty']]}}}))

    member_refs = None
    try:
        from .haneoka_members import reference_index
        member_refs = reference_index(document["skill-reference"], document["bands"])
    except (KeyError, ValueError, TypeError):
        pass
    cards, supports = [], []
    # Shared only inside this conversion. Build on first use so unreferenced
    # rows and unreleased cards still go through the same visibility checks.
    player_levels = None
    level_curves = {}
    for support, resource, id_field in ((False, "cards", "cardId"), (True, "support-cards", "supportCardId")):
        for key, row in document[resource].items():
            card_id = integer(int(key), 1)
            identity(row, id_field, card_id)
            if visibility(row, resource) != "formal":
                continue
            raw = row.get("raw", {})
            if raw.get("_id") != card_id or raw.get("_assetID") != row.get("assetId"):
                raise ValueError("card raw identity mismatch")
            asset_id = integer(row.get("assetId"), 1)
            directory, prefix = ("SupportCard", "snap") if support else ("MemberCard", "member")
            for size in ("full", "thumbnail"):
                expected = f"/assets/{server}/Assets/AddressableResources/{directory}/{asset_id}/{prefix}_{size}.png"
                if row["images"][size] != expected:
                    raise ValueError("card image identity mismatch")
            peer = other[resource].get(key)
            linked = (visibility(peer, resource) == "formal" and
                      matching(row, peer, id_field, ("assetId", "characterIds" if support else "characterId")))
            title = field(row, peer, "prefix", linked)
            char_ids = row.get("characterIds") if support else [row.get("characterId")]
            if not isinstance(char_ids, list) or not char_ids or len(char_ids) != len(set(char_ids)):
                raise ValueError("invalid character links")
            character_names, band_names, band_ids, links_ready = [], [], [], True
            for cid in char_ids:
                cid = integer(cid, 1)
                char, valid = names("characters", cid, "characterName", "characterId", ("bandId",))
                character_names.append(char)
                links_ready &= valid and bool(language(char))
                band_id = document["characters"].get(str(cid), {}).get("bandId")
                if band_id is not None and band_id not in band_ids:
                    band_id = integer(band_id, 1)
                    band_ids.append(band_id)
                    bnames, valid = names("bands", band_id, "bandName", "bandId")
                    band_names.append(bnames)
                    links_ready &= valid
            skills, evidence, skill_languages, cats = [], [], {}, {"live": [], "gekisou": []}
            complete = True
            compact_skills = []
            list_skill_copy = {}
            member_leader_type = None
            skill_levels = []
            conditional_levels = {}
            skill_icons = []
            tile_readings = []
            live_score_bands = None
            live_score_summary = ""
            just_window_by_skill = []
            slots = {}
            resolved = row.get("resolvedSkills", {})
            peer_resolved = (peer or {}).get("resolvedSkills", {}) if linked else {}
            if support:
                kinds = (("support", "supportSkill", "_supportSkillId"), ("gekisouSupport", "gekisouSupportSkill", "_gekisouSupportSkillId"))
            else:
                kinds = (("leader", "leaderSkill", "_leaderSkillID"), ("live", "liveSkill", "_liveSkillID"), ("gekisou", "gekisouSkill", "_gekisouSkillID"))
            for slot_name, kind, raw_field in kinds:
                category_key = "gekisou" if "gekisou" in kind else "live"
                slot_values = [raw.get(raw_field + suffix) for suffix in ("01", "02")] if support else [raw.get(raw_field)]
                slots[kind] = slot_values
                if any(type(v) is not int or v < 0 for v in slot_values):
                    complete = False
                    if kind != "leaderSkill":
                        cats[category_key].append(None)
                    continue
                values = resolved.get(slot_name, []) if support else [resolved.get(slot_name)]
                peers = peer_resolved.get(slot_name, []) if support else [peer_resolved.get(slot_name)]
                by_id = {v["id"]: v for v in values if isinstance(v, dict)}
                peer_by_id = {v["id"]: v for v in peers if isinstance(v, dict)}
                if len(by_id) != len([v for v in values if isinstance(v, dict)]):
                    raise ValueError("duplicate resolved skill")
                if set(by_id) != {v for v in slot_values if v}:
                    complete = False
                    if kind != "leaderSkill":
                        cats[category_key].append(None)
                elif kind == "leaderSkill" and slot_values == [0]:
                    member_leader_type = ""
                for skill_id in slot_values:
                    if not skill_id:
                        continue
                    skill = by_id.get(skill_id)
                    if skill is None:
                        continue
                    prepared = _prepare_skill(skill, peer_by_id.get(skill_id), refs, other_refs)
                    converted, valid, lang = _render_skill(kind, skill, prepared, 5)
                    complete &= valid
                    skills.append(converted)
                    from .visual_skill_contracts import summary as reviewed_summary, automatic_summary
                    levels = [_render_skill(kind, skill, prepared, lv) for lv in range(1, 5)]
                    levels.append((converted, valid, lang))
                    short = reviewed_summary(skill, refs) or automatic_summary(levels)
                    cat = category(kind, skill)
                    fact = None
                    if kind == "liveSkill":
                        live_categories, live_score_bands, live_score_summary = member_live_projection(skill, refs)
                        cats["live"].extend(live_categories)
                        if not valid:
                            live_score_bands, live_score_summary = None, ""
                        if live_score_summary:
                            short = automatic_summary(levels) or {"automatic": True, "levels": {}}
                            short["levels"]["5"] = live_score_summary.replace("；", "\n")
                    elif kind == "leaderSkill":
                        projected = member_leader_projection(skill, refs, row, band_ids)
                        if projected is not None:
                            fact, list_copy = projected
                            member_leader_type = next((key for key, _ in fact.targets if key != "同团"), "")
                            if valid and list_copy:
                                list_skill_copy[kind] = list_copy
                    else:
                        cats[category_key].append(cat)
                    if kind == "gekisouSupportSkill" and cat == "JUST":
                        effect_types = {e.get("effectType") for e in skill.get("effects", []) if e.get("level") == 5}
                        expands = None
                        if effect_types and all(type(value) is int and value > 0 for value in effect_types):
                            expands = _JUST_WINDOW_EFFECT in effect_types
                        just_window_by_skill.append(expands)
                    if support and valid:
                        fact = support_skill_projection(kind, skill, refs)
                    song_target = fact and fact.song_bonus
                    if support and valid and (lang == "zh" or song_target):
                        band = language(band_names[0]) if links_ready and len(band_names) == 1 else ""
                        if song_target:
                            target, _ = names("bands", fact.band_id, "bandName", "bandId")
                            band = language(target)
                        list_copy = support_list_skill_copy(kind, converted.description, band, fact)
                        if list_copy:
                            short = {**short, "list_copy": list_copy}
                    if not support and valid and kind != "leaderSkill":
                        fact, list_copy = member_skill_projection(
                            kind, skill, refs,
                            live_score_bands if live_score_summary else None,
                        )
                        if list_copy:
                            list_skill_copy[kind] = list_copy
                    if valid and fact and [i for i in slot_values if i] == [skill_id]:
                        series = _conditional_levels(fact, skill, refs, row, band_ids, levels)
                        if series:
                            conditional_levels[kind] = series
                    reading = tile_reading(kind, skill, refs, live_score_bands, fact=fact) if valid else None
                    tile_readings.append(reading)
                    compact_skills.append(short)
                    skill_levels.append([entry[0].localized['description'] for entry in levels])
                    skill_icons.append(asset_url(skill['icon'],release) if skill.get('icon') else '')
                    skill_languages[kind] = lang
                    evidence.append({"kind": kind, "id": skill_id, "name_ja": language(skill["skillName"], "ja"),
                                     "category": cat, "fact": fact if valid else None})
            for name in cats:
                cats[name] = list(dict.fromkeys(cats[name])) or (["not_applicable"] if complete else [None])
            stats = [integer(row["stat"][name], 0, 100_000_000) for name in ("performance", "technique", "visual")]
            if stats != [raw.get("_" + name + "PowerMax") for name in ("performance", "technic", "visual")]:
                raise ValueError("card stat identity mismatch")
            lv1 = level1(row, document["progression"], support)
            catalog = {"source": "haneoka", "server": server, "release": release, "source_id": source_id, "fetched_at": fetched_at,
                       "acquisition": row.get("type"),
                       "attribute_icon": attribute_url(document.get("ui-marks", {}), row.get("cardType"), release, server),
                       "character_ids": char_ids, "character_links_complete": links_ready, "band_ids": band_ids,
                       "bands": [language(b) for b in band_names], "categories": cats, "skill_evidence": evidence,
                       "skill_languages": skill_languages, "stats_level1": lv1, "skill_slots": slots,
                       "detail_loaded": complete, "detail_stale": stale, "skill_index_complete": complete}
            if conditional_levels:
                catalog["conditional_skill_levels"] = conditional_levels
            if support:
                if True in just_window_by_skill:
                    catalog["just_window_expand"] = True
                elif None not in just_window_by_skill and None not in cats["gekisou"]:
                    catalog["just_window_expand"] = False
            # Capture presentation references with the same release as the card.
            # Renderers must not look up mutable character ordering or skill data.
            people = []
            for ident in char_ids:
                person = document['characters'].get(str(ident))
                if person:
                    person_names, _ = names('characters', ident, 'characterName', 'characterId')
                    people.append({'id': ident, 'name': localized(person_names),
                                   'band': person.get('bandId'), 'order': person.get('displayOrder'),
                                   'color': person.get('colorCode'),
                                   'face': asset_url(person['faceImage'], release) if person.get('faceImage') else ''})
            catalog['people'] = people
            catalog['band_logos'] = [asset_url(document['bands'][str(b)]['logo'], release)
                                     for b in band_ids if document['bands'].get(str(b), {}).get('logo')]
            catalog['resolved_skills'] = resolved
            if not support:
                catalog["live_score_bands"] = [] if slots.get("liveSkill") == [0] else live_score_bands
                catalog["live_score_summary"] = live_score_summary
                catalog["member_leader_type"] = member_leader_type
                if list_skill_copy:
                    catalog["member_list_skill_copy"] = list_skill_copy
            catalog['compact_skills'] = compact_skills
            catalog['compact_summary_complete'] = complete and bool(skills) and all(
                value and value.get('levels', {}).get('5') for value in compact_skills)
            catalog['skill_levels'] = skill_levels
            catalog['skill_icons'] = skill_icons
            catalog['tile_readings'] = tile_readings
            group = row.get('supportCardLevelGroup' if support else 'memberCardLevelGroup')
            curve_key = (support, group)
            cacheable = isinstance(group, (int, str))
            curve = level_curves.get(curve_key) if cacheable else None
            if curve is None:
                curve = [dict(level=e['level'], exp=e['exp'])
                         for e in document['progression'].get('supportCardLevels' if support else 'memberCardLevels', [])
                         if e.get('group') == group]
                if cacheable:
                    level_curves[curve_key] = curve
            catalog['level_curve'] = curve
            catalog['level_limits'] = [e.get('raw',e) for e in document['progression'].get('supportCardRanks' if support else 'memberCardLevelLimits', [])
                                        if (e.get('raw',e).get('_group') == row.get('supportCardRankGroup') if support else
                                            e.get('raw',e).get('_rarity') == row['rarity'])]
            if player_levels is None:
                player_levels = [dict(rank=e['rank'],exp=e['exp']) for e in document['progression'].get('playerRanks',[])]
            catalog['player_levels'] = player_levels
            relations=[]
            for relation_resource,label in (('events','相关活动'),('gacha','相关卡池')):
                for rid,entry in document.get(relation_resource,{}).items():
                    if relation_resource == 'events':
                        target = '_supportCardId' if support else '_memberCardId'
                        linked = any(raw.get(target) == card_id
                                     for effect in entry.get('effects') or ()
                                     if isinstance(raw := effect.get('raw'), dict))
                    else:
                        linked = any(item.get('resourceId') == card_id and item.get('resourceType') == (3 if support else 2)
                                     and item.get('pickup') is True for item in entry.get('featured') or ())
                    if linked:
                        peer_entry=other.get(relation_resource,{}).get(rid,{})
                        title_names=field(entry,peer_entry,'title',original(entry.get('title'))==original(peer_entry.get('title')))
                        relations.append({'kind':label,'id':rid,'name':localized(title_names),
                                          'image':asset_url(entry['image'],release) if entry.get('image') else '',
                                          'start':stamp(entry.get('startAt')),'end':stamp(entry.get('endAt'))})
            catalog['relations']=relations
            # Tags need a confirmed name association; numeric band IDs are not automatically tag IDs.
            if not support:
                catalog["tags"] = {str(integer(t, 1)): {} for t in row.get("bestMusicTagIds", [])}
                catalog["tags_complete"] = not bool(catalog["tags"])
                if member_refs is not None:
                    from .haneoka_members import summarize_leader, summarize_skill, UNKNOWN as SUMMARY_UNKNOWN
                    try:
                        catalog["member_summary"] = [summarize_leader(summary_skill(resolved["leader"]), member_refs),
                                                     summarize_skill(summary_skill(resolved["live"]), member_refs),
                                                     summarize_skill(summary_skill(resolved["gekisou"]), member_refs)]
                    except (ValueError, KeyError, TypeError):
                        catalog["member_summary"] = [SUMMARY_UNKNOWN] * 3
                    catalog["member_summary_complete"] = all(
                        summary != SUMMARY_UNKNOWN for summary in catalog["member_summary"])
                else:
                    catalog["member_summary_complete"] = False
            loc = {"title": localized(title), "character": {locale: " / ".join(language(n, locale) or "未知角色" for n in character_names) for locale in LANGUAGES}}
            common = dict(id=card_id, title=language(title) or f"卡牌 {card_id}", character=loc["character"]["zh"],
                          rarity=integer(row["rarity"], 1, 100), card_type=integer(row["cardType"], 1, 5),
                          performance=stats[0], technic=stats[1], visual=stats[2], start_at=stamp(row.get("releasedAt")),
                          full_url=asset_url(row["images"]["full"], release), thumbnail_url=asset_url(row["images"]["thumbnail"], release),
                          skills=tuple(skills), localized=loc, catalog=catalog)
            if support:
                supports.append(SupportCard(**common, characters=tuple(language(n) for n in character_names)))
            else:
                loc["band"] = {locale: " / ".join(language(n, locale) for n in band_names) or "未知乐队" for locale in LANGUAGES}
                live = next((s for s in skills if s.kind == "liveSkill"), None)
                loc["skill_name"] = live.localized["name"] if live else {}
                cards.append(Card(**common, asset_id=integer(row["assetId"], 1), band=loc["band"]["zh"], skill_name=live.name if live else ""))
    return sorted(songs, key=lambda r: r.id), sorted(cards, key=lambda r: r.id), sorted(supports, key=lambda r: r.id)


def song_reference_metrics(row,documents):
    source=documents.get('song-meta',{}).get(str(row['musicId']),{})
    if not isinstance(source,dict):raise ValueError('Invalid song metadata')
    result={}
    for i,name in enumerate(('EASY','NORMAL','HARD','EXPERT')):
        entry=source.get(str(i),{})
        if not isinstance(entry,dict):raise ValueError('Invalid chart metadata')
        metric=entry.get('chart',{})
        if not isinstance(metric,dict):raise ValueError('Invalid chart metric')
        if not metric:continue
        if metric.get('referenceId')!='legacy-normal-theory-relative-v1':continue
        values={k:metric.get(k) for k in ('sr','score','eff')}
        if any(v is not None and (type(v) not in (int,float) or not math.isfinite(v) or v<0) for v in values.values()):
            raise ValueError('Invalid reference score metric')
        if values['sr'] is not None and values['sr']>1:raise ValueError('Invalid skill coverage')
        warnings=metric.get('metaWarnings',[])
        if not isinstance(warnings,list) or any(not isinstance(w,str) for w in warnings):raise ValueError('Invalid metric warnings')
        reference=metric.get('reference',{})
        if not isinstance(reference,dict) or reference.get('downtimeSeconds')!=30:continue
        result[name]={**values,'reference_id':metric['referenceId'],'warnings':warnings,'downtime_seconds':30}
    return result


def song_visual_fields(row, documents, release):
    """Captured public presentation facts; no inferred score formula."""
    def reward(value):
        resolved=value.get('resolved',{})
        return {'label':localized(resolved.get('name',[])),
                'count':integer(value['resourceCount'],0),
                'image':asset_url(resolved['image'],release) if resolved.get('image') else '',
                'tier':value.get('liveScoreRank',value.get('comboRateType'))}
    order = row.get("sortOrder")
    return {'reference_metrics':song_reference_metrics(row,documents),
            'music_categories': music_categories(row),
            'sort_order': order if type(order) is int else None,
            'duration_ms':row.get('musicSound',{}).get('durationMs'),
            'band_logos':[asset_url(documents['bands'][str(b)]['logo'],release)
                          for b in row.get('bandIds',[]) if documents['bands'].get(str(b),{}).get('logo')],
            'score_ranks':[{k:v[k] for k in ('scoreRank','requiredScore')} for v in row.get('scoreRanks',[])],
            'score_rewards':[reward(v) for v in row.get('scoreRewards',[])],
            'combo_rewards':{key:[reward(v) for v in values] for key,values in row.get('comboRewards',{}).items()}}
