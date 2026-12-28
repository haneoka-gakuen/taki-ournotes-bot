"""Bundle shared drawing controls for the renderer's per-template directories."""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONTROLS = {
    "member-list": ("date", "mission"),
    "support-list": ("date", "mission"),
    "event": ("date", "difficulty", "event-intro"),
    "cutoff": ("event-intro",),
    "gacha": ("date",),
    "song": ("difficulty",),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail on stale bundles without writing")
    args = parser.parse_args()
    def bundle_controls(template, names, extension):
        target = ROOT / "templates" / template / f"controls.generated.{extension}"
        sources = [(ROOT / "controls" / f"{name}.{extension}").read_bytes() for name in names]
        bundle = b"\n".join(sources)
        if not args.check:
            target.write_bytes(bundle)
        elif not target.is_file() or target.read_bytes() != bundle:
            raise SystemExit(f"Run build_controls.py to refresh {target}")
    for template, names in CONTROLS.items():
        bundle_controls(template, names, "js")
        if "event-intro" in names:
            bundle_controls(template, ("event-intro",), "css")


if __name__ == "__main__":
    main()
