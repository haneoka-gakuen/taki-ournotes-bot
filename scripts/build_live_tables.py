"""Build the shared live rules draft from a local public MoeNotes snapshot.

Place https://metadata.bdon.moe/index.json and {jp,tw,en,kr}/master/MasterLive*.json
under SNAPSHOT, preserving the public URLs' paths. Use each region's entry.version
as the v query parameter. Run python scripts/build_live_tables.py SNAPSHOT.
"""

import argparse
import hashlib
import json
from pathlib import Path

TABLES = (
    "JudgementTiming", "JudgementParameter", "JudgementSprite", "ComboScoreBonus",
    "Settings", "NoteParameter", "GekisouLuckBasePoint", "GekisouLuckBonusLot",
    "GekisouRankingScoreBonus", "BandHighScoreRating", "TotalHighScoreRating", "GekisouMatchingBucket",
)
SETTINGS = (
    "life_base", "note_score_life_onus_factor", "note_score_adjustment_factor", "assist_score_percent",
    "assist_gauge_point_max", "assist_great_point", "assist_good_point", "assist_bad_point",
    "assist_miss_point", "assist_level_down_perfect_count", "gekisou_luck_gauge_max",
    "gekisou_luck_gauge_max_rush", "gekisou_luck_rush_score_bonus_percent",
    "tutorial_gekisou_luck_gauge_max", "tutorial_gekisou_luck_gauge_max_rush",
)
REGIONS = {"jp": "jp", "tw": "hk-tw-mo", "en": "en", "kr": "kr"}


