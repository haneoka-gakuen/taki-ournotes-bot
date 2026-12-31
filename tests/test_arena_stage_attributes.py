"""The actual stage command retains each league's captured music attribute."""
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from ournotes_bot.domain.public_queries import PublicSnapshot
from ournotes_bot.domain.regions import CURRENT_REGION, REGIONS
from ournotes_bot.query.public_queries import execute_arena
from ournotes_bot.rendering.arena_stage import Sheet
from ournotes_bot.rendering.info_layout import render_info
from ournotes_bot.sources.haneoka.public_queries import PublicQueries

_NOW = 1798570800 + 5
_ATTRS = {1: '红色', 2: '蓝色', 3: '绿色', 4: '黄色', 5: '紫色', 99: '全属性'}
_NAMES = ('MyGO!!!!!', 'Ave Mujica', '梦限大MewType', 'millsage', '一家Dumb Rock!')


def repository(attrs, *, next_attrs=None, stale=False, missing_marks=()):
    identity = {s: 'r-' + c * 20 for s, c in [('jp', 'a'), ('intl', 'b')]}
    path = ('runtime/unity/Assets/AddressableResources/UI/Atlas/FixUiSpriteAtlas.spriteatlasv2/'
            'sp_icon_live_music_type_{}--Sprite-1.png')
    marks = {f'sp_icon_live_music_type_{a}.png': path.format(a) for a in _ATTRS if a not in missing_marks}
    def rule(a, t):
        return {'startAt': t, 'endAt': t + 19999, 'musicType': a, 'missions': [1, 2, 3]}
    start = (_NOW - 5) * 1000
    leagues = []
    for i, a in enumerate(attrs):
        rules = [] if a is None else [rule(a, start)]
        if next_attrs is not None and next_attrs[i] is not None:
            rules.append(rule(next_attrs[i], start+20000))
        leagues.append({'bandId': i+1, 'name': _NAMES[i], 'rules': rules})
    season = {'seasonId': 3, 'title': 'Season 3', 'startAt': start-10000, 'endAt': start+99999, 'leagues': leagues}
    source = PublicQueries()
    def arena(region):
        server = REGIONS[region].catalog
        return PublicSnapshot(json.dumps({'entries': {'3': season}}).encode(), _NOW, 'arena',
                              release=identity[server], game_region=region, resource_server=server)
    source.arena = arena
    saved = {'identities': {s: {'releaseId': 'r-'+'c'*20 if stale else r} for s,r in identity.items()},
             'documents': {s: {'ui-marks': marks} for s in identity}}
    return SimpleNamespace(public_queries=source, capture_catalog=lambda: SimpleNamespace(source_snapshot=saved))


def image_loader(calls):
    def load(url, size):
        calls.append((url, size))
        return Image.new('RGBA', (40, 40), '#123456')
    return load


