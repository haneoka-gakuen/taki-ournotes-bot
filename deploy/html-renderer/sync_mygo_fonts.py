"""Copy the two tracked, hand-drawn MyGO font families into their runtime templates.

The renderer prefers template files to external artwork at the same URL.
Keeping these owned fonts in the committed template tree means the reviewed
external artwork manifest and its existing packs need not be replaced.
"""
from argparse import ArgumentParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FONTS = (
    ("tools/member-cards/base/paper", "member-detail/base/paper"),
    ("tools/support-detail-mygo/assets", "support-detail/notebook/assets"),
)


def sync(check=False):
    for source_dir, target_dir in FONTS:
        for style in ("regular", "medium"):
            filename = f"mygo-lyric-{style}.ttf"
            source = ROOT / source_dir / filename
            target = HERE / "templates" / target_dir / filename
            data = source.read_bytes()
            if check:
                if not target.is_file() or target.read_bytes() != data:
                    raise SystemExit(f"MyGO template font differs: {target.relative_to(HERE)}")
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="check rather than copy the four TTFs")
    sync(parser.parse_args().check)
