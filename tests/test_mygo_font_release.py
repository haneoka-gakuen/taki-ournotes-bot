"""Keep reviewed external artwork packs compatible when owned fonts change."""
import hashlib
from pathlib import Path
import re
import unittest

RENDERER = Path(__file__).resolve().parents[1] / "deploy/html-renderer"
# The previously approved external pack must still pass the unchanged checks.
LEGACY_FONTS = {
    "member-detail/base/paper/mygo-lyric-medium.ttf":
        "01f0c571ecbc53301ad9613e6ce9f42081837934a81ad90f767bb9b866b41be4",
    "member-detail/base/paper/mygo-lyric-regular.ttf":
        "ffab6cd07a7c05ad408768083039e70eb0749b40ca6129ad0ede818fb38145c4",
    "support-detail/notebook/assets/mygo-lyric-medium.ttf":
        "da8b5e0c33953d01bba1f996830b48847df354145ea8a5719569a3ef92bfe5c2",
    "support-detail/notebook/assets/mygo-lyric-regular.ttf":
        "1e51332ec13cb49bc99701a944573e03f8219ac66c6cfd98af1626bac933a110",
}


class MygoFontReleaseTests(unittest.TestCase):
    def test_external_pack_manifest_unchanged(self):
        manifest = {}
        for line in (RENDERER / "assets.sha256").read_text().splitlines():
            digest, path = line.split("  ", 1)
            manifest[path] = digest
        for path, digest in LEGACY_FONTS.items():
            with self.subTest(path=path):
                self.assertEqual(manifest[path], digest)

    def test_template_urls_resolve_to_new_truetype_before_external_pack(self):
        server = (RENDERER / "server.cjs").read_text()
        self.assertRegex(server, r"for\s*\(const root of \[ROOT, ART\]\)")
        templates = RENDERER / "templates"
        references = set()
        for name in ("member-detail/base/paper/mygo-score.css",
                     "support-detail/notebook/theme.css"):
            stylesheet = templates / name
            for url in re.findall(r'url\("([^"]*mygo-lyric-[^"]+\.ttf)"\)',
                                  stylesheet.read_text()):
                path = stylesheet.parent / url
                references.add(path.relative_to(templates).as_posix())
                self.assertTrue(path.is_file(), path)
                content = path.read_bytes()
                self.assertEqual(content[:4], b"\x00\x01\x00\x00")
                digest = hashlib.sha256(content).hexdigest()
                self.assertNotEqual(digest, LEGACY_FONTS[path.relative_to(templates).as_posix()])
        self.assertEqual(references, set(LEGACY_FONTS))


if __name__ == "__main__":
    unittest.main()
