"""Build the shared live rules draft from a local public MoeNotes snapshot.

Place https://metadata.bdon.moe/index.json and {jp,tw,en,kr}/master/MasterLive*.json
under SNAPSHOT, preserving the public URLs' paths. Use each region's entry.version
as the v query parameter. Run python scripts/build_live_tables.py SNAPSHOT.
"""

import argparse
import hashlib
import json
from pathlib import Path

TABLES = ("JudgementTiming", "JudgementParameter", "JudgementSprite", "ComboScoreBonus")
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
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    output = Path(__file__).resolve().parents[1] / "docs/knowledge/live-tables.json"
    data = build(args.snapshot)
    rows = [f'  "{key}": {json.dumps(value, sort_keys=True)}' for key, value in data.items()]
    output.write_bytes(("{\n" + ",\n".join(rows) + "\n}\n").encode())
