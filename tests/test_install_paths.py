from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from ournotes_bot.config import Settings, load_dotenv, runtime_data_dir
from ournotes_bot.query import entity_lexicon
from ournotes_bot.visuals import _font


class InstallPathTests(unittest.TestCase):
    def test_dotenv_adds_missing_values_and_preserves_even_empty_environment_overrides(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            path = Path(directory) / "example.env"
            path.write_text("EXISTING=file\nEMPTY=file\nNEW='a=b'\n", encoding="utf-8")
            os.environ.update(EXISTING="process", EMPTY="")
            load_dotenv(path)
            self.assertEqual({key: os.environ[key] for key in ("EXISTING", "EMPTY", "NEW")},
                             {"EXISTING": "process", "EMPTY": "", "NEW": "a=b"})

    def test_source_aliases_still_use_repository_file(self):
        expected = Path(__file__).resolve().parents[1] / "query_aliases.json"
        self.assertEqual(entity_lexicon._default_alias_file(), expected)

    def test_installed_aliases_use_target_or_prefix_share(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module_file = root / "target/ournotes_bot/query/entity_lexicon.py"
            for base in (root / "target", root / "prefix"):
                candidate = base / "share/ournotes-qq-bot/query_aliases.json"
                candidate.parent.mkdir(parents=True)
                candidate.write_text('{}', encoding="utf-8")
                with patch.object(entity_lexicon, "__file__", str(module_file)), \
                     patch.object(entity_lexicon.sys, "prefix", str(root / "prefix")):
                    self.assertEqual(entity_lexicon._default_alias_file(), candidate)
                candidate.unlink()

    def test_configured_alias_file_still_overrides_default(self):
        with tempfile.TemporaryDirectory() as directory:
            configured = Path(directory) / "aliases.json"
            configured.write_text('{}', encoding="utf-8")
            with patch.dict(os.environ, {"OURNOTES_ALIAS_FILE": str(configured)}):
                self.assertEqual(entity_lexicon._alias_file(), configured.resolve())

    def test_installed_copy_uses_user_data_directory(self):
        data_home_variable = "LOCALAPPDATA" if os.name == "nt" else "XDG_DATA_HOME"
        with tempfile.TemporaryDirectory() as directory, \
             patch("ournotes_bot.config.SOURCE_ROOT", None), \
             patch("ournotes_bot.config.load_dotenv"), \
             patch.dict(os.environ, {data_home_variable: directory}, clear=True):
            expected = Path(directory) / "ournotes-qq-bot"
            self.assertEqual(runtime_data_dir(), expected)
            self.assertEqual(Settings.from_env().cache_file, expected / "ournotes-cache.json")

    def test_relative_cache_path_uses_configuration_directory(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch("ournotes_bot.config.CONFIG_ROOT", Path(directory)), \
             patch("ournotes_bot.config.load_dotenv"), \
             patch.dict(os.environ, {"OURNOTES_CACHE_FILE": "data/custom.json"}, clear=True):
            self.assertEqual(Settings.from_env().cache_file, Path(directory) / "data" / "custom.json")

    def test_missing_cjk_font_has_actionable_error(self):
        with patch("ournotes_bot.visuals.FONT_PATHS", []):
            with self.assertRaisesRegex(RuntimeError, "Noto Sans CJK"):
                _font(24)

    def test_knowledge_paths_are_explicit_and_relative_to_config(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch('ournotes_bot.config.CONFIG_ROOT', Path(directory)), \
             patch('ournotes_bot.config.load_dotenv'), \
             patch.dict(os.environ, {'OURNOTES_KNOWLEDGE_DIR': 'knowledge/on',
                                    'OURNOTES_KNOWLEDGE_MODEL_DIR': 'models/bge'}, clear=True):
            settings = Settings.from_env()
            self.assertEqual(settings.knowledge_dir, (Path(directory)/'knowledge/on').resolve())
            self.assertEqual(settings.knowledge_model_dir, (Path(directory)/'models/bge').resolve())


    def test_renderer_templates_ship_current_controls(self):
        renderer = Path(__file__).resolve().parents[1] / "deploy/html-renderer"
        subprocess.run([sys.executable, "-B", "build_controls.py", "--check"], cwd=renderer, check=True)

    def test_query_font_pack_pins_match_both_renderers(self):
        from ournotes_bot.rendering import query_fonts
        renderer = Path(__file__).resolve().parents[1] / "deploy/html-renderer/server.cjs"
        source = renderer.read_text(encoding="utf-8")
        for name, digest in query_fonts._DIGESTS.items():
            self.assertIn(f"'{name}':'{digest}'", source)


class QueryFontTests(unittest.TestCase):
    def setUp(self):
        from ournotes_bot.rendering import haneoka_theme as theme, query_fonts as fonts
        self.fonts, self.theme = fonts, theme
        for cache in (fonts._pack, fonts._face, theme._lines):
            cache.cache_clear()
            self.addCleanup(cache.cache_clear)
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        stack.enter_context(patch.dict(os.environ, OURNOTES_QUERY_FONT_DIR=directory))
        face = (theme.ASSETS / "Roboto.ttf").read_bytes()
        data = {"regular.ttf": face, "bold.ttf": face, "extra.otf": face,
                "coverage.json": b'{"query":"abc123","extra.otf":"xyz123"}'}
        for name, content in data.items():
            (self.root / name).write_bytes(content)
        stack.enter_context(patch.object(fonts, "_DIGESTS", {
            name: sha256(content).hexdigest() for name, content in data.items()}))

    def test_rejects_whole_pack_when_only_bold_is_corrupt(self):
        (self.root / "bold.ttf").write_bytes(b"corrupt")
        with self.assertLogs(self.fonts.__name__, "WARNING"):
            self.assertFalse(self.fonts.enabled())
        self.assertIs(self.theme.font(23), self.theme._packaged(23, False, False))

    def test_missing_glyph_uses_same_fallback_for_width_box_and_pixels(self):
        font = self.theme.font(24, True)
        self.assertIsInstance(font, self.fonts._QueryFont)
        self.assertIs(font, self.theme.font(24, True))
        self.assertEqual(Path(font.path).name, "bold.ttf")
        self.assertEqual(Path(font._face("xyz").path).name, "extra.otf")
        sample = "a①中"
        fallback = self.theme._packaged(24, True, False)
        self.assertEqual(font.getlength(sample), fallback.getlength(sample))
        self.assertEqual(font.getbbox(sample), fallback.getbbox(sample))
        self.assertEqual(bytes(font.getmask(sample)), bytes(fallback.getmask(sample)))

    def test_theme_isolated_even_when_rendering_fails(self):
        @self.fonts.themed_detail
        def detail():
            self.assertIs(self.theme.font(23), self.theme._packaged(23, False, False))
            self.theme.lines("abc", 40, 23)
            raise RuntimeError("stop")

        query = self.theme.font(23)
        self.theme.lines("abc", 40, 23)
        with self.assertRaisesRegex(RuntimeError, "stop"):
            detail()
        self.assertIs(query, self.theme.font(23))
        self.assertEqual(self.theme._lines.cache_info().misses, 2)


if __name__ == "__main__":
    unittest.main()
