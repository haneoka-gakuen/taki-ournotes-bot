"""Exercise Haneoka's older, identity-bearing rankings without querying a real service."""
from contextlib import nullcontext
from copy import deepcopy
import json
from threading import Barrier, Event
from types import SimpleNamespace
import unittest

from ournotes_bot.domain.player_watch import Entry, Frame
from ournotes_bot.query.player_watch import execute_watch
from ournotes_bot.sources.haneoka.total_history import TotalArchive
from ournotes_bot.sources.moenotes_events import SourceError
from ournotes_bot.sources.player_observations import PlayerObservations


START, END, OBS = 1790758800000, 1791460799000, 1792314076000
PROFILE = '55500000011'


class LegacyPlayerArchiveTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {'region': 'jp', 'events': [{
            'id': '1', 'startAtMs': START, 'endAtMs': END, 'status': 'result',
            'totalRankingEnabled': False, 'challenges': [
                {'id': '1', 'musicId': '100109', 'enabled': True, 'status': 'archived',
                 'startAtMs': START, 'endAtMs': END},
            ],
        }]}
        self.ranking = {
            'region': 'jp', 'eventId': '1', 'challengeId': '1', 'observedAtMs': OBS,
            'fetchedAtMs': OBS, 'serverTimeMs': OBS, 'stale': False,
            'rows': [{'rank': n, 'profileId': f'{55500000000+n}', 'score': 20_000_000-n,
                      'scoreExact': str(20_000_000-n)} for n in range(1, 101)],
        }
        self.calls = []
        self.archive = TotalArchive(clock=lambda: OBS/1000+3, monotonic=lambda: 0, fetch=self.fetch)
        source = SimpleNamespace(
            history=SimpleNamespace(writer=SimpleNamespace(events=lambda region: ()), stores={}),
            total_rankings=SimpleNamespace(history=SimpleNamespace(events=lambda region: ()), archive=self.archive),
            foreground=nullcontext, deadline=lambda: 12, monotonic=lambda: 0,
        )
        self.obs = source.player_observations = PlayerObservations(source)
        self.repo = SimpleNamespace(event_cutoffs=source)

    def fetch(self, url, *_args, **_kwargs):
        self.calls.append(url)
        if url.endswith('/events/archive'):
            value = self.catalog
        elif url.endswith('/challenges/1/ranking'):
            value = self.ranking
        else:
            raise AssertionError(url)
        return 200, json.dumps(value).encode(), {}

    def lookup(self, payload):
        self.ranking = payload
        self.archive.cache.clear()
        event = self.obs.events('jp', 12)[0]
        return self.obs.latest(event, event.songs[0], deadline=12)

    def test_history_reads_legacy_observation_without_extra_label(self):
        answer = execute_watch(f'jp {PROFILE} 历史 id1', self.repo)
        self.assertEqual(answer.status, 'success')
        standing = answer.histories[0].periods[0][1][0]
        self.assertEqual((standing.entry.rank, standing.entry.score, standing.observed), (11, 19_999_989, OBS))
        self.assertNotIn('旧档', answer.text)
        self.assertFalse(any('/history?' in url for url in self.calls))
        event = self.obs.events('jp', 12)[0]
        board = self.obs.latest_board(event, event.songs[0], 12)
        self.assertEqual(board.provider, 'legacy_archive')
        self.assertEqual(board.status, 'Haneoka 历史观测')

    def test_legacy_watch_keeps_date_filter_empty_on_every_page(self):
        from ournotes_bot.rendering.player_watch import build_watch, paginate

        for mode in ('', '记录', '历史'):
            with self.subTest(mode=mode):
                answer = execute_watch(f'jp id1 {PROFILE} {mode}', self.repo)
                self.assertEqual(answer.status, 'success', answer.message)
                self.assertEqual(answer.filter_label, '')
                for page in paginate(answer):
                    sheet = build_watch(page, catalogs=({}, {}), assets={}, load=lambda *_: None, thumbnails={})
                    self.assertEqual(sheet.model['filter'], '')
                    self.assertNotIn('旧档', page.text)

    def test_official_snapshot_uses_original_path(self):
        snap = self.lookup(dict(self.ranking, provider='official', snapshotId='official-id'))
        self.assertFalse(snap.legacy_archive)
        self.assertEqual(snap.rows[PROFILE].rank, 11)

    def test_history_loads_anchor_boards_together_once_and_keeps_their_players(self):
        from ournotes_bot.domain.query_cancellation import thread_cancel_event

        songs = self.catalog['events'][0]['challenges']
        songs.append(dict(songs[0], id='2', musicId='100110'))
        ready = Barrier(2)
        signal = Event()

        def fetch(url, *args, **kwargs):
            if url.endswith('/archive'):
                return self.fetch(url, *args, **kwargs)
            self.assertIs(thread_cancel_event.get(), signal)
            self.calls.append(url)
            ready.wait(3)
            cid = url.split('/')[-2]
            data = deepcopy(self.ranking)
            data['challengeId'] = cid
            if cid == '2':
                data['rows'][10]['profileId'] = '66600000011'
            return 200, json.dumps(data).encode(), {}

        self.archive.fetch = fetch
        token = thread_cancel_event.set(signal)
        try:
            answer = execute_watch('jp id1 T11 历史', self.repo)
        finally:
            thread_cancel_event.reset(token)
        self.assertEqual([h.profile for h in answer.histories], [PROFILE, '66600000011'])
        self.assertEqual([[r.state for r in h.periods[0][1]] for h in answer.histories],
                         [['', '未进前百'], ['未进前百', '']])
        self.assertEqual(len(self.calls), 3)

    def test_only_completed_verified_archives_get_longer_non_sliding_cache(self):
        now = 0
        self.archive.monotonic = self.repo.event_cutoffs.monotonic = lambda: now
        self.repo.event_cutoffs.deadline = lambda: now + 12
        def ask():
            answer = execute_watch(f'jp {PROFILE} 历史', self.repo)
            return answer.histories[0].periods[0][1][0].entry.score
        self.assertEqual(ask(), 19_999_989)
        self.ranking['rows'][10].update(score=19_999_990, scoreExact='19999990')
        now = 60
        self.assertEqual(ask(), 19_999_989)
        now = 901
        self.assertEqual(ask(), 19_999_990)
        self.catalog['events'][0]['startAtMs'] -= 1000
        self.ranking['rows'][10].update(score=19_999_991, scoreExact='19999991')
        now += 31
        self.assertEqual(ask(), 19_999_991)
        self.catalog['events'][0]['status'] = 'nowOn'
        self.ranking.update(provider='official', snapshotId='live')
        for score in (19_999_992, 19_999_993):
            self.ranking['rows'][10].update(score=score, scoreExact=str(score))
            now += 31
            self.assertEqual(ask(), score)

    def test_timeout_and_failed_board_are_not_a_miss_or_an_exit(self):
        songs = self.catalog['events'][0]['challenges']
        songs.extend(dict(songs[0], id=str(i), musicId=str(100108+i)) for i in range(2, 5))

        def fetch(url, *args, **kwargs):
            if '/challenges/2/' in url:
                raise TimeoutError()
            if '/challenges/3/' in url:
                return 503, b'{}', {}
            if '/challenges/4/' in url:
                return 200, json.dumps(dict(self.ranking, challengeId='4', rows=self.ranking['rows'][:5])).encode(), {}
            return self.fetch(url, *args, **kwargs)

        self.archive.fetch = fetch
        answer = execute_watch(f'jp {PROFILE} 历史', self.repo)
        self.assertEqual([row.state for row in answer.histories[0].periods[0][1]],
                         ['', '查询超时', '读取失败', '暂无数据'])
        self.assertIn('查询超时', answer.text)
        self.assertNotIn('未进前百', answer.text)

    def test_local_read_error_only_surfaces_without_a_usable_public_observation(self):
        event = self.obs.events('jp', 12)[0]
        self.repo.event_cutoffs.history.writer.events = lambda region: (event,)

        def unavailable(*args, **kwargs):
            raise SourceError('history_unavailable')

        self.obs._local = unavailable
        self.obs.archive = None
        answer = execute_watch(f'jp {PROFILE} 历史', self.repo)
        self.assertEqual(answer.status, 'data_unavailable')
        self.assertIn('读取失败', answer.message)
        self.obs.archive = self.archive
        answer = execute_watch(f'jp {PROFILE} 历史', self.repo)
        row = answer.histories[0].periods[0][1][0]
        self.assertEqual((row.entry.rank, row.state), (11, ''))

    def test_invalid_board_is_not_presented_as_an_empty_history(self):
        self.ranking['eventId'] = '2'
        answer = execute_watch(f'jp {PROFILE} 历史', self.repo)
        self.assertEqual(answer.status, 'data_unavailable')
        self.assertIn('读取失败', answer.message)
        self.assertIsNone(self.lookup(self.ranking))

    def test_unstarted_boards_after_deadline_are_marked_in_order(self):
        songs = self.catalog['events'][0]['challenges']
        songs.extend(dict(songs[0], id=str(i), musicId=str(100108+i)) for i in range(2, 10))
        now = 0
        self.archive.monotonic = self.repo.event_cutoffs.monotonic = lambda: now
        finished = Event()
        original = self.obs._read

        def expire(event, song, *args, **kwargs):
            nonlocal now
            if song.challenge_id != '1':
                self.assertTrue(finished.wait(3))
                return ()
            rows = original(event, song, *args, **kwargs)
            now = 12
            finished.set()
            return rows

        self.obs._read = expire
        answer = execute_watch(f'jp {PROFILE} 历史', self.repo)
        self.assertEqual([r.state for r in answer.histories[0].periods[0][1]], [''] + ['查询超时'] * 8)
        self.assertEqual(len(self.calls), 2)

    def test_legacy_keeps_only_position_and_actual_identity(self):
        partial = deepcopy(self.ranking)
        partial['rows'] = [dict(partial['rows'][0], profileId=None, playerId=PROFILE), *partial['rows'][1:25]]
        snap = self.lookup(partial)
        self.assertFalse(snap.complete)
        self.assertNotIn(PROFILE, (k for k,v in snap.rows.items() if v.position == 1))

    def test_legacy_fills_missing_identities_without_replacing_known_local_players(self):
        self.obs._local = lambda *a, **kw: (Frame(OBS+1, {}, False),)
        self.assertTrue(self.lookup(self.ranking).legacy_archive)
        self.obs._local = lambda *a, **kw: (Frame(OBS-1, {PROFILE: Entry(1, 1, 500, None)}, False),)
        snap = self.lookup(self.ranking)
        self.assertFalse(snap.legacy_archive)
        self.assertEqual(snap.rows[PROFILE].score, 500)

    def test_identity_clock_and_source_fail_closed(self):
        original = self.ranking
        for change in ({'region':'tw'}, {'eventId':'2'}, {'challengeId':'2'}, {'musicId':'999'},
                       {'observedAtMs':START-1}, {'fetchedAtMs':OBS-50_000},
                       {'provider':'unknown'}, {'snapshotId':'unknown-version'}):
            with self.subTest(change=change):
                self.assertIsNone(self.lookup(dict(original, **change)))

    def test_non_archived_challenge_does_not_enable_legacy_fallback(self):
        self.catalog['events'][0]['challenges'][0]['status'] = 'ongoing'
        self.assertIsNone(self.lookup(self.ranking))

    def test_legacy_ranking_main_image_without_extra_note(self):
        from ournotes_bot.commands import resolve_command
        from ournotes_bot.rendering.cutoff_html import cutoff_sheets
        self.repo.event_cutoffs.history.events = lambda region: ()
        self.repo.event_cutoffs.history.active = 'haneoka'
        answer=resolve_command('/查榜线 jp id1',self.repo).cutoff
        sheet,=cutoff_sheets(answer,assets={},load=lambda *_:None,server_label='日服')
        self.assertTrue(sheet.model['boards'][0]['rows'])
        self.assertFalse(sheet.model['boards'][0]['status'])
        self.assertNotIn('旧档', answer.text)

    def test_early_tracker_history_keeps_compatible_public_legacy_board_separate(self):
        from dataclasses import replace
        live=self.obs.events('jp',12)[0]
        for missing in (False,True):
            with self.subTest(missing=missing):
                old=replace(live,source='tracker',provider=None,total_ranking_enabled=None,
                            start_ms=None if missing else START,end_ms=None if missing else END)
                self.repo.event_cutoffs.history.writer.events=lambda region:(old,)
                answer=execute_watch(f'jp {PROFILE} 历史 id1',self.repo)
                self.assertEqual(answer.status,'success',answer.message)
                self.assertEqual(answer.histories[0].periods[0][1][0].entry.rank,11)
                self.assertEqual(answer.filter_label, '')
                self.assertEqual(self.obs.read(old,old.songs[0],deadline=12),())
                projected = self.obs.events('jp',12)[0]
                self.assertEqual(projected.source,'tracker')
                self.assertIs(projected.total_ranking_enabled,False)
                self.assertEqual(projected.start_ms,old.start_ms)

    def test_early_tracker_history_does_not_rebind_to_conflicting_public_event(self):
        from dataclasses import replace
        live=self.obs.events('jp',12)[0]
        old=replace(live,source='tracker',provider=None,start_ms=START+1,end_ms=None)
        self.repo.event_cutoffs.history.writer.events=lambda region:(old,)
        self.assertEqual(self.obs.events('jp',12),())
        self.assertIsNone(self.obs.latest(old,old.songs[0],deadline=12))
