"""Public query and data boundaries, using versioned or synthetic offline records."""

import hashlib
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from ournotes_bot.commands import resolve_command
from ournotes_bot.config import Settings
from ournotes_bot.data import Skill
from ournotes_bot.domain.public_queries import ArenaRequest, PublicQueryError
from ournotes_bot.application.chat_tool_validation import CAPABILITIES, validate_arguments
from ournotes_bot.query import entity_lexicon
from ournotes_bot.query.event_cutoff_query import parse_cutoff, parse_natural_cutoff
from ournotes_bot.sources.haneoka import catalog_access
from ournotes_bot.sources.haneoka.catalog import validate
from ournotes_bot.sources.haneoka.public_queries import PublicQueries
from ournotes_bot.sources.moenotes_events import SourceError
from ournotes_bot.sources.moenotes_open import OpenClient
from test_info_queries import Repository, catalog, person
import test_query_spec as query_fixture


class CatalogFieldClaimsTests(unittest.TestCase):
    setUp = query_fixture.QuerySpecificationTests.setUp

    def ask(self, text):
        from ournotes_bot.application.chat_native_tools import TOOLS, execute
        return execute(TOOLS['field_query'], {}, text, self.repo).results[0]

    def test_note_level_and_skill_source_follow_the_owning_catalog(self):
        skill = Skill("liveSkill", "合成演出", "夹具技能。")
        self.repo.cards = [replace(self.repo.cards[0], skills=(skill,), catalog={"detail_loaded": True})]
        self.repo.support_cards = [replace(self.repo.support_cards[0], skills=(replace(skill, kind="supportSkill"),),
                                           catalog={"detail_loaded": True})]
        for source, number, label in (("yume", "100001", "Project Yume"), ("haneoka", "100014", "Haneoka")):
            if source == "haneoka":
                fixture = Path(__file__).parent / "fixtures/haneoka_catalog.json"
                snapshot = json.loads(fixture.read_bytes())["snapshot"]
                self.repo.data_source = source
                self.repo.songs, self.repo.cards, self.repo.support_cards = validate(snapshot, 1100)[0]
            questions = (number + " HD Note", number + " EX 等级",
                         f"成员卡 {self.repo.cards[0].id} LIVE技能", f"SNAP {self.repo.support_cards[0].id} 支援技能")
            for question in questions:
                with self.subTest(source=source, question=question):
                    answer = self.ask(question)
                    self.assertEqual(answer.status, "success", answer.short_text)
                    self.assertIn("来源：" + label, answer.short_text)
            # Legacy catalogs enrich color/mission fields through the Haneoka traits adapter.
            traits = self.ask(number + "的颜色是什么")
            self.assertIn("来源：Haneoka", traits.short_text)
            self.assertNotIn("Haneoka 日服", traits.short_text)

    def test_omitted_difficulty_missing_chart_and_unknown_song_stay_distinct(self):
        all_levels = self.ask("100001等级")
        self.assertEqual(all_levels.status, "success", all_levels.short_text)
        self.assertIn("HARD：Lv.20", all_levels.short_text)
        self.assertIn("EXPERT：Lv.25", all_levels.short_text)
        for question, code, text in (
            ("100001 EZ 等级", "data_unavailable", "该难度暂无资料"),
            ("陌生歌曲 EX 等级", "unknown_entity", "未找到"),
        ):
            with self.subTest(question=question):
                result = self.ask(question)
                self.assertEqual(result.status, code, result.short_text)
                self.assertIn(text, result.short_text)

    def test_counts_deduplicate_across_pages_and_distinguish_zero_for_each_kind(self):
        for attr in ("songs", "cards", "support_cards"):
            seed = getattr(self.repo, attr)[0]
            records = [replace(seed, id=seed.id + i) for i in range(34)]
            setattr(self.repo, attr, records + [records[-1]])
        for term, unit in (("歌曲", "首"), ("成员卡", "张"), ("留影卡", "张")):
            with self.subTest(term=term):
                matches = self.ask("蓝色" + term + "有多少" + unit)
                self.assertEqual(matches.status, "success", matches.short_text)
                self.assertIn("34 " + unit, matches.short_text)
                empty = self.ask("黄色" + term + "有多少" + unit)
                self.assertEqual(empty.status, "empty", empty.short_text)
                self.assertIn("0 " + unit, empty.short_text)

    def test_changing_alias_bytes_or_path_changes_the_sha256_identity(self):
        path = Path(os.environ["OURNOTES_ALIAS_FILE"]).resolve()
        for target in (path, path.with_name("second.json")):
            with patch.dict(os.environ, {"OURNOTES_ALIAS_FILE": str(target)}):
                for raw in (b'{"card":{"a":"1"}}', b'{"card": {"a": "1"}}'):
                    target.write_bytes(raw)
                    expected = hashlib.sha256(str(target).encode() + b"\0" + raw).digest()
                    self.assertEqual(entity_lexicon.alias_version(), int.from_bytes(expected, "big"))

    def test_omitted_filter_arrays_equal_explicit_empty_arrays(self):
        from ournotes_bot.query.song_query import parse_filter

        for name, question, args, optional in (
            ("song.search", "蓝色的歌曲", {"colors": [2]}, ("missions",)),
            ("song.search", "纯JUST的歌曲", {"mission_mode": "pure", "missions": ["JUST"]}, ("colors",)),
            ("member_card.search", "蓝色成员卡", {"colors": [2]},
             ("rarities", "live_categories", "gekisou_categories", "tags", "characters", "bands")),
            ("support_card.search", "EX SNAP有哪些", {"rarities": [10]},
             ("colors", "live_categories", "gekisou_categories", "characters", "bands")),
        ):
            with self.subTest(name=name, question=question):
                results = []
                for defaults in ({}, dict.fromkeys(optional, [])):
                    arguments = {"query": "", **args, **defaults}
                    checked = validate_arguments(arguments, CAPABILITIES[name], question,
                                                         self.repo)
                    self.assertIsNotNone(checked.spec, checked.invalid_fields)
                    results.append(checked.spec)
                self.assertEqual(results[0], results[1])
                if name == "song.search":
                    parsed = parse_filter(results[0].song_query, self.repo, force=True)
                    for key in optional:
                        self.assertEqual(getattr(parsed, key), ())
                else:
                    expected = {"type"} if "colors" in args else {"rarity"}
                    self.assertEqual({k for k, _ in results[0].card_request.filters.conditions()}, expected)

    def test_skill_search_preserves_type_and_keyword_without_authorizing_a_picture(self):
        name = "member_card.search"
        for kind, word in (("leader", "队长"), ("live", "LIVE"), ("gekisou", "激奏")):
            args = {"query": "", "skill_query": "得分提升", "skill_kind": kind}
            for question in (word+"技能得分提升的成员卡", "技能得分提升的成员卡",
                             word+"技能回复的成员卡", "你会选哪一张"):
                with self.subTest(kind=kind, question=question):
                    checked = validate_arguments(args, CAPABILITIES[name], question, self.repo)
                    self.assertEqual(checked.spec.skill_query, "得分提升")
                    self.assertEqual(checked.spec.skill_kind, kind)
                    self.assertTrue(checked.exploratory)

    def test_double_bounds_exclusions_and_two_song_questions_cannot_be_narrowed_by_the_model(self):
        for question, args in (
            ("蓝色至少25级并且低于27级的歌曲", {"colors": [2], "level_operator": "gte", "level": 25}),
            ("蓝色25至27级的歌曲", {"colors": [2]}), ("蓝色而且排除红色的歌曲", {"colors": [2]}),
            ("不是红色的歌", {"colors": [2]}),
        ):
            arguments = {"query": "", **args}
            result = validate_arguments(arguments, CAPABILITIES["song.search"], question, self.repo)
            self.assertIsNone(result.spec, question)
            self.assertEqual(result.code.value, "invalid_arguments", question)
        for question in ("迷星叫和合成乙 EXPERT", "100001 / 100002 EXPERT"):
            for proposed in ("迷星叫", "合成乙"):
                arguments = {"query": proposed, "difficulty": "EXPERT"}
                result = validate_arguments(arguments, CAPABILITIES["chart.get"], question, self.repo)
                self.assertIsNone(result.spec)
                self.assertEqual(result.code.value, "ambiguous", (question, proposed))

    def test_song_names_matching_color_difficulty_or_comparison_still_resolve_as_names(self):
        for name in ("蓝色", "EX", "至少", "红色EX以上", "至少25级"):
            with self.subTest(name=name):
                self.repo.songs[0] = replace(self.repo.songs[0], title=name, titles=(name,), localized={})
                result = self.ask(name + " HD Note")
                self.assertEqual(result.status, "success", result.short_text)
                self.assertIn(name + "（ID 100001）", result.short_text)
                self.assertIn("HARD：0 Notes", result.short_text)

    def test_model_cannot_smuggle_direct_commands_or_raw_query_parameters(self):
        for name, question in (("song.search", "蓝色的歌"), ("member_card.search", "蓝色成员卡"),
                               ("support_card.search", "蓝色留影卡")):
            for extra in ("song_query", "card_query", "command"):
                with self.subTest(capability=name, extra=extra):
                    args = {"query": "", "colors": [2], extra: "/查曲 全部"}
                    checked = validate_arguments(args, CAPABILITIES[name], question, self.repo)
                    self.assertIsNone(checked.spec)
                    self.assertIn(extra, checked.invalid_fields)


