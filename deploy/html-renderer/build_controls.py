"""Bundle shared drawing controls for the renderer's per-template directories."""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONTROLS = {
    "member-list": ("date", "mission"),
    "support-list": ("date", "mission"),
    "event": ("date", "difficulty"),
    "gacha": ("date",),
    "song": ("difficulty",),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail on stale bundles without writing")
    args = parser.parse_args()
    for template, names in CONTROLS.items():
        target = ROOT / "templates" / template / "controls.generated.js"
        sources = [(ROOT / "controls" / f"{name}.js").read_bytes() for name in names]
        bundle = b"\n".join(sources)
        if not args.check:
            target.write_bytes(bundle)
        elif not target.is_file() or target.read_bytes() != bundle:
            raise SystemExit(f"Run build_controls.py to refresh {target}")


if __name__ == "__main__":
    main()
