"""Audit reviewed aliases against a versioned public identity snapshot, offline."""
import json
import hashlib
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import PropertyMock, patch
from ournotes_bot.data import Chart, Song, SongNameIndex, SongRepository, normalize
from ournotes_bot.query.entity_lexicon import resolve_entity, known_alias_names, _validate_aliases, _resolve_alias_target
from ournotes_bot.commands import resolve_command
from ournotes_bot.ai_query import AIQueryParser
from ournotes_bot.config import Settings
from ournotes_bot.sources.haneoka.catalog import validate

ROOT = Path(__file__).resolve().parents[1]

class AliasEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.env = patch.dict(os.environ, {'OURNOTES_ALIAS_FILE': str(ROOT / 'query_aliases.json')})
        self.env.start(); self.addCleanup(self.env.stop)
        self.repo = SongRepository('', Path(temp.name) / 'cache.json')
        saved = json.loads((ROOT / 'tests/fixtures/haneoka_catalog.json').read_bytes())['snapshot']
        self.repo.songs, self.repo.cards, self.repo.support_cards = validate(saved, 1100)[0]
        # Synthetic cards bind all 25 real roster identities; no claims about owned/live cards.
        # This fixture tests member identities only; do not mix in the original
        # SNAP roster with differently formatted display names.
        self.repo.support_cards = []
        template = self.repo.cards[0]
        bands = saved['documents']['jp']['bands']
        self.repo.cards = [replace(template, id=10000+int(k), title='身份夹具'+k,
            character=r['characterName'][0].replace(' ', ''),
            band=bands[str(r['bandId'])]['bandName'][0],
            localized={'character': {'ja':r['characterName'][0], 'en':r['englishName'][0]}})
            for k,r in saved['documents']['jp']['characters'].items()]
        songs = json.loads((ROOT / 'tests/fixtures/alias_song_catalog.json').read_bytes())['songs']
        self.repo.songs = [Song(r['id'],r['title'],(r['title'],),r['band'],'','','','','',()) for r in songs]
        self.entries = json.loads((ROOT / 'docs/research/alias-evidence.json').read_bytes())['entries']
        self.words = json.loads((ROOT / 'query_aliases.json').read_bytes())
        self.parser = AIQueryParser(Settings('', '', '', self.repo.cache_file, 6, 'fixture',
            ai_quota_file=Path(temp.name)/'quota.json', ai_metrics_file=Path(temp.name)/'metrics.json'))

    def test_evidence_runtime_bijection_and_grounding(self):
        _validate_aliases(self.words)
        tracked = {(e['kind'],e['alias']):e['target'] for e in self.entries if e['status'] in ('accepted','legacy_pending','maintainer_import','maintainer_requested')}
        runtime = {(k,a):t for k,v in self.words.items() if isinstance(v,dict) for a,t in v.items()}
        self.assertEqual(tracked,runtime)
        for e in self.entries:
            with self.subTest(alias=e['alias']):
                if e['status']=='accepted':
                    self.assertGreaterEqual(len(set(e['sources'])), 2 if e['evidence_kind']=='community' else 1)
                    self.assertTrue(all(u.startswith('https://') for u in e['sources']))
                    self.assertTrue(e['accessed'] and e['reason'])
                    self.assertIsNotNone(_resolve_alias_target(e['kind'],e['target'],self.repo))
                if e['status']=='automatic':
                    self.assertIsNotNone(resolve_entity('card',e['alias'],self.repo))

    def test_each_added_alias_direct_and_local(self):
        with patch.object(self.parser,'_request',side_effect=AssertionError('model called')), patch.object(self.parser._quota,'reserve',side_effect=AssertionError('quota used')):
            known = known_alias_names(self.repo)
            for e in self.entries:
                if e['status'] not in ('accepted','maintainer_import','maintainer_requested'): continue
                a=e['alias']; song=e['kind'] in ('song','band')
                with self.subTest(alias=a):
                    self.assertIn(a,known)
                    direct=resolve_command(('/查曲 ' if song else '/查卡 ')+a,self.repo)
                    answer=self.parser.answer_with_outcome('/问 '+a+('的歌曲有哪些' if song else '的成员卡有哪些'),self.repo)
                    self.assertEqual(answer.code.value,'success',answer.text)
                    self.assertEqual({x.id for x in (direct.songs if song else direct.cards)}, {x.id for x in (answer.result.songs if song else answer.result.cards)})

    def test_song_identity_across_commands_and_questions(self):
        chart = Chart('EXPERT', 25, 25, 500, 'fixture')
        self.repo.songs = [replace(s, charts=(chart,)) for s in self.repo.songs]
        with patch.object(self.parser, '_request', side_effect=AssertionError('model called')):
            for term, ids in [('夏露露', [100019]), ('白噪音', [100105]),
                              ('春日影', [100007, 100091]), ('シャルル', [100019]),
                              ('春日影 (MyGO!!!!! ver.)', [100007]), ('100091', [100091])]:
                for prefix in ('/查曲 ', '/查谱面 '):
                    with self.subTest(prefix=prefix, term=term):
                        self.assertEqual([s.id for s in resolve_command(prefix + term, self.repo).songs], ids)
                bare = self.parser.prepare_native_local('/问 ' + term, self.repo)
                self.assertEqual([song.id for song in bare.result.songs], ids)
                for suffix in ('的歌曲有哪些', '的谱面', '的EX谱面'):
                    with self.subTest(term=term, suffix=suffix):
                        answer = self.parser.answer_with_outcome('/问 ' + term + suffix, self.repo)
                        if len(ids) > 1:
                            self.assertEqual(answer.code.value, 'ambiguous', answer.text)
                            for ident in ids:
                                command = '/查谱面' if suffix.endswith('谱面') else '/查曲'
                                self.assertIn(f'{command} {ident}', answer.text)
                        elif suffix.endswith('谱面'):
                            song, charts = answer.result.chart
                            self.assertEqual([song.id], ids)
                            self.assertEqual(charts, (chart,))
                        else:
                            self.assertEqual([s.id for s in answer.result.songs], ids)

    def test_qualified_title_in_sentence_and_band_chart_choices(self):
        from ournotes_bot.query.entity_lexicon import find_anchor

        for index in (None, SongNameIndex(self.repo.songs)):
            with patch.object(SongRepository, 'song_name_index', new_callable=PropertyMock, return_value=index):
                title = '春日影 (MyGO!!!!! ver.)'
                self.assertEqual(find_anchor('chart', title + '的谱面', self.repo).entity.value, 100007)
                self.assertTrue(find_anchor('chart', title + '和春日影的谱面', self.repo).ambiguous)
                self.assertEqual([s.id for s in self.repo.search('春日影')], [100007, 100091])
                self.assertEqual([s.id for s in self.repo.search('0100019')], [100019])
        for name in ('茉', '茉团', 'millsage'):
            answer = self.parser.prepare_native_local('/问 ' + name + ' HD谱面', self.repo)
            direct = resolve_command('/查谱面 millsage HD', self.repo)
            self.assertEqual(answer.result.songs, direct.songs)
            self.assertEqual(answer.result.query_spec.difficulty, 'HARD')
            self.assertEqual({s.id for s in answer.result.songs},
                             {s.id for s in self.repo.songs if s.band == 'millsage'})

    def test_version_filter_matches_direct_song_query(self):
        for i, song in enumerate(self.repo.songs):
            if song.id in (100007, 100091):
                level = 20 if song.id == 100007 else 22
                chart = Chart('EXPERT', level, level, 500, 'fixture')
                self.repo.songs[i] = replace(song, charts=(chart,))
        for level, expected in ((20, [100007]), (22, [100091]), (26, [])):
            direct = resolve_command(f'/查曲 春日影 EX{level}', self.repo)
            self.assertEqual([s.id for s in direct.songs], expected)
            for q in (f'春日影 EX {level}级 的歌曲', f'春日影EX{level}级的歌曲'):
                with self.subTest(q=q):
                    a = self.parser.prepare_native_local('/问 ' + q, self.repo)
                    self.assertEqual(a.code.value, 'success' if expected else 'empty')
                    self.assertEqual([s.id for s in a.result.songs], expected)
        for level, expected in ((20, [100007, 100091]), (22, [100091]), (26, [])):
            a = self.parser.prepare_native_local(f'/问 春日影 EX {level}级以上的歌', self.repo)
            self.assertEqual([s.id for s in a.result.songs], expected)

    def test_chat_song_choices_and_band_boundaries(self):
        from ournotes_bot.application.chat_tasks import explicit_entities
        from ournotes_bot.query.song_metrics import parse_chat_ranking_question
        for name, ids in [('夏露露', [100019]), ('白噪音', [100105]),
                          ('春日影', [100007, 100091]), ('CRYCHIC版春日影', [100091])]:
            rows = explicit_entities(self.repo, name + ' EX 几键？')
            self.assertEqual([row['id'] for row in rows.values()], ids)
        for name in ('茉', '茉团', 'millsage'):
            self.assertEqual(parse_chat_ranking_question(name + '哪首歌最短').band_ids, (4,))
        self.assertIsNone(parse_chat_ranking_question('茉幌哪首歌最短'))
        self.assertEqual(explicit_entities(self.repo, '为什么要演奏春日影'), {})
        self.assertEqual(explicit_entities(self.repo, '为什么要演奏春日影动画版'), {})
        for term, expected in [('春日影时长', {100007, 100091}), ('春日影 BPM', {100007, 100091}),
                               ('春日影两版中100007的EX音符更多吗', {100007, 100091}),
                               ('春日影两版中只看100007的EX音符', {100007}),
                               ('春日影两版中，100007的EX音符更多吗，只看EX', {100007, 100091}),
                               ('春日影（ID 100091）和夏露露这两首歌的时长', {100091, 100019}),
                               ('春日影100091和卖狗的迷星叫这两首歌 EX 几键', {100091, 100001}),
                               ('春日影和MyGO的迷星叫', {100001, 100007, 100091}),
                               ('春日影和卖狗的迷星叫 EX 几键', {100001, 100007, 100091}),
                               ('MyGO!!!!!的迷星叫和春日影 EX 几键', {100001, 100007, 100091}),
                               ('CRYCHIC版春日影和卖狗的迷星叫 EX 几键', {100001, 100091}),
                               ('春日影（ID 100091）EX几键', {100091}), ('春日影（ID 100007）EX几键', {100007}),
                               ('春日影 100007 和 100091 EX 几键', {100007, 100091}),
                               ('夏露露和春日影 EX 几键', {100019, 100007, 100091})]:
            self.assertEqual({r['id'] for r in explicit_entities(self.repo, term).values()}, expected, term)

    def test_site_and_scoped_song_choices(self):
        from ournotes_bot.application.site_lookup import SiteLookup
        from ournotes_bot.query.entity_lexicon import find_anchor, scoped_song_matches
        self.repo.metadata.update(data_source='haneoka', data_version='fixture', text_version='fixture')
        lookup = SiteLookup(self.repo, '歌曲', verify=lambda *_: None, allow_rewrite=True)
        from ournotes_bot.domain.model_calls import ModelError
        for text in ('茉幌是哪支乐队', '茉莉花茶有哪些'):
            strict = SiteLookup(self.repo, text, verify=lambda *_: None)
            with self.assertRaisesRegex(ModelError, 'query_entity_mismatch'):
                strict.search(dict(resource='songs', query='茉', server='jp'), None)
        for term, ids in [('夏露露', [100019]), ('白噪音', [100105]), ('春日影', [100007, 100091])]:
            self.assertEqual([s.id for s in self.repo.search(term)], ids)
            result = lookup.search(dict(resource='songs', query=term, server='jp'), None)
            self.assertEqual([item['id'] for item in result['items']], ids)
        with patch('ournotes_bot.query.entity_lexicon._aliases',
                   return_value={'song': {'测试曲': [100019, '100105', 999999]}}):
            self.assertEqual([s.id for s in self.repo.search('测试曲')], [100019, 100105])
            self.assertTrue(find_anchor('chart', '测试曲', self.repo).ambiguous)
            from ournotes_bot.domain.meta_query import MetaSong
            visible = MetaSong('100019', 'シャルル', None, '', '', None, ())
            self.assertEqual(scoped_song_matches('测试曲', (visible,)), ('100019',))
            self.repo.songs = [s for s in self.repo.songs if s.id != 100105]
            self.assertEqual(resolve_entity('song', '测试曲', self.repo), '100019')

    def test_song_versions_and_missing_targets(self):
        self.assertNotIn('春日影',self.words['song'])
        self.assertNotEqual(resolve_entity('song','100007',self.repo),resolve_entity('song','100091',self.repo))
        self.repo.songs=[]
        self.assertIsNone(resolve_entity('song','まよいうた',self.repo))

    def test_imported_glossary_snapshot_and_character_queries(self):
        folder = ROOT / 'docs/research/feed-glossary'
        audit = json.loads((folder / 'import-audit.json').read_bytes())
        for name, info in audit['files'].items():
            self.assertEqual(hashlib.sha256((folder / name).read_bytes()).hexdigest(), info['sha256'])
        lines = (folder / 'glossary.txt').read_text(encoding='utf-8-sig').splitlines()
        source_rows = [(i, *line.split('=', 1)) for i, line in enumerate(lines, 1)
                       if line.strip() and not line.startswith('#')]
        self.assertEqual(source_rows, [(r['line'], r['source'], r['translation']) for r in audit['entries']])
        imports = {e['alias']: e for e in self.entries if e['status'] == 'maintainer_import'}
        with patch.object(self.parser, '_request', side_effect=AssertionError('model called')), patch.object(self.parser._quota, 'reserve', side_effect=AssertionError('quota used')):
            for row in audit['entries']:
                if row['category'] != 'character':
                    self.assertEqual(row['status'], 'reference_only')
                    continue
                expected = {c.id for c in self.repo.cards if c.character == row['target']}
                self.assertEqual(len(expected), 1)
                for term in row['terms']:
                    name = term['name']
                    with self.subTest(name=name, line=row['line']):
                        if term['status'] == 'deferred_single_character':
                            self.assertEqual(name, '枣')
                            self.assertNotIn(name, self.words['character'])
                            continue
                        if term['status'] == 'imported':
                            entry = imports[name]
                            self.assertEqual(entry['source_line'], row['line'])
                            self.assertEqual(entry['target'], row['target'])
                            self.assertEqual(entry['sources'], ['docs/research/feed-glossary/glossary.txt'])
                        direct = resolve_command('/查卡 ' + name, self.repo)
                        self.assertEqual({c.id for c in direct.cards}, expected)
                        answer = self.parser.answer_with_outcome('/问 ' + name + '的成员卡有哪些', self.repo)
                        self.assertEqual(answer.code.value, 'success', answer.text)
                        self.assertEqual({c.id for c in answer.result.cards}, expected)