class CatalogDirectoryAndSourceClaimsTests(unittest.TestCase):
    def test_character_directory_orders_band_then_member_order_then_id(self):
        people = (person(7, "四宫宁月", band="乙", order=1), person(4, "峰月律", order=2),
                  person(8, "丙", order=2), person(9, "甲", order=1))
        repo = Repository(catalog(characters=people))
        directory = resolve_command("/查角色", repo).info
        self.assertEqual([row.command for row in directory.views[0].rows],
                         ["/查角色 9", "/查角色 4", "/查角色 8", "/查角色 7"])
        choices = resolve_command("/查角色 月", repo).info
        self.assertIn("角色候选", choices.text)
        self.assertEqual([row.command for row in choices.views[0].rows], ["/查角色 4", "/查角色 7"])

    def test_explicit_total_region_event_and_table_ignore_legacy_numeric_flag(self):
        direct = parse_cutoff("/查榜线 hk id1 总榜 20-40")
        local = parse_natural_cutoff("查榜线 hk id1 总榜 20-40")
        self.assertEqual(direct, local)
        self.assertEqual((direct.error, direct.server, direct.event_id, direct.board_scope, direct.mode, direct.ranks),
                         ("", "tw", "1", "total", "range", tuple(range(20, 41))))
        self.assertFalse(direct.numeric_only)
        self.assertEqual(parse_cutoff("/查榜线 hk id1 总榜 20-40 仅数值"), direct)
        self.assertEqual(parse_natural_cutoff("查榜线 hk id1 总榜 20-40 仅数值"), direct)

    def test_source_default_and_cache_ttl_allow_explicit_override(self):
        with patch.dict(os.environ, {}, clear=True), patch("ournotes_bot.config.load_dotenv"):
            settings = Settings.from_env()
            self.assertEqual((settings.data_source, settings.cache_ttl_hours), ("haneoka", 0.5))
            os.environ["OURNOTES_DATA_SOURCE"] = "yume"
            os.environ["OURNOTES_CACHE_TTL_HOURS"] = "6"
            settings = Settings.from_env()
            self.assertEqual((settings.data_source, settings.cache_ttl_hours), ("yume", 6.0))

    def test_token_replacement_at_same_path_changes_next_access_request(self):
        access = b'{"version":1,"group":"fixture"}'
        with tempfile.TemporaryDirectory() as folder, patch.object(catalog_access, "authorized_get",
                                                                  return_value=(access, {})) as fetch:
            path = Path(folder) / "synthetic-token"
            for value in ("first-fixture", "second-fixture"):
                path.write_text(value, encoding="ascii")
                catalog_access.check_access(path)
            self.assertEqual([item.args[-1] for item in fetch.call_args_list],
                             ["first-fixture", "second-fixture"])

    def test_open_not_found_keeps_region_and_challenge_and_minute_limit_is_shared(self):
        transport = Mock(return_value=(b'{"players":[]}', {}))
        client = OpenClient("fixture", transport=transport, monotonic=lambda: 10)
        for i in range(100):
            client.get(("jp", "tw", "kr", "en")[i % 4], "7", 12)
        with self.assertRaises(SourceError) as limited:
            client.get("jp", "9", 12)
        self.assertEqual(limited.exception.code, "minute_limit")
        self.assertEqual(transport.call_count, 100)

        transport = Mock(side_effect=SourceError("not_found"))
        client = OpenClient("fixture", transport=transport, monotonic=lambda: 10)
        with self.assertRaises(SourceError) as missing:
            client.get("tw", "37", 12)
        self.assertEqual(missing.exception.code, "not_found")
        paths = [call.args[0].split("/moenotes/")[1] for call in transport.call_args_list]
        self.assertEqual(paths, ["tw/event/challenge-ranking?challengeMusicId=37"])

    def test_arena_refuses_more_than_100_positions_in_request_or_response(self):
        data = {"region": "jp", "seasonId": "1", "bandId": "1", "start": 1, "end": 100,
                "rows": [{"rank": 1, "point": 0}] * 101}
        valid = {**data, "rows": [{"rank": 1, "point": 19, "name": "sample"}]}
        fetch = Mock(side_effect=[(200, json.dumps(obj).encode(), {}) for obj in (data, valid)])
        source = PublicQueries(fetch=fetch, clock=lambda: 2000)
        with self.assertRaises(PublicQueryError):
            source.board(ArenaRequest(band=1, mode="榜单", first=1, last=101), 1)
        fetch.assert_not_called()
        with self.assertRaises(PublicQueryError):
            source.board(ArenaRequest(band=1, mode="榜单", first=1, last=100), 1)
        fetch.assert_called_once()
        retry = source.board(ArenaRequest(band=1, mode="榜单", first=1, last=100), 1)
        self.assertEqual(json.loads(retry.body)["rows"][0]["point"], 19)
        self.assertEqual(fetch.call_count, 2)

    def test_bad_arena_refresh_preserves_the_last_good_time_and_recovers_on_next_query(self):
        for mode, ttl, thresholds in (("榜单", 60, ()), ("人数", 1800, (0,))):
            with self.subTest(mode=mode):
                request = ArenaRequest(band=1, mode=mode)
                valid = {"region": "jp", "seasonId": "1", "bandId": "1", "observedAtMs": 1000,
                         "serverTimeMs": 2000, "rows": [{"rank": 1, "point": 7, "name": "sample"}],
                         "tiers": [{"threshold": 0, "count": 5}]}
                bad = {**valid, "stale": "false"}
                recovered = {**valid, "observedAtMs": 1500}
                fetch = Mock(side_effect=[(200, json.dumps(row).encode(), {}) for row in (valid, bad, recovered)])
                now = 2000
                source = PublicQueries(fetch=fetch, clock=lambda: now)
                first = source.board(request, 1, thresholds)
                now += ttl - 0.01
                hit = source.board(request, 1, thresholds)
                self.assertEqual(hit.fetched_at, first.fetched_at)
                self.assertAlmostEqual(hit.age_seconds, 1 + ttl - 0.01)
                fetch.assert_called_once()
                now = 2000 + ttl
                with self.assertRaises(PublicQueryError) as err:
                    source.board(request, 1, thresholds)
                self.assertEqual(err.exception.status, "invalid_source")
                cached = source.cache[first.resource]
                self.assertEqual((cached.fetched_at, json.loads(cached.body)), (2000, valid))
                healthy = source.board(request, 1, thresholds)
                self.assertEqual((healthy.fetched_at, healthy.observed_ms, fetch.call_count), (now, 1500, 3))

    def test_concurrent_reads_coalesce_by_path_without_sharing_a_callers_projection(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        first, release = Event(), Event()
        calls = []

        def fetch(url, limit, timeout):
            calls.append(url)
            if url.endswith('/shared'):
                first.set()
                self.assertTrue(release.wait(5))
            return 200, b'{"value":1}', {}

        source = PublicQueries(fetch=fetch, clock=lambda: 2000)
        with ThreadPoolExecutor(3) as threads:
            owner = threads.submit(source.read, '/shared', project=lambda raw, data: ('en', data.pop('value')))
            self.assertTrue(first.wait(5))
            try:
                waiter = threads.submit(source.read, '/shared', project=lambda raw, data: ('tw', data['value']))
                other = threads.submit(source.read, '/another')
                self.assertEqual(other.result(timeout=3).resource, '/another')
            finally:
                release.set()
            self.assertEqual(owner.result(), ('en', 1))
            self.assertEqual(waiter.result(), ('tw', 1))
        self.assertEqual(len(calls), 2)
        self.assertFalse(source.pending)

    def test_queued_history_shares_source_errors_but_not_the_owners_stop(self):
        from concurrent.futures import ThreadPoolExecutor, wait
        from threading import Event
        from time import monotonic
        from ournotes_bot.domain.query_cancellation import thread_cancel_event
        from ournotes_bot.sources.haneoka import public_queries

        for reason in ('cancel', 'in_flight_cancel', 'batch_limit', 'timeout', 'source_429'):
            with self.subTest(reason=reason):
                queued, joined, stop, limited = Event(), Event(), Event(), Event()
                shift = 0
                clock = Mock(monotonic=lambda: monotonic() + shift)
                reply = (429, b'', {}) if reason == 'source_429' else (200, b'{"cutoffs":[]}', {})
                def respond(*args):
                    if reason == 'in_flight_cancel':
                        stop.set()
                    return reply

                fetch = Mock(side_effect=respond)
                source = PublicQueries(fetch=fetch)
                acquire = source.network.acquire

                def claim_slot(*args, **kwargs):
                    queued.set()
                    return acquire(*args, **kwargs)

                def join(*args, **kwargs):
                    joined.set()
                    return wait(*args, **kwargs)

                def owner():
                    token = thread_cancel_event.set(stop)
                    try:
                        return source.arena_timeline('jp', 2, 4, deadline=monotonic() + 2, limited=limited)
                    finally:
                        thread_cancel_event.reset(token)

                with (patch.object(public_queries, 'time', clock), patch.object(public_queries, 'wait', join),
                      patch.object(source.network, 'acquire', claim_slot), ThreadPoolExecutor(2) as pool):
                    with source.network, source.network, source.network:
                        first = pool.submit(owner)
                        self.assertTrue(queued.wait(3))
                        single = pool.submit(source.arena_timeline, 'jp', 2, 4)
                        self.assertTrue(joined.wait(3))
                        if reason == 'timeout':
                            shift = 3
                        elif reason == 'cancel':
                            stop.set()
                        elif reason == 'batch_limit':
                            limited.set()
                    with self.assertRaises(PublicQueryError) as err:
                        first.result(timeout=3)
                    expected = 'rate_limited' if reason in ('batch_limit', 'source_429') else 'data_unavailable'
                    self.assertEqual(err.exception.status, expected)
                    if reason == 'source_429':
                        with self.assertRaises(PublicQueryError) as shared:
                            single.result(timeout=3)
                        self.assertEqual(shared.exception.status, 'rate_limited')
                    else:
                        self.assertEqual(single.result(timeout=3)[100], {})
                fetch.assert_called_once()
                self.assertFalse(source.pending)

    def test_slow_overview_allows_an_independent_history_read(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, Lock

        two, three, release = Event(), Event(), Event()
        started, lock = [], Lock()

        def fetch(url, limit, timeout):
            band = int(url.split('/')[-2])
            with lock:
                started.append(band)
                if len(started) == 2:
                    two.set()
                if len(started) == 3:
                    three.set()
            if band <= 3:
                self.assertTrue(release.wait(5))
            return 200, b'{"cutoffs":[]}', {}

        source = PublicQueries(fetch=fetch)
        with ThreadPoolExecutor(2) as pool:
            overview = pool.submit(source.arena_timelines, 'jp', 2, range(1, 6))
            try:
                self.assertTrue(two.wait(3))
                three.wait(.2)
                single = pool.submit(source.arena_timeline, 'jp', 2, 4)
                self.assertTrue(three.wait(3))
                self.assertEqual(started[2], 4)
                self.assertEqual(single.result(timeout=3)[100], {})
            finally:
                release.set()
            histories = overview.result(timeout=3)
            self.assertEqual({key: value[100] for key, value in histories.items()}, {(2, b): {} for b in range(1, 6)})
        self.assertEqual(sorted(started), [1, 2, 3, 4, 5])
        self.assertFalse(source.pending)

    def test_overlapping_regions_reserve_the_same_opportunity_for_a_single_read(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, Lock

        started, lock = [], Lock()
        two, three, release = Event(), Event(), Event()

        def fetch(url, limit, timeout):
            region = url.split('/records/')[1].split('/')[0]
            with lock:
                started.append(region)
                if len(started) == 2:
                    two.set()
                if len(started) == 3:
                    three.set()
            if region != 'kr':
                self.assertTrue(release.wait(5))
            return 200, b'{"cutoffs":[]}', {}

        source = PublicQueries(fetch=fetch)
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(source.arena_timelines, 'jp', 2, [1, 2])
            try:
                self.assertTrue(two.wait(3))
                second = pool.submit(source.arena_timelines, 'tw', 2, [1, 2])
                self.assertFalse(three.wait(.2))
                self.assertEqual(source.arena_timeline('kr', 2, 1)[100], {})
                self.assertEqual(started[2], 'kr')
            finally:
                release.set()
            for job in (first, second):
                self.assertEqual([r[100] for r in job.result(timeout=3).values()], [{}, {}])
        self.assertFalse(source.pending)

    def test_arena_batch_stops_new_transfers_on_rate_limit_or_cancellation(self):
        from threading import Event
        from ournotes_bot.domain.query_cancellation import thread_cancel_event

        requests = [ArenaRequest(region='jp', band=b, mode='榜单', first=p, last=p+99)
                    for p in (1, 101, 401, 901) for b in range(1, 6)]
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                stop = Event()

                def fetch(url, limit, timeout):
                    self.assertGreater(timeout, 0)
                    self.assertLessEqual(timeout, 25)
                    if cancel:
                        stop.set()
                        return 502, b'', {}
                    return 429, b'', {'retry-after': '60'}

                transport = Mock(side_effect=fetch)
                source = PublicQueries(fetch=transport, clock=lambda: 2000)
                token = thread_cancel_event.set(stop)
                try:
                    pages = source.board_pages(requests, 2)
                finally:
                    thread_cancel_event.reset(token)
                self.assertEqual(len(pages), 20)
                self.assertTrue(1 <= transport.call_count <= 3)
                self.assertFalse(source.pending)
                code = 'data_unavailable' if cancel else 'rate_limited'
                self.assertTrue(all(isinstance(p, PublicQueryError) and p.status == code for p in pages.values()))

    def test_arena_recovers_after_wrong_release_or_malformed_directory(self):
        identity = dict(server="jp", releaseId="r-" + "e" * 20, sourceId="fixture")
        release = dict(schema="haneoka-resource-release-identity-v1", **identity)
        season = dict(seasonId=1, title="sample", startAt=100, endAt=200, leagues=[])
        arena = dict(schema="haneoka-arena-v1", identity=identity, entries={"1": season})
        fixtures = (dict(release, server="intl"), release, dict(arena, entries=[]), arena)
        fetch = Mock(side_effect=[(200, json.dumps(obj).encode(), {}) for obj in fixtures])
        source = PublicQueries(fetch=fetch, clock=lambda: 2000)
        for expected_reads in (1, 3):
            with self.assertRaises(PublicQueryError) as err:
                source.arena("jp")
            self.assertEqual(err.exception.status, "invalid_source")
            self.assertEqual(fetch.call_count, expected_reads)
        snapshot = source.arena("jp")
        self.assertEqual((snapshot.game_region, snapshot.source_id, fetch.call_count), ("jp", "fixture", 4))
        paths = [call.args[0] for call in fetch.call_args_list]
        self.assertEqual(paths[0], paths[1])
        self.assertEqual(paths[2], paths[3])

    def test_default_continuation_expires_at_ten_minutes_without_sliding_on_read(self):
        from ournotes_bot.query.continuation import ContextStore

        now = 1000
        store = ContextStore(clock=lambda: now)
        key = ("qq", "group", "user")
        ticket = store.begin(key)
        context = object()
        self.assertTrue(store.commit(ticket, context, confirmed=True))
        now += 599.999
        self.assertIs(store.get(key), context)
        now = 1600
        self.assertIsNone(store.get(key))
        self.assertFalse(store.active(ticket))

    def test_live_event_cutoffs_enforce_both_freshness_boundaries(self):
        from ournotes_bot.sources.haneoka.event_cutoffs import HaneokaEventCutoffRepository
        from test_haneoka_cutoffs import Fixture

        for age, freshness, score in ((120000, "fresh", 100), (120001, "stale", 100),
                                      (600000, "stale", 100), (600001, "stale", None)):
            with self.subTest(age_ms=age), tempfile.TemporaryDirectory() as folder:
                feed = Fixture()
                feed.fetched -= age
                source = HaneokaEventCutoffRepository(Path(folder), transport=feed,
                                                      clock=lambda: feed.now, monotonic=lambda: feed.now)
                event = source.event("jp", source.deadline())
                board = source.board(event, event.songs[0], source.deadline())
                self.assertEqual((board.freshness, board.score(1)), (freshness, score))

    def test_activity_directory_orders_by_start_and_id_before_undated(self):
        from test_info_queries import NOW, activity
        activities = (activity(11, "早", start=NOW - 2), activity(20, "缺日期", start=None, end=None),
                      activity(12, "同刻甲", start=NOW - 1), activity(17, "同刻乙", start=NOW - 1))
        repo = Repository(catalog(activities=activities))
        for command in ("/查活动 全部", "/查活动 列表", "/查活动ALL"):
            rows = resolve_command(command, repo).activity.views[0].rows
            self.assertEqual([row.command for row in rows], ["/查活动 17", "/查活动 12", "/查活动 11", "/查活动 20"])

    def test_cutoff_provider_switch_and_failed_refresh_keep_one_complete_snapshot(self):
        from ournotes_bot.sources.haneoka.event_cutoffs import HaneokaEventCutoffRepository
        from test_haneoka_cutoffs import Fixture

        feed = Fixture()
        provider = None

        def transport(url, timeout):
            raw, headers = feed(url, timeout)
            body = json.loads(raw)
            if "rows" in body and provider:
                body["provider"] = provider
            return json.dumps(body).encode(), headers

        with tempfile.TemporaryDirectory() as folder:
            source = HaneokaEventCutoffRepository(Path(folder), transport=transport,
                                                  clock=lambda: feed.now, monotonic=lambda: feed.now)
            event = source.event("jp", source.deadline())
            song = event.songs[0]
            def board():
                return source.board(event, song, source.deadline())
            first = board()
            self.assertEqual((first.time_kind, first.raw_ranks), ("tracker_observed_via_haneoka", (None,) * 3))
            provider = "official"
            feed.now += 61
            official = board()
            self.assertEqual((official.time_kind, official.contract_version),
                             ("official_observed_via_haneoka", "haneoka:challenge-ranking/2"))
            provider = "moenotes"
            feed.now += 61
            feed.fetched -= 1000
            feed.rows = [{"rank": 1, "score": 7}, None]
            bridge = board()
            self.assertEqual((bridge.provider, bridge.time_kind, bridge.scores, bridge.raw_ranks),
                             ("moenotes", "bridge_fetched_via_haneoka", (7, None), (None, None)))
            feed.now += 61
            feed.failure = True
            fallback = board()
            self.assertEqual((fallback.provider, fallback.time_kind, fallback.scores, fallback.fetched_ms),
                             (bridge.provider, bridge.time_kind, bridge.scores, bridge.fetched_ms))

    def test_pre_provider_disk_cache_cannot_infer_raw_ranks_from_row_positions(self):
        from ournotes_bot.sources.haneoka.event_cutoffs import HaneokaEventCutoffRepository, decode_board, event_identity
        from ournotes_bot.sources.moenotes_events import _Entry
        from test_haneoka_cutoffs import Fixture

        with tempfile.TemporaryDirectory() as folder:
            feed = Fixture()
            source = HaneokaEventCutoffRepository(Path(folder), transport=feed,
                                                  clock=lambda: feed.now, monotonic=lambda: feed.now)
            event = source.event("jp", source.deadline())
            song = event.songs[0]
            wire, _ = feed("https://fixture.invalid/api/v1/game/records/jp/events/1/challenges/11/ranking", 1)
            payload = decode_board(json.loads(wire), event, song)
            for field in ("provider", "snapshot_id", "display_ranks", "value_states", "observed_ms", "normalization_version"):
                payload.pop(field)
            ident = event_identity(event)
            digest = hashlib.sha256(json.dumps(ident[:4] + ident[5:]).encode()).hexdigest()
            old_key = f"board:jp:1:11:{digest}:avatar-v2"
            source._save(old_key, _Entry(payload, source._time_headers(payload), feed.now, feed.now))
            original = source._path(old_key).read_bytes()
            source.transport = Mock(side_effect=AssertionError("new fetch hides legacy read"))
            board = source.board(event, song, source.deadline())
            self.assertEqual((board.scores, board.raw_ranks, board.time_kind),
                             ((100, None, 0), (None, None, None), "tracker_observed_via_haneoka"))
            self.assertEqual(source._path(old_key).read_bytes(), original)

    def test_unknown_skill_mechanic_is_unconfirmed_without_model_generation(self):
        from ournotes_bot.ai_client import AIClient
        from ournotes_bot.sources.haneoka.haneoka_members import parse, UNKNOWN
        from test_haneoka_members import HaneokaMemberTests

        fixture = HaneokaMemberTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        skill = fixture.saved["documents"]["skills"]["7"]
        with patch.object(AIClient, "request", side_effect=AssertionError("model must not generate effects")) as model:
            known = parse(fixture.saved).summaries["51"]
            self.assertIn("120", known[1][0])
            skill["effects"][0]["triggerType"] = 999
            unknown = parse(fixture.saved).summaries["51"]
            self.assertEqual(unknown[1], UNKNOWN)
            self.assertEqual(unknown[0], known[0])
            model.assert_not_called()

    def test_legacy_board_positional_fields_and_new_defaults(self):
        from ournotes_bot.sources.moenotes_events import BoardSnapshot, EventSong

        song = EventSong("fixture", "1", "fixture")
        values = (song, (0,), 1000, 1100, 1200, 0.1, "status", ("note",), (0,), "quality",
                  ("123",), ("user",), "legacy", "legacy_time", "legacy_contract", (None,), 1300)
        board = BoardSnapshot(*values)
        old_names = ("song", "scores", "fetched_ms", "server_ms", "received_ms", "age_seconds", "status",
                     "notes", "observed_scores", "quality", "player_ids", "player_names", "source", "time_kind",
                     "contract_version", "player_details", "http_date_ms")
        self.assertEqual(tuple(getattr(board, name) for name in old_names), values)
        self.assertEqual((board.display_ranks, board.raw_ranks, board.value_states, board.provider,
                          board.snapshot_id, board.normalization_version, board.freshness, board.error_code,
                          board.game_region, board.observed_ms), ((), (), (), None, None, "legacy/1", "unknown", None, None, None))

    def test_declared_song_and_card_model_filter_values(self):
        song = CAPABILITIES["song.search"]
        for op in ("eq", "gte", "gt", "lte", "lt"):
            for difficulty in ("EASY", "NORMAL", "HARD", "EXPERT", "ALL"):
                args = dict(query="", level_operator=op, level=25, difficulty=difficulty,
                            colors=[1, 2, 3, 4, 5], integer_level=True,
                            mission_mode="exact", missions=["JUST", "COMBO", "LUCK"])
                self.assertEqual(song.invalid_fields(args), (), (op, difficulty))
        self.assertIn("level_operator", song.invalid_fields(dict(level_operator="between", level=25)))
        self.assertIn("missions", song.invalid_fields(dict(missions=["future"])))
        for name, rarities, invalid in (("member_card.search", [2, 3, 4, 20], 10),
                                        ("support_card.search", [2, 3, 4, 10], 20)):
            cap = CAPABILITIES[name]
            self.assertEqual(cap.invalid_fields(dict(rarities=rarities, gekisou_categories=["JUST","COMBO","LUCK"])), ())
            self.assertIn("rarities", cap.invalid_fields(dict(rarities=[invalid])))

    def test_static_jp_catalog_and_public_snapshot_show_respective_clock_offsets(self):
        from ournotes_bot.domain.public_queries import PublicSnapshot
        from ournotes_bot.query.public_queries import quality_lines
        from test_info_queries import activity, gacha

        repo = Repository(catalog(gachas=(gacha(7, "卡池", start=86400, end=172800),),
                                  activities=(activity(8, "活动", start=86400, end=172800),)))
        for command in ("/查卡池 7", "/查活动 8"):
            result = resolve_command(command, repo)
            text = (result.info or result.activity).text
            self.assertIn("1970-01-02 09:00", text)
            self.assertIn("UTC+9", text)
        snapshot = PublicSnapshot(b"{}", 86400, "fixture", observed_ms=86400000, server_ms=86400000)
        labels = quality_lines(snapshot)
        self.assertIn("来源观测：1970-01-02 08:00:00", labels)
        self.assertIn("本机接收：1970-01-02 08:00:00", labels)
        self.assertTrue(any("北京时间 UTC+8" in label for label in labels))

    def test_current_activity_commands_select_region_and_display_both_challenge_ids(self):
        from types import SimpleNamespace
        from test_info_queries import CurrentSource, NOW
        from ournotes_bot.sources.moenotes_events import EventSnapshot, EventSong

        for command, internal in (("jp", "jp"), ("hk", "tw"), ("kr", "kr"), ("en", "en")):
            event = EventSnapshot(internal, "42", "合成活动", "nowOn", (NOW-100)*1000, (NOW+100)*1000,
                                  (EventSong("8", "888", "曲名", collect_status="collecting"),), source="haneoka")
            feed = CurrentSource(event)
            repo = SimpleNamespace(event_cutoffs=feed, capture_catalog=lambda: catalog())
            result = resolve_command("/查活动 " + command + " 当前", repo).activity
            self.assertEqual(feed.calls, [internal])
            self.assertEqual(result.status, "success")
            for expected in ("合成活动", "活动 ID 42", "进行中", "开始：", "结束：", "歌曲 ID 888", "挑战 ID 8"):
                self.assertIn(expected, result.text)

    def test_catalog_freshness_rechecked_on_capture_at_configured_boundary(self):
        from test_haneoka_catalog import CatalogTests

        fixture = CatalogTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        repo = fixture.main_repo()
        repo.cache_ttl_hours = 0.5
        repo.load(refresh=True)
        fresh = repo.capture_catalog()
        self.assertEqual(fresh.cache_state, "fresh")
        checked = fixture.now
        count = fixture.fetch.call_count
        fixture.now = checked + 1799.999
        self.assertEqual(repo.capture_catalog().cache_state, "fresh")
        fixture.now = checked + 1800
        self.assertEqual(repo.capture_catalog().cache_state, "stale")
        self.assertEqual(fixture.fetch.call_count, count)
        self.assertEqual(fresh.cache_state, "fresh")


class CatalogRefreshClaimsTests(unittest.TestCase):
    def test_immediate_catalog_refresh_returns_to_half_hour_alignment(self):
        import asyncio
        from types import SimpleNamespace
        from ournotes_bot.application import runtime_tasks

        runs, sleeps = [], []
        now = 1100
        def refresh():
            runs.append(now)
        repo = SimpleNamespace(refresh=refresh, refresh_song_traits=lambda: None,
                               capture_catalog=lambda: SimpleNamespace(cache_state="fresh", songs=(1,)))
        owner = runtime_tasks.RuntimeTasks(repo, SimpleNamespace(cutoff_sampling_enabled=False),
                                           refresh_catalog_on_start=True)
        async def skip_thread(operation):
            return operation()
        async def delay(seconds):
            nonlocal now
            sleeps.append(seconds)
            if len(sleeps) == 2:
                raise asyncio.CancelledError()
            now += seconds
        actual_loop = owner.loop
        async def catalog_only(function, *args, **kwargs):
            if function == owner.refresh_catalog:
                await actual_loop(function, *args, **kwargs)
        def run_scheduled(coroutine):
            try:
                coroutine.send(None)
            except (StopIteration, asyncio.CancelledError):
                return
            self.fail("scheduler unexpectedly waited for external I/O")
        with patch.object(owner, "loop", catalog_only), patch.object(runtime_tasks, "finish_thread", skip_thread), \
                patch.object(runtime_tasks.time, "time", lambda: now), patch.object(asyncio, "sleep", delay), \
                patch.object(asyncio, "create_task", run_scheduled):
            owner.start()
        self.assertEqual(runs, [1100, 1800])
        self.assertEqual(sleeps, [700, 1800])