def read_region(root: Path, server: str, region: dict) -> dict:
    tables = {}
    for table in TABLES:
        name = f"MasterLive{table}.json"
        raw = (root / server / "master" / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != region["files"][name]:
            raise ValueError(f"{server}/{name} differs from index.json")
        tables[table] = json.loads(raw)["_allData"]
    return tables


def indexed(rows, fields, value):
    result = {}
    for row in rows:
        key = tuple(row[k] for k in fields)
        if key in result:
            raise ValueError(f"Duplicate key {key} for {fields}")
        result[key] = row[value]
    return result


def grid(rows, axes, value):
    """Keep explicit row labels and order each row by the specified column keys."""
    (row_name, keys), (column_name, columns) = axes
    cells = indexed(rows, (row_name, column_name), value)
    if set(cells) != {(k, c) for k in keys for c in columns}:
        raise ValueError(f"Review {row_name} × {column_name} for {value}")
    return {k: [cells[k, c] for c in columns] for k in keys}


def live_values(tables):
    settings = indexed(tables["Settings"], ["_key"], "_value")
    notes = indexed(tables["NoteParameter"], ["_noteOperateType"], "_scorePercent")
    gauge = {}
    for row in tables["GekisouLuckBasePoint"]:
        key = f"{row['_noteCategory']}/{row['_noteSimulateJudgement']}"
        values = gauge.setdefault(key, {})
        point = row["_basePoint"]
        values[point] = values.get(point, 0) + row["_weight"]
    lots = grid(tables["GekisouLuckBonusLot"],
                (("_chanceLotType", range(5)), ("_lotResult", range(4))), "_weight")
    bonus = tables["GekisouRankingScoreBonus"]
    if {r["_count"] for r in bonus} != {1, 2, 3}:
        raise ValueError("Review section numbers")
    sections = [grid([r for r in bonus if r["_count"] == i],
                     (("_missionPattern", range(1, 4)), ("_rank", range(1, 6))), "_scoreBonusPercent")
                for i in range(1, 4)]
    if not sections[0] == sections[1] == sections[2]:
        raise ValueError("Ranking bonuses differ by section")
    if any(row["_bandId"] != 0 for row in tables["BandHighScoreRating"]):
        raise ValueError("Review band-specific thresholds")
    rating = {kind: grid(tables[kind+"HighScoreRating"],
                         (("_grade", range(3)), ("_step", range(6))), "_rating")
              for kind in ("Band", "Total")}
    for kind in rating:
        if any(bool(row["_liveMusicRewardIds"]) != (row["_rating"] > 0)
               for row in tables[kind+"HighScoreRating"]):
            raise ValueError("Review which rating thresholds grant rewards")
    if not (sections[0][1][2] > sections[0][3][2] and sections[0][1][3:] == sections[0][3][3:]):
        raise ValueError("Review the placement example against the game help")
    matching = {}
    for row in tables["GekisouMatchingBucket"]:
        if row["_rangeType"] != row["_phase"]:
            raise ValueError("Review matching range types")
        matching.setdefault(row["_phase"], []).append([row["_min"], row["_max"]])
    return {
        "settings": {key: settings[key,] for key in SETTINGS},
        "notePercent": {k: v for (k,), v in notes.items()},
        "gauge": gauge, "lotWeights": lots, "rankPercent": sections[0],
        "rating": rating, "matching": matching,
    }


def build(root: Path) -> dict:
    regions = json.loads((root / "index.json").read_bytes())["regions"]
    entries = {server: regions[key]["entry"] for server, key in REGIONS.items()}
    tables = read_region(root, "jp", regions["jp"])
    for server in ("tw", "en", "kr"):
        if any(entries[server][k] != entries["en"][k] for k in ("client_version", "resource_version")):
            raise ValueError("International resource versions differ")
        if read_region(root, server, regions[REGIONS[server]]) != tables:
            raise ValueError(f"{server} differs from jp, review rules separately")

    timing = {}
    for row in sorted(tables["JudgementTiming"], key=lambda r: r["_assistLevel"]):
        note = timing.setdefault(row["_noteJudgementType"], {})
        levels = note.setdefault(row["_noteSimulateJudgement"], [])
        if row["_assistLevel"] != len(levels):
            raise ValueError(f"Missing or duplicate assist level at row {row['_id']}")
        levels.append([row["_beforeMs"], row["_afterMs"]])
    if not timing or any(len(levels) != 6 for note in timing.values() for levels in note.values()):
        raise ValueError("Expected assist levels 0 through 5")

    parameters = {
        row["_noteSimulateJudgement"]: {"scorePercent": row["_scorePercent"], "damage": row["_damage"]}
        for row in tables["JudgementParameter"]
    }
    if not parameters or len(parameters) != len(tables["JudgementParameter"]):
        raise ValueError("Missing or duplicate judgement parameters")
    judgements = {
        row["_noteSimulateJudgement"]: row["_spriteName"].removeprefix("judgment_").upper()
        for row in tables["JudgementSprite"]
    }
    if judgements.keys() != parameters.keys() or len(judgements) != len(tables["JudgementSprite"]):
        raise ValueError("Review judgement labels against parameters")
    combo = {}
    for row in sorted(tables["ComboScoreBonus"], key=lambda r: r["_requiredComboCount"]):
        group = combo.setdefault(row["_comboBonusType"], [])
        count = row["_requiredComboCount"]
        if group and group[-1][0] == count:
            raise ValueError(f"Duplicate combo threshold at row {row['_id']}")
        group.append([count, row["_bonusFactor"]])
    if not combo:
        raise ValueError("Missing combo thresholds")
    return {
        "source": "https://metadata.bdon.moe",
        "versions": {"jp": entries["jp"]["resource_version"], "intl": entries["en"]["resource_version"]},
        "clients": {server: entry["client_version"] for server, entry in entries.items()},
        "verified": {server: entry["version"] for server, entry in entries.items()},
        "judgements": judgements,
        "timing": timing,
        "parameters": parameters,
        "combo": combo,
        **live_values(tables),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    output = Path(__file__).resolve().parents[1] / "docs/knowledge/live-tables.json"
    data = build(args.snapshot)
    rows = [f'  "{key}": {json.dumps(value, sort_keys=True)}' for key, value in data.items()]
    output.write_bytes(("{\n" + ",\n".join(rows) + "\n}\n").encode())