class ArenaStageAttributeTests(unittest.TestCase):
    def render(self, answer):
        calls, captured = [], []
        with patch('ournotes_bot.rendering.profile_html.icon', return_value=None):
            pages = render_info(answer, art=image_loader(calls), capture=lambda v: captured.append(v) or b'image')
        self.assertEqual(len(pages), 1)
        return captured[0], calls, pages[0].text

    def assert_icon(self, region, r, calls, model):
        code = r['musicType']
        server = REGIONS[region].catalog
        self.assertTrue(any(f'/runtime/{server}/' in url and f'music_type_{code}--Sprite' in url for url, _ in calls))
        self.assertIn(r['attributeImage'], model.assets)

    def test_stage_reply_uses_cached_marks_without_fetching_missing_or_bad_icons(self):
        from ournotes_bot.application import replies
        from ournotes_bot.commands import CommandResult

        repo = repository([99, 2, 3, 4, 5], next_attrs=[1, 99, 99, 99, 99])
        answer = execute_arena('', repo, now=_NOW, command='查激奏舞台')
        result = CommandResult(('arena', '', None), info=answer)
        bands = answer.views[0].arena.bands
        with TemporaryDirectory() as root:
            cache = Path(root) / 'haneoka-asset-cache'
            cache.mkdir()

            def path(rule):
                return cache / (hashlib.sha256(rule.attribute_url.encode()).hexdigest() + '.png')

            with Image.new('RGBA', (40, 40), '#123456') as mark:
                mark.save(path(bands[0].current))
            path(bands[1].current).write_bytes(b'bad')
            for html in (False, True):
                with (
                    self.subTest(html=html),
                    patch('ournotes_bot.visuals.runtime_data_dir', return_value=Path(root)),
                    patch('ournotes_bot.rendering.night_assets.runtime_data_dir', return_value=Path(root)),
                    patch('ournotes_bot.sources.haneoka.catalog_assets.download_asset',
                          side_effect=AssertionError('unexpected download')) as download,
                    patch.object(replies.html_sheet, 'enabled', return_value=html),
                    patch.object(replies, '_capture', return_value=b'fixture') as capture,
                    patch.object(Sheet, 'paste', autospec=True, side_effect=Sheet.paste) as paste,
                ):
                    reply = replies.render_prepared_inner(answer.text, result, repo, 'zh')
                    self.assertTrue(reply.image)
                    download.assert_not_called()
                    if html:
                        sheet = capture.call_args.args[0]
                        row = sheet.model['bands'][0]['current']
                        self.assertEqual(sheet.assets[row['attributeImage']], path(bands[0].current).read_bytes())
                        self.assertIsNone(sheet.model['bands'][1]['current']['attributeImage'])
                    else:
                        self.assertEqual(paste.call_count, 5)  # Current ALL and four upcoming ALL marks.

    def test_bare_all_attribute_keeps_every_current_and_next_rule(self):
        repo = repository([99]*5, next_attrs=[99]*5)
        for region in REGIONS:
            with self.subTest(region=region):
                token = CURRENT_REGION.set(REGIONS[region])
                try:
                    result = execute_arena('', repo, now=_NOW, command='查激奏舞台')
                finally:
                    CURRENT_REGION.reset(token)
                self.assertEqual(result.status, 'success')
                self.assertEqual(result.views[0].arena.region, region)
                model, calls, text = self.render(result)
                self.assertFalse(model.model['solo'])
                self.assertEqual(len(model.model['bands']), 5)
                # Same shared official mark loaded once, not one per row.
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(model.assets), 1)
                for b in model.model['bands']:
                    for r in (b['current'], *b['next']):
                        self.assertEqual(r['musicType'], 99)
                        self.assert_icon(region, r, calls, model)
                self.assertEqual(text.count('当前规则：全属性'), 5)

    def test_each_known_color_and_missing_marks_never_invented(self):
        repo = repository([1, 2, 3, 4, 5], next_attrs=[0, 99, 77, None, 1], missing_marks=(2,))
        result = execute_arena('hk', repo, now=_NOW, command='查激奏舞台')
        model, calls, _ = self.render(result)
        current = [b['current'] for b in model.model['bands']]
        future = [b['next'][0] if b['next'] else None for b in model.model['bands']]
        self.assertEqual([r['musicType'] for r in current], [1, 2, 3, 4, 5])
        self.assertIsNone(current[1]['attributeImage'])   # Existing verified stage pack only
        for i in (0, 2, 3, 4):
            self.assert_icon('tw', current[i], calls, model)
        self.assertEqual((future[0]['musicType'], future[0]['attributeImage']), (0, None))
        self.assertEqual((future[2]['musicType'], future[2]['attributeImage']), (77, None))
        self.assertIsNone(future[3])
        self.assert_icon('tw', future[1], calls, model)
        self.assertEqual(len(calls), 5)  # Excludes unknowns and duplicate code 1.

    def test_mismatched_release_uses_only_reviewed_all_mark_fallback(self):
        repo = repository([99, 0, None, 77, 99], stale=True)
        result = execute_arena('kr', repo, now=_NOW, command='查激奏舞台')
        calls, captured = [], []
        with patch('ournotes_bot.rendering.profile_html.icon', return_value=Image.new('RGBA',(40,40),'green')) as icon:
            pages = render_info(result, art=image_loader(calls), capture=lambda v: captured.append(v) or b'image')
        self.assertEqual(len(pages),1)
        self.assertFalse(calls)
        icon.assert_called_once_with('song/assets/attr99.png', (120,120))
        rows = [b['current'] for b in captured[0].model['bands']]
        self.assertEqual([r and bool(r['attributeImage']) for r in rows], [True, False, None, False, True])
        self.assertEqual(rows[0]['attributeImage'], rows[-1]['attributeImage'])

    def test_pillow_every_row_keeps_label_and_only_authorized_mark(self):
        repo = repository([99]*5, next_attrs=[99]*5)
        result = execute_arena('', repo, now=_NOW, command='查激奏舞台')
        drawn, calls = [], []
        original = Sheet.text
        def capture(sheet, x, y, value, *args, **kwargs):
            drawn.append((x, y, value))
            return original(sheet,x,y,value,*args,**kwargs)
        with patch.object(Sheet, 'text', capture):
            pages = render_info(result, load=image_loader(calls))
        with Image.open(io.BytesIO(pages[0].image)) as im:
            self.assertGreater(im.height, 1080)
        labels = [(x,y) for x,y,t in drawn if t=='全属性']
        self.assertEqual(len(labels), 10)
        self.assertEqual(len({y for x,y in labels}), 5)
        self.assertEqual(len(calls), 1)

    def test_solo_retains_upcoming_format_and_game_icon(self):
        repo = repository([99]*5, next_attrs=[1]*5)
        result = execute_arena('en MyGO', repo, now=_NOW, command='查激奏舞台')
        model, calls, _ = self.render(result)
        self.assertTrue(model.model['solo'])
        self.assertEqual(len(model.model['bands']),1)
        b = model.model['bands'][0]
        self.assert_icon('en', b['current'], calls, model)
        self.assert_icon('en', b['next'][0], calls, model)


if __name__ == '__main__':
    unittest.main()
