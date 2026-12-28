"""Catalog publication must not make hot status reads wait for source I/O."""

import asyncio
import copy
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from ournotes_bot.commands import handle_command, resolve_command
from ournotes_bot.data import DataError, SongRepository
from ournotes_bot.query.continuation import catalog_version
from ournotes_bot.query.continuation import capture_context, Operation, CHANGED
from ournotes_bot.query.entity_lexicon import alias_version
from ournotes_bot.sources.haneoka import catalog
from ournotes_bot.application import replies
from ournotes_bot.application.runtime_tasks import RuntimeTasks
from ournotes_bot.domain.query_cancellation import thread_cancel_event
from ournotes_bot.domain.query_policy import CURRENT_POLICY
from ournotes_bot.query import card_catalog


class ObservedLock:
    """Signal a named worker's lock attempt before it can wait on the real lock."""

    def __init__(self, lock, attempts):
        self.lock, self.attempts = lock, attempts

    def __enter__(self):
        event = self.attempts.get(threading.current_thread().name)
        if event is not None:
            event.set()
        self.lock.acquire()
        return self

    def __exit__(self, *args):
        self.lock.release()


class CatalogConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.saved = json.loads((Path(__file__).parent / "fixtures/haneoka_catalog.json").read_bytes())["snapshot"]
        self.saved["documents"]["jp"].setdefault("ui-marks", {})
        for doc in self.saved['documents'].values():
            doc.setdefault('ui-marks', {})
            doc.setdefault('progression', {key: [] for key in ('memberCardLevels','memberCardRanks','supportCardLevels','supportCardRanks')})
            doc.setdefault('events', {'entries': {}})
            doc.setdefault('gacha', {'entries': {}})
        self.now = 1100.
        self.visibility = {"version": 1, "group": "guest"}
        self.catalog_calls, self.meta_calls = [], []
        self.source = catalog.CatalogRepository(Path(self.temp.name) / "catalog.json",
                                                fetch=self.fetch_catalog, clock=lambda: self.now)
        self.repo = SongRepository("", Path(self.temp.name) / "main.json",
                                   data_source="haneoka")
        self.repo._catalog_repository = self.source

    def fetch_catalog(self, url, limit, timeout):
        self.catalog_calls.append(url)
        if urlsplit(url).path == "/api/v1/content-visibility":
            return catalog.encoded(self.visibility), {}
        server, resource = urlsplit(url).path.split("/")[-2:]
        identity = self.saved["identities"][server]
        value = identity if resource == "release" else self.saved["documents"][server][resource]
        ids = parse_qs(urlsplit(url).query).get("id")
        if ids:
            value = {"items": {key: value[key] for key in ids}, "missing": []}
        return catalog.encoded(value), {"x-haneoka-release-id": identity["releaseId"],
                                        "x-haneoka-source-id": identity["sourceId"]}


    def test_practice_owner_uses_only_live_saved_guest_charts(self):
        from ournotes_bot.domain.regions import REGIONS
        self.repo.refresh()
        publication = self.repo.practice_publication()
        self.assertIsNotNone(publication)
        self.catalog_calls.clear()
        for code in ('jp', 'tw'):
            region = REGIONS[code]
            songs = self.repo.practice_songs(publication, region)
            self.assertTrue(songs)
            self.assertEqual({s.catalog['chart_source']['identity']['server'] for s in songs}, {region.catalog})
        self.assertEqual(self.catalog_calls, [])
        publication.withdrawn = True
        self.assertIsNone(self.repo.practice_publication())
        self.assertFalse(self.repo.practice_songs(publication, REGIONS['jp']))
        self.assertIsNone(self.source.metrics_documents('jp', publication.snapshot['identities']['jp']))
        publication.withdrawn = False
        self.now += 7 * 3600
        self.assertIsNone(self.repo.practice_publication())

    def test_invalid_international_refresh_preserves_readers_and_dates(self):
        from ournotes_bot.domain.regions import REGIONS
        for server, hour in (("jp", 1), ("intl", 2)):
            self.saved["documents"][server]["songs"]["100014"]["publishedAt"] = [1767225600000 + hour * 3600000]
        self.repo.refresh()
        disk = self.source.path.read_bytes()
        reader = self.repo.capture_query_view()
        versions = copy.deepcopy(self.saved["identities"])
        self.saved["identities"]["intl"]["releaseId"] = "r-" + "e" * 20
        self.saved["documents"]["intl"]["cards"]["1"].pop("raw")
        self.catalog_calls.clear()
        self.now += 50
        self.repo.refresh()
        self.assertEqual(self.repo.cache_state, "stale")
        self.assertEqual(self.source.path.read_bytes(), disk)
        self.assertEqual(reader.cache_state, "fresh")
        calls = len(self.catalog_calls)
        for code, hour in (("jp", 10), ("tw", 10), ("kr", 11), ("en", 2)):
            region = REGIONS[code]
            view = self.repo.for_query_region(region)
            self.assertEqual(view.metadata["data_version"], versions[region.catalog]["releaseId"])
            song = next(s for s in view.songs if s.id == 100014)
            self.assertEqual(song.catalog["available_at"], f"2026/01/01 {hour:02}:00")
            for command in (f"/查曲 {code} 100014", f"/查卡 {code} 1", f"/查留影卡 {code} 1"):
                with patch.object(replies, "render_prepared", side_effect=lambda text, *_: replies.PreparedReply(text)):
                    answer = replies.prepare_reply(command, self.repo, None, log_content=False)
                self.assertEqual(answer.business_status, "success")
                self.assertNotIn("1970-01-01 08:18 UTC+08:00", answer.text)
        self.assertEqual(len(self.catalog_calls), calls)
        self.assertIn("沿用旧资料", handle_command("/数据状态", self.repo))

    def test_stale_catalog_preserves_captions_pages_and_fallbacks(self):
        self.repo.refresh()
        self.now += 10
        with patch.object(self.source, "fetch", side_effect=TimeoutError):
            self.repo.refresh()
        self.assertEqual(self.repo.cache_state, "stale")
        first = replies.PreparedReply("正文", b"image", image_commands=("/查谱面 100014",),
                                      fallback_texts=("备用正文",))
        second = replies.PreparedReply("第二页", b"image2")
        paged = replies.PreparedReply("列表", pages=(first, second))
        for command in ("/查曲 jp 100014", "/查卡 jp 1", "/查留影卡 jp 1"):
            for rendered in (first, paged):
                with self.subTest(command=command, pages=len(rendered.pages)), \
                        patch.object(replies, "render_prepared", return_value=rendered):
                    answer = replies.prepare_reply(command, self.repo, None, log_content=False)
                    self.assertEqual(answer.business_status, "success")
                    self.assertEqual(answer.text, rendered.text)
                    self.assertEqual(answer.image_caption, rendered.image_caption)
                    self.assertEqual(answer.fallback_texts, rendered.fallback_texts)
                    self.assertEqual(answer.pages, rendered.pages)

    def test_manual_refresh_cannot_reuse_withdrawn_cards_after_candidate_failure(self):
        self.repo.refresh()
        for doc in self.saved["documents"].values():
            del doc["cards"]["51"]
            doc["catalog"]["resources"]["cards"]["count"] -= 1
        self.saved["documents"]["intl"]["cards"]["1"].pop("raw")
        report = self.repo.synchronize_catalog(force=True)
        self.assertEqual(report["code"], "no_available_data")
        self.assertFalse(self.repo.capture_catalog().cards)
        self.assertIsNone(self.source._read_public_snapshot())
        with self.assertRaises((ValueError, KeyError)):
            self.repo.current_query_view()

    def test_same_identity_bad_projection_must_be_fetched_again(self):
        self.repo.refresh()
        card = self.saved["documents"]["intl"]["cards"]["1"]
        raw = card.pop("raw")
        self.repo.refresh()
        with self.assertRaises((ValueError, KeyError)):
            self.repo.current_query_view()
        card["raw"] = raw
        self.assertEqual(self.repo.synchronize_catalog()["code"], "synchronized")

    def test_invalid_scope_cannot_fall_back_to_a_previous_guest_release(self):
        self.repo.refresh(scheduled=True)
        self.visibility = {"group": "unexpected", "version": 2}
        self.saved["documents"]["intl"]["cards"]["1"].pop("raw")
        with self.assertRaises(DataError):
            self.repo.refresh(scheduled=True)
        self.assertFalse(self.repo.cards)
        self.assertFalse(self.source.path.exists())

    def test_first_guest_version_is_not_a_revocation(self):
        self.repo.refresh()
        disk = self.source.path.read_bytes()
        self.saved["documents"]["intl"]["cards"]["1"].pop("raw")
        self.repo.refresh(scheduled=True)
        self.assertEqual(self.repo.cache_state, "stale")
        self.assertEqual(self.source.path.read_bytes(), disk)
        self.assertTrue(self.repo.cards)

    def test_rejected_same_release_survives_restart_until_revalidated(self):
        self.repo.refresh()
        card = self.saved["documents"]["intl"]["cards"]["1"]
        raw = card.pop("raw")
        self.repo.refresh()
        restarted = catalog.CatalogRepository(self.source.path, fetch=self.fetch_catalog, clock=lambda: self.now)
        restarted.load(prefer_public_cache=True)
        self.assertEqual(restarted.state, "stale")
        with self.assertRaises((ValueError, KeyError)):
            restarted.current_with_info()
        card["raw"] = raw
        restarted.current_with_info()
        self.catalog_calls.clear()
        restarted.current_with_info()
        self.assertEqual(len(self.catalog_calls), 2)
        self.assertEqual(restarted.state, "stale")
        self.assertEqual(restarted.synchronize_with_info()[-1]["code"], "synchronized")
        cold = catalog.CatalogRepository(self.source.path, fetch=self.fetch_catalog, clock=lambda: self.now)
        cold.load(prefer_public_cache=True)
        self.assertEqual(cold.state, "cached")

    def test_index_or_early_batch_withdrawal_survives_later_failure(self):
        doc = self.saved["documents"]["jp"]
        rows = doc["cards"]
        for num in range(500, 500 + 101 - len(rows)):
            row = copy.deepcopy(rows["1"])
            old = row["assetId"]
            row["cardId"] = row["raw"]["_id"] = num
            row["assetId"] = row["raw"]["_assetID"] = num + 1000
            row["images"] = {k: v.replace(f"/{old}/", f"/{num+1000}/") for k, v in row["images"].items()}
            rows[str(num)] = row
        doc["catalog"]["resources"]["cards"]["count"] = len(rows)

        def fetch(url, *args):
            raw, headers = self.fetch_catalog(url, *args)
            if urlsplit(url).path.endswith("/jp/cards"):
                ids = parse_qs(urlsplit(url).query).get("id", [])
                if ids and (case == "index" or len(ids) == 1):
                    raise TimeoutError()
                if not ids and case in ("index", "disagree"):
                    return catalog.encoded({**rows, "1": {"cardId": 1, "__contentPreview": True}}), headers
                if ids and case in ("batch", "wrong_id"):
                    page = json.loads(raw)
                    page["items"]["1"] = {"cardId": 1 if case == "batch" else 2, "__contentPreview": True}
                    return catalog.encoded(page), headers
            return raw, headers

        for case in ("offline", "wrong_id", "index", "batch", "disagree"):
            with self.subTest(case=case):
                self.source.fetch = self.fetch_catalog
                self.repo.refresh()
                self.assertTrue(self.source.path.exists())
                self.source.fetch = fetch
                if case in ("offline", "wrong_id"):
                    self.repo.refresh()
                    self.assertEqual(self.repo.cache_state, "stale")
                    self.assertTrue(self.source.path.exists())
                else:
                    with self.assertRaises(DataError):
                        self.repo.refresh()
                    self.assertFalse(self.source.path.exists())
                    self.assertFalse(self.repo.capture_catalog().cards)

    def test_new_local_preview_retires_detail_borrowed_from_peer(self):
        for server, resource, group in (("jp", "cards", 1), ("intl", "support-cards", 2)):
            doc = self.saved["documents"][server]
            rows = doc[resource]
            spec = doc["catalog"]["resources"][resource]
            original = rows.pop("51")
            region = catalog.REGIONS["jp" if server == "jp" else "tw"]

            def fetch(url, *args):
                path = urlsplit(url).path
                if path.endswith(f"/{server}/{resource}"):
                    if "id" in parse_qs(urlsplit(url).query):
                        if case != "batch":
                            raise TimeoutError()
                    elif case != "index":
                        _, headers = self.fetch_catalog(url, *args)
                        return catalog.encoded({k: {catalog.ENTITIES[resource]: int(k)} for k in rows}), headers
                if case == "batch" and path.endswith(f"/{server}/skill-reference"):
                    raise TimeoutError()
                return self.fetch_catalog(url, *args)

            for case in ("timeout", "index", "batch"):
                with self.subTest(server=server, case=case):
                    rows.pop("51", None)
                    spec["count"] = len(rows)
                    self.source.fetch = self.fetch_catalog
                    self.repo.refresh()
                    result = self.source.regional_result(self.source.saved_publication, region, stale=False)
                    self.assertIn(51, [card.id for card in result[0][group]])
                    if case != "timeout":
                        rows["51"] = {catalog.ENTITIES[resource]: 51, "__contentPreview": True}
                        spec["count"] = len(rows)
                    self.source.fetch = fetch
                    if case == "timeout":
                        self.repo.refresh()
                        self.assertEqual(self.repo.cache_state, "stale")
                        self.assertTrue(self.source.path.exists())
                    else:
                        with self.assertRaises(DataError):
                            self.repo.refresh()
                        self.assertIsNone(self.source.saved_publication)
                        self.assertFalse(self.source.path.exists())
            rows["51"] = original
            spec["count"] = len(rows)

    def test_bad_sibling_cannot_hide_an_identified_batch_preview(self):
        def fetch(url, *args):
            raw, headers = self.fetch_catalog(url, *args)
            if urlsplit(url).path.endswith("/jp/cards") and "id" in parse_qs(urlsplit(url).query):
                batch = json.loads(raw)
                rows = batch["items"]
                rows["26"] = {"cardId": 99, "__contentPreview": True}
                if case != "bad_only":
                    rows["1"] = {"cardId": 1, "__contentPreview": True}
                if case == "wrong_source":
                    headers["x-haneoka-source-id"] = "not-this-source"
                first = "1" if case == "valid_first" else "26"
                batch["items"] = {first: rows[first], **rows}
                raw = json.dumps(batch).encode()
            return raw, headers

        for case in ("bad_only", "wrong_source", "valid_first", "valid_last"):
            with self.subTest(case=case):
                self.source.fetch = self.fetch_catalog
                self.repo.refresh()
                self.source.fetch = fetch
                if case in ("bad_only", "wrong_source"):
                    self.repo.refresh()
                    self.assertEqual(self.repo.cache_state, "stale")
                    self.assertTrue(self.source.path.exists())
                else:
                    with self.assertRaises(DataError):
                        self.repo.refresh()
                    self.assertFalse(self.source.path.exists())

    def test_quarantine_failure_denies_restart_until_public_resync(self):
        for block_unlink in (False, True):
            with self.subTest(block_unlink=block_unlink):
                self.source.fetch = self.fetch_catalog
                self.repo.refresh(scheduled=True)
                self.visibility["version"] += 1
                def offline(url, *args):
                    if url.endswith("content-visibility"):
                        return self.fetch_catalog(url, *args)
                    raise TimeoutError()

                self.source.fetch = offline
                unlink = Path.unlink
                def remove(path, **kwargs):
                    if block_unlink and path == self.source.path:
                        raise PermissionError()
                    return unlink(path, **kwargs)

                with patch.object(os, "replace", side_effect=PermissionError()), patch.object(Path, "unlink", remove):
                    with self.assertRaises(DataError):
                        self.repo.refresh(scheduled=True)
                self.assertFalse(self.repo.capture_catalog().cards)
                self.assertEqual(self.source.path.exists(), block_unlink)
                cold = catalog.CatalogRepository(self.source.path, fetch=offline, clock=lambda: self.now)
                with self.assertRaises(DataError):
                    cold.load(prefer_public_cache=True)
                cold.fetch = self.fetch_catalog
                cold.load(refresh=True, guest_version=self.visibility["version"])
                self.assertTrue(cold._read_public_snapshot())
                self.assertFalse(cold._revoked_path.exists())

    def test_rollback_projection_blocks_peer_fallback_and_restores_visible_peer(self):
        for resource in ("cards", "support-cards"):
            row = self.saved["documents"]["jp"][resource]["51"]
            row.update(__contentPreview=True, prefix=["must-not-persist"])
            if resource == "cards":
                for key in ("raw", "assetId", "images"):
                    row.pop(key)
        self.repo.refresh()
        body = self.source.path.read_bytes()
        self.assertNotIn(b"must-not-persist", body)
        legacy = json.loads(body)["snapshot"]
        legacy.pop("public-card-rows")
        current = self.source._read()
        for resource in ("cards", "support-cards"):
            for doc in legacy["documents"].values():
                self.assertNotIn("51", doc[resource])
                self.assertEqual(doc["catalog"]["resources"][resource]["count"], len(doc[resource]))
            self.assertNotIn("images", current["documents"]["jp"][resource]["51"])
            self.assertIn("raw", current["documents"]["intl"][resource]["51"])
        for snapshot, count in ((legacy, 6), (current, 7)):
            for code in ("jp", "tw"):
                records, _ = catalog.validate(snapshot, self.now, region=catalog.REGIONS[code])
                for group in records[1:]:
                    self.assertEqual(len(group), 6 if code == "jp" else count)

        # An old envelope with the same visible records still needs migration.
        old = catalog.encoded(current)
        self.source.path.write_bytes(catalog.encoded({
            "snapshot": current, "sha256": hashlib.sha256(old).hexdigest(),
        }))
        cold = catalog.CatalogRepository(self.source.path, fetch=self.fetch_catalog, clock=lambda: self.now)
        cold.load(prefer_public_cache=True)
        self.assertEqual(cold.synchronize_with_info()[-1]["code"], "upstream_unchanged")
        migrated = json.loads(self.source.path.read_bytes())["snapshot"]
        self.assertNotIn("51", migrated["documents"]["jp"]["cards"])
        self.assertIn("51", migrated["public-card-rows"]["intl"]["cards"])
        # Even with a valid checksum an extension cannot overwrite a visible row.
        moved = migrated["public-card-rows"]["intl"]["cards"]
        moved["1"] = migrated["documents"]["intl"]["cards"]["1"]
        self.source.path.write_bytes(catalog.encoded({
            "snapshot": migrated, "sha256": hashlib.sha256(catalog.encoded(migrated)).hexdigest(),
        }))
        self.assertIsNone(cold._read_public_snapshot())

    def test_public_withdrawal_precedes_later_collection_failure(self):
        self.repo.refresh()
        for doc in self.saved["documents"].values():
            del doc["cards"]["51"]
            doc["catalog"]["resources"]["cards"]["count"] -= 1
        del self.saved["documents"]["intl"]["ui-marks"]
        with self.assertRaises(DataError):
            self.repo.refresh()
        self.assertFalse(self.repo.capture_catalog().cards)
        self.assertFalse(self.source.path.exists())

    def test_unknown_visibility_retires_old_formal_detail(self):
        self.repo.refresh()
        self.saved["documents"]["intl"]["cards"]["1"]["__contentPreview"] = None
        with self.assertRaises(DataError):
            self.repo.refresh()
        self.assertFalse(self.source.path.exists())
        self.assertTrue(self.source.path.with_suffix(".json.withdrawn").exists())

    def test_current_query_withdrawal_retires_local_cache(self):
        self.repo.refresh()
        for doc in self.saved["documents"].values():
            del doc["cards"]["51"]
            doc["catalog"]["resources"]["cards"]["count"] -= 1
        self.saved["identities"]["intl"]["releaseId"] = "r-" + "d" * 20
        view = self.repo.for_query_access(False).current_query_view()
        self.assertNotIn(51, [c.id for c in view.cards])
        self.assertNotIn(51, [c.id for c in self.repo.cards])
        health = self.source.path.with_name("taki-catalog-health.json")
        self.assertEqual({r["status"] for r in json.loads(health.read_bytes())["servers"].values()}, {"unavailable"})
        self.assertFalse(self.source.path.exists())
        self.repo.refresh()
        self.assertTrue(self.repo.cards)
        self.assertNotIn(51, [c.id for c in self.repo.cards])

    def test_changed_guest_scope_blocks_invalid_refresh_even_after_restart(self):
        self.repo.refresh(scheduled=True)
        disk = self.source.path.read_bytes()
        self.visibility["version"] += 1
        card = self.saved["documents"]["intl"]["cards"]["1"]
        raw = card.pop("raw")
        with self.assertRaises(DataError):
            self.repo.refresh(scheduled=True)
        self.assertFalse(self.repo.capture_catalog().cards)
        for command in ("/查曲 jp 100014", "/查卡 jp 1", "/查曲 tw 100014", "/查卡 en 1"):
            answer = replies.prepare_reply(command, self.repo, None, log_content=False)
            self.assertEqual(answer.business_status, "data_unavailable")
        self.assertFalse(self.source.path.exists())
        self.assertEqual(self.source.path.with_suffix(".json.withdrawn").read_bytes(), disk)
        restarted = catalog.CatalogRepository(self.source.path, fetch=self.fetch_catalog, clock=lambda: self.now)
        with self.assertRaises(DataError):
            restarted.load(prefer_public_cache=True)
        card["raw"] = raw
        self.repo.refresh(scheduled=True)
        self.assertEqual(self.repo.cache_state, "fresh")
        self.assertIsNotNone(restarted._read_public_snapshot())

    def test_scheduled_reuse_preserves_persistence_and_forced_refresh(self):
        self.repo.refresh(scheduled=True)
        published = self.source.saved_publication
        before = self.repo.capture_catalog()
        disk = self.source.path.read_bytes()
        self.catalog_calls.clear()
        self.now += 1760
        with patch.object(self.source, '_collect', side_effect=AssertionError), \
                patch.object(self.source, '_read', side_effect=AssertionError), \
                patch.object(self.source, '_write', side_effect=AssertionError):
            self.repo.refresh(scheduled=True)
        after = self.repo.capture_catalog()
        self.assertIs(self.source.saved_publication, published)
        self.assertIs(before.songs, after.songs)
        self.assertEqual(after.cache_state, 'cached')
        self.assertEqual(after.metadata['identity_checked_at'], self.now)
        self.assertNotIn('identity_checked_at', before.metadata)
        self.assertEqual(after.last_successful_sync_at, before.last_successful_sync_at)
        self.assertEqual(self.source.path.read_bytes(), disk)
        self.assertEqual([urlsplit(u).path for u in self.catalog_calls], [
            '/api/v1/content-visibility', '/api/v1/servers/jp/release', '/api/v1/servers/intl/release'])
        self.now += 1800
        self.repo.refresh(scheduled=True)
        self.assertIsNot(self.source.saved_publication, published)
        self.assertEqual(self.repo.cache_state, 'fresh')
        current = self.source.saved_publication
        self.repo.refresh()
        self.assertIsNot(self.source.saved_publication, current)

    def test_scheduled_reuse_needs_a_live_proof_and_obeys_shorter_ttl(self):
        self.repo.refresh(scheduled=True)
        cold = catalog.CatalogRepository(self.source.path, ttl_hours=0.25, fetch=self.fetch_catalog,
                                         clock=lambda: self.now)
        self.repo._catalog_repository = cold
        self.repo.load(prefer_public_cache=True)
        disk_copy = cold.saved_publication
        self.assertIsNotNone(disk_copy)
        self.repo.refresh(scheduled=True)
        self.assertIsNot(cold.saved_publication, disk_copy)
        self.now += 901
        self.repo.refresh(scheduled=True)
        self.assertEqual(cold.state, 'fresh')
        cold.ttl = 0
        self.repo.refresh(scheduled=True)
        self.assertEqual(cold.state, 'fresh')

    def test_full_refresh_releases_borrowed_query_slot_without_mutating_readers(self):
        self.repo.refresh(scheduled=True)
        borrowed, result = self.source.current_query_publication()
        self.assertIs(borrowed, self.source.saved_publication)
        self.repo.refresh()
        self.assertIsNot(self.source.saved_publication, borrowed)
        self.assertEqual(self.source.cache_metrics()['publications'], 1)
        self.assertIs(self.source.metrics_documents('jp', borrowed.snapshot['identities']['jp']),
                      self.source.saved['documents']['jp'])
        self.assertEqual(result[0][0], self.repo.songs)
        self.assertIsNot(result[0][0], self.repo.songs)

    def test_admin_same_version_checks_file_and_access_without_redecoding(self):
        self.repo.haneoka_token_file = self.source.token_file = self.source.path.with_name('dummy')
        access = SimpleNamespace(key=(1, 'member', b'fixture'), fetcher=lambda: self.fetch_catalog)
        with patch.object(self.source, '_access', return_value=access) as check:
            self.repo.refresh()
            before = self.source.authorized_catalog()
            self.now += 12
            with patch.object(self.source, '_read', side_effect=AssertionError), \
                    patch.object(self.source, '_collect', side_effect=AssertionError), \
                    patch.object(self.source, '_write', side_effect=AssertionError):
                self.assertEqual(self.repo.synchronize_catalog()['code'], 'upstream_unchanged')
            self.assertIs(self.source.authorized_catalog(), before)
            self.assertEqual(check.call_count, 2)
            self.repo.synchronize_catalog(force=True)
            self.assertIsNot(self.source.authorized_catalog(), before)

    def test_schedule_rechecks_public_scope_disk_and_both_servers(self):
        self.repo.refresh(scheduled=True)
        def full():
            self.now += 5
            previous = self.source.saved_publication
            self.repo.refresh(scheduled=True)
            self.assertEqual(self.repo.cache_state, 'fresh')
            self.assertIsNot(self.source.saved_publication, previous)
        self.saved['identities']['intl']['releaseId'] = 'r-' + 'a' * 20
        full()
        self.saved['identities']['jp']['sourceId'] = 'updated-jp'
        self.saved['documents']['jp']['catalog']['sourceId'] = 'updated-jp'
        full()
        self.visibility['version'] += 1
        full()
        raw = self.source.path.read_bytes()
        self.source.path.write_bytes(raw[:-1] + b'?')
        full()
        self.assertEqual(self.source._read()['fetched_at'], self.now)
        self.visibility['group'] = 'not-guest'
        full()
        self.visibility['group'] = 'guest'
        full()
        with patch.object(self.source, 'probe_identities', side_effect=OSError('offline')), \
                patch.object(self.source, '_collect', side_effect=OSError('offline')):
            self.repo.refresh(scheduled=True)
        self.assertEqual(self.repo.cache_state, 'stale')
        full()

    def test_scheduled_reuse_revalidates_authorization_and_expires(self):
        self.source.ttl = 1800
        self.repo.cache_ttl_hours = 0.5
        policy = CURRENT_POLICY.set(SimpleNamespace(haneoka_unpublished=True))
        self.addCleanup(CURRENT_POLICY.reset, policy)
        self.repo.haneoka_token_file = self.source.token_file = self.source.path.with_name('dummy')
        access = SimpleNamespace(key=(1, 'member', b'fixture'), fetcher=lambda: self.fetch_catalog)
        with patch.object(self.source, '_access', return_value=access) as check:
            self.repo.refresh(scheduled=True)
            auth = self.source.authorized_catalog()
            self.assertIsNotNone(auth)
            self.assertIsNot(self.source.saved_publication, auth.publication)
            self.now += 1760
            self.repo.refresh(scheduled=True)
            self.assertIs(self.source.authorized_catalog().publication, auth.publication)
            self.now += 41
            self.assertIs(self.source.authorized_catalog().publication, auth.publication)
            view = self.repo.for_query_access(True).capture_catalog()
            self.assertEqual(view.cache_state, 'fresh')
            self.assertEqual(view.metadata['identity_checked_at'], self.now - 41)
            self.assertNotIn('identity_checked_at', auth.result[1])
            self.assertNotIn('authorized_snapshot', self.repo.for_query_access(False).metadata)
            self.now += 1760
            self.assertIsNone(self.source.authorized_catalog())
            self.repo.refresh(scheduled=True)
            prior = self.source.authorized_catalog()
            access.key = (2, 'member', b'rotated')
            self.repo.refresh(scheduled=True)
            self.assertIsNot(self.source.authorized_catalog().publication, prior.publication)
            check.return_value = None
            self.repo.refresh(scheduled=True)
            self.assertIsNone(self.source.authorized_catalog())
            self.assertEqual(check.call_count, 5)

    def advance(self, *, withdraw=True):
        self.saved = copy.deepcopy(self.saved)
        self.now += 100
        # The later publication deliberately has a lexically smaller release.
        self.saved["identities"]["jp"]["releaseId"] = "r-00000000000000000000"
        for server in ("jp", "intl"):
            songs = self.saved["documents"][server]["songs"]
            if withdraw:
                songs.pop(next(reversed(songs)))
            else:
                songs["100014"]["musicTitle"] = ["Updated title"] * 5
            self.saved["documents"][server]["catalog"]["resources"]["songs"]["count"] = len(songs)

    def start(self, action, *, name=None):
        done, outcome = threading.Event(), {}

        def run():
            try:
                outcome["result"] = action()
            except BaseException as exc:
                outcome["error"] = exc
            finally:
                done.set()

        thread = threading.Thread(target=run, daemon=True, name=name)
        thread.start()
        return thread, done, outcome

    def finish(self, worker):
        thread, done, outcome = worker
        thread.join(5)
        self.assertFalse(thread.is_alive(), "worker did not stop")
        if "error" in outcome:
            raise outcome["error"]
        return outcome.get("result")

    def cleanup_workers(self, release, *workers):
        release.set()
        for worker in workers:
            if worker is not None:
                worker[0].join(5)
        self.assertFalse(any(worker[0].is_alive() for worker in workers if worker is not None))
        for worker in workers:
            if worker is not None and "error" in worker[2]:
                raise worker[2]["error"]

    def previous_version(self):
        # Original hash contract: list repr, metadata, both source settings, aliases.
        digest = hashlib.sha256()
        for value in (self.repo.metadata, self.repo.songs, self.repo.cards, self.repo.support_cards,
                      self.repo.chart_source, self.repo.data_source):
            digest.update(repr(value).encode("utf-8"))
        digest.update(str(alias_version()).encode("ascii"))
        return digest.hexdigest()

    def test_hot_status_completes_while_refresh_http_is_paused(self):
        self.repo.load()
        expected = handle_command("/数据状态", self.repo)
        entered, release = threading.Event(), threading.Event()

        def paused(url, limit, timeout):
            if "/jp/release?" in url:
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("refresh fixture was not released")
            return self.fetch_catalog(url, limit, timeout)

        reader = None
        with patch.object(self.source, "fetch", side_effect=paused):
            writer = self.start(self.repo.refresh)
            try:
                self.assertTrue(entered.wait(3), "refresh did not reach HTTP")
                reader = self.start(lambda: handle_command("/数据状态", self.repo))
                self.assertTrue(reader[1].wait(1), "hot status waited for unrelated catalog HTTP")
                self.assertFalse(writer[1].is_set())
                actual = self.finish(reader)
                self.assertEqual(actual, expected)
            finally:
                self.cleanup_workers(release, writer, reader)

    def test_hot_catalog_reads_do_not_wait_for_cache_write(self):
        self.repo.load()
        before = self.repo.capture_catalog()
        old_status, old_version = handle_command("/数据状态", self.repo), catalog_version(self.repo)
        self.advance(withdraw=False)
        entered, release = threading.Event(), threading.Event()
        original = self.source._write

        def paused(candidate):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("cache write fixture was not released")
            original(candidate)

        reader = None
        with patch.object(self.source, "_write", side_effect=paused):
            writer = self.start(self.repo.refresh)
            try:
                self.assertTrue(entered.wait(3))
                reader = self.start(lambda: (self.repo.capture_catalog(),
                                            handle_command("/数据状态", self.repo), catalog_version(self.repo)))
                self.assertTrue(reader[1].wait(1), "hot read waited for disk I/O")
                self.assertEqual(self.finish(reader), (before, old_status, old_version))
                self.assertFalse(writer[1].is_set())
            finally:
                self.cleanup_workers(release, writer, reader)
        after = self.repo.capture_catalog()
        self.assertEqual((len(after.songs), after.metadata["data_version"], after.cache_state),
                         (2, "r-00000000000000000000", "fresh"))
        self.assertEqual(after.songs[0].title, "Updated title")
        self.assertEqual(after.last_successful_sync_at, after.metadata["cached_at"])

    def test_related_readers_wait_for_complete_publication(self):
        self.repo.load()
        self.advance()
        entered, release = threading.Event(), threading.Event()
        readers = []
        names = ("view", "version", "status")
        attempts = {name: threading.Event() for name in names}
        self.repo._song_lock = ObservedLock(self.repo._song_lock, attempts)
        original = SongRepository.__setattr__

        def paused(repo, name, value):
            original(repo, name, value)
            if repo is self.repo and name == "songs":
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("publication fixture was not released")

        actions = (self.repo.capture_catalog, lambda: catalog_version(self.repo),
                   lambda: handle_command("/数据状态", self.repo))
        with patch.object(SongRepository, "__setattr__", paused):
            writer = self.start(self.repo.refresh)
            try:
                self.assertTrue(entered.wait(3))
                for name, action in zip(names, actions):
                    worker = self.start(action, name=name)
                    readers.append(worker)
                    self.assertTrue(attempts[name].wait(1), f"{name} did not capture publication")
                    self.assertFalse(worker[1].is_set(), f"{name} consumed partial publication")
            finally:
                self.cleanup_workers(release, writer, *readers)
        expected = tuple(action() for action in actions)
        self.assertEqual(tuple(self.finish(worker) for worker in readers), expected)
        self.assertIsNotNone(expected[0].records_version)

    def test_refresh_is_serialized_through_publication(self):
        self.repo.load()
        entered, release, second_attempt = threading.Event(), threading.Event(), threading.Event()
        self.repo._catalog_refresh_lock = ObservedLock(self.repo._catalog_refresh_lock,
                                                      {"second-refresh": second_attempt})
        original = self.source.load
        calls = []

        def paused(refresh=False):
            result = original(refresh)
            calls.append(result[1]["data_version"])
            if len(calls) == 1:
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("first load fixture was not released")
            return result

        second = None
        with patch.object(self.source, "load", side_effect=paused):
            first = self.start(self.repo.refresh)
            try:
                self.assertTrue(entered.wait(3))
                self.advance()
                second = self.start(self.repo.refresh, name="second-refresh")
                self.assertTrue(second_attempt.wait(1))
                self.assertEqual(len(calls), 1, "second preparation overtook first publication")
                self.assertFalse(second[1].is_set())
            finally:
                self.cleanup_workers(release, first, second)
        self.assertEqual(calls, ["r-2d7fe14470e2e90b2aae", "r-00000000000000000000"])
        self.assertEqual(self.repo.metadata["data_version"], calls[-1])
        self.assertEqual(self.source._read()["identities"]["jp"]["releaseId"], calls[-1])

    def test_failed_refresh_keeps_verified_facts_and_recovers(self):
        self.repo.load()
        before = self.repo.capture_catalog()
        with patch.object(self.source, "fetch", side_effect=OSError("offline")):
            self.repo.refresh()
        stale = self.repo.capture_catalog()
        self.assertEqual(stale.cache_state, "stale")
        self.assertEqual(stale.metadata, before.metadata)
        self.assertEqual([s.id for s in stale.songs], [s.id for s in before.songs])
        self.assertEqual(stale.last_successful_sync_at, before.last_successful_sync_at)
        self.advance()
        self.repo.refresh()
        self.assertEqual(self.repo.cache_state, "fresh")
        self.assertEqual(len(self.repo.songs), 1)

    def test_withdrawal_blocks_new_readers_during_failed_write(self):
        self.repo.load()
        disk = self.source.path.read_bytes()
        self.advance()
        entered, release = threading.Event(), threading.Event()

        def paused(candidate):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("cache write fixture was not released")
            raise OSError("disk full")

        reader = None
        with patch.object(self.source, "_write", side_effect=paused):
            writer = self.start(self.repo.refresh)
            try:
                self.assertTrue(entered.wait(3))
                reader = self.start(self.repo.capture_catalog)
                self.assertTrue(reader[1].wait(1), "hot read waited for disk I/O")
                self.assertFalse(self.finish(reader).songs)
                self.assertFalse(writer[1].is_set())
            finally:
                self.cleanup_workers(release, writer, reader)
        self.assertEqual(self.repo.cache_state, "unsaved")
        self.assertEqual(len(self.repo.songs), 1)
        self.assertFalse(self.source.path.exists())
        self.assertEqual(self.source.path.with_suffix(".json.withdrawn").read_bytes(), disk)
        self.repo.refresh()
        self.assertEqual(self.repo.cache_state, "fresh")
        self.assertTrue(self.source.path.exists())

    def test_release_watch_retries_unsaved_catalog_without_another_switch(self):
        from ournotes_bot.application.runtime_tasks import _CatalogWatch
        self.repo.load()
        before = self.source.path.read_bytes()
        self.advance(withdraw=False)
        self.repo.public_queries.fetch = lambda url, *args: (200, *self.fetch_catalog(url, *args))
        save = self.source._write
        recovered = threading.Event()

        def write(candidate):
            if write_mock.call_count == 1:
                raise OSError("temporary failure")
            digest = save(candidate)
            recovered.set()
            return digest

        async def scenario():
            owner = RuntimeTasks(self.repo, SimpleNamespace(cutoff_sampling_enabled=False))
            try:
                owner.tasks.append(asyncio.create_task(owner.loop(owner.refresh_catalog, 10**10, True)))
                self.assertTrue(await asyncio.to_thread(recovered.wait, 8))
            finally:
                await owner.close()

        with patch.object(self.source, '_write', side_effect=write) as write_mock, \
                patch.object(_CatalogWatch, 'interval', .05), patch.object(_CatalogWatch, 'retry_interval', .05):
            asyncio.run(scenario())
        self.assertEqual(write_mock.call_count, 2)
        self.assertNotEqual(before, self.source.path.read_bytes())
        self.assertEqual(self.source._read()['identities'], self.saved['identities'])
        self.assertEqual(self.repo.cache_state, 'fresh')

    def test_release_switch_discards_cached_and_late_arena_identity(self):
        import time
        self.repo.load()
        public = self.repo.public_queries
        started, resume = threading.Event(), threading.Event()
        old = self.saved['identities']['jp']

        def fetch(url, *args):
            raw, headers = self.fetch_catalog(url, *args)
            if threading.current_thread().name == 'old-query':
                started.set()
                self.assertTrue(resume.wait(8))
            return 200, raw, headers

        public.fetch = fetch
        def read():
            return public._release('jp', time.monotonic() + 10)

        worker = self.start(read, name='old-query')
        try:
            self.assertTrue(started.wait(3))
            self.advance(withdraw=False)
            self.repo.refresh(scheduled=True)
            self.assertEqual(read(), self.saved['identities']['jp'])
        finally:
            resume.set()
        self.assertEqual(self.finish(worker), old)
        self.assertEqual(read(), self.saved['identities']['jp'])

    def test_unsaved_publication_keeps_last_success_and_disk_recovers(self):
        self.repo.load()
        old = self.repo.capture_catalog()
        old_disk = self.source.path.read_bytes()
        self.advance(withdraw=False)
        with patch.object(self.source, "_write", side_effect=OSError("disk full")):
            self.repo.refresh()
        current = self.repo.capture_catalog()
        self.assertEqual((current.cache_state, len(current.songs)), ("unsaved", 2))
        self.assertEqual(current.songs[0].title, "Updated title")
        self.assertEqual(current.last_successful_sync_at, old.last_successful_sync_at)
        self.assertNotEqual(current.metadata["cached_at"], old.metadata["cached_at"])
        self.assertEqual(self.source.path.read_bytes(), old_disk)
        self.repo.load()  # Hot unsaved state must not claim a successful save.
        self.assertEqual(self.repo.cache_state, "unsaved")
        self.repo.refresh()
        self.assertEqual(self.repo.cache_state, "fresh")
        self.assertEqual(self.repo.last_successful_sync_at, self.repo.metadata["cached_at"])
        self.assertNotEqual(self.source.path.read_bytes(), old_disk)

    def test_cold_failure_and_unexpected_exception_release_refresh_lock(self):
        with patch.object(self.source, "fetch", side_effect=OSError("offline")):
            with self.assertRaises(DataError):
                self.repo.load()
        empty = self.repo.capture_catalog()
        self.assertEqual((empty.songs, empty.metadata, empty.cache_state), ([], {}, "unknown"))
        self.repo.load()
        old = self.repo.capture_catalog()
        with patch.object(self.source, "load", side_effect=LookupError("unexpected")):
            with self.assertRaises(LookupError):
                self.repo.refresh()
        self.assertEqual(self.repo.capture_catalog(), old)
        worker = self.start(self.repo.refresh)
        self.finish(worker)
        self.assertEqual(self.repo.cache_state, "fresh")

    def test_captured_records_survive_later_refresh_including_nested_mappings(self):
        self.repo.load()
        view = self.repo.capture_catalog()
        expected = copy.deepcopy(view)
        original_version = catalog_version(self.repo)
        self.advance()
        self.repo.refresh()
        self.assertEqual(view, expected)
        current = self.repo.capture_catalog()
        self.assertIsNot(current.songs, view.songs)
        self.assertIsNot(current.metadata, view.metadata)
        self.assertIsNot(current.cards[0].catalog, view.cards[0].catalog)
        self.assertIsNot(current.cards[0].localized, view.cards[0].localized)
        self.assertNotEqual(catalog_version(self.repo), original_version)

    def test_direct_query_uses_one_publication_through_parse_text_and_render(self):
        for stage in ('execute', 'text', 'render'):
            with self.subTest(stage=stage):
                for docs in self.saved['documents'].values():
                    docs['cards']['1']['prefix'] = ['NeedleTitle', '', '', '', '']
                    docs['cards']['26']['prefix'] = ['OtherTitle', '', '', '', '']
                self.repo.synchronize_catalog(force=True)
                before = self.repo.capture_catalog()
                old_source = before.source_snapshot
                rendered = []

                def publish():
                    self.saved = copy.deepcopy(self.saved)
                    for docs in self.saved['documents'].values():
                        docs['cards']['1']['prefix'] = ['DifferentTitle', '', '', '', '']
                        docs['cards']['26']['prefix'] = ['NeedleTitle', '', '', '', '']
                    # Keep release labels unchanged: publication content still changes.
                    writer = self.start(lambda: self.repo.synchronize_catalog(force=True))
                    self.assertTrue(writer[1].wait(2), 'query held publication lock')
                    self.finish(writer)

                execute = card_catalog.execute_card_request
                text = replies.handle_command

                def execute_after_refresh(request, view):
                    if stage == 'execute':
                        publish()
                    return execute(request, view)

                def text_after_refresh(content, view, **kwargs):
                    if stage == 'text':
                        publish()
                    return text(content, view, **kwargs)

                def render_after_refresh(reply, result, view, locale, candidate):
                    if stage == 'render':
                        publish()
                    rendered.append(tuple((c.id, c.title) for c in result.catalog.cards))
                    self.assertIs(view.capture_source_snapshot(), old_source)
                    self.assertIs(view.capture_catalog().source_snapshot, old_source)
                    self.assertEqual(view.capture_catalog().metadata, before.metadata)
                    self.assertEqual(view.search_cards('NeedleTitle')[0].id, 1)
                    self.assertIsNotNone(candidate)
                    return replies.PreparedReply(reply, context=candidate)

                with patch.object(card_catalog, 'execute_card_request', side_effect=execute_after_refresh), \
                     patch.object(replies, 'handle_command', side_effect=text_after_refresh), \
                     patch.object(replies, 'render_prepared', side_effect=render_after_refresh):
                    prepared = replies.prepare_reply('/查卡 NeedleTitle', self.repo, None)
                self.assertEqual(rendered, [((1, 'NeedleTitle'),)])
                self.assertIn('NeedleTitle', prepared.text)
                self.assertNotIn('DifferentTitle', prepared.text)
                self.assertEqual([c.id for c in card_catalog.query_cards('NeedleTitle', self.repo).cards], [26])
                self.assertIsNot(self.repo.capture_catalog().source_snapshot, old_source)

    def test_query_view_has_no_source_io_and_keeps_methods_bound_to_capture(self):
        self.repo.load()
        calls = len(self.catalog_calls)
        view = self.repo.capture_query_view()
        self.assertIs(view.capture_query_view(), view)
        self.assertIs(view.cards, self.repo.cards)
        self.assertIsNot(view.metadata, self.repo.metadata)
        before = copy.deepcopy(view.capture_catalog())
        self.assertEqual(len(self.catalog_calls), calls)
        self.advance()
        self.repo.refresh()
        self.assertEqual(view.capture_catalog(), before)
        self.assertIs(view.search.__self__, view)
        self.assertIs(view.card_with_detail.__self__, view)
        self.assertEqual(len(view.search('', 20)), 0)
        self.assertEqual(len(view.songs), 2)
        self.assertEqual(len(self.repo.songs), 1)
        legacy = SongRepository('', Path(self.temp.name) / 'legacy.json')
        self.assertIs(legacy.capture_query_view(), legacy)

    def test_direct_query_keeps_alias_snapshot_until_text_and_context_finish(self):
        self.repo.load()
        aliases = Path(self.temp.name) / 'aliases.json'
        aliases.write_text(json.dumps({'card': {'probe-alias': '1'}}), encoding='utf-8')
        text = replies.handle_command

        def change_alias(content, view, **kwargs):
            aliases.write_text(json.dumps({'card': {'probe-alias': '26'}}), encoding='utf-8')
            return text(content, view, **kwargs)

        def render(reply, result, view, locale, candidate):
            self.assertIsNotNone(candidate)
            self.assertEqual(candidate.version[0], catalog_version(view))
            return replies.PreparedReply(str(result.catalog.cards[0].id), context=candidate)

        with patch.dict(os.environ, {'OURNOTES_ALIAS_FILE': str(aliases)}), \
             patch.object(replies, 'render_prepared', side_effect=render):
            with patch.object(replies, 'handle_command', side_effect=change_alias):
                first = replies.prepare_reply('/查卡 probe-alias', self.repo, None)
            second = replies.prepare_reply('/查卡 probe-alias', self.repo, None)
        self.assertEqual((first.text, second.text), ('1', '26'))
        self.assertNotEqual(first.context.version, second.context.version)

    def test_followup_reads_captured_catalog_while_owner_refreshes(self):
        self.repo.load()
        old_cards = self.repo.cards
        context = capture_context(resolve_command('/查卡 1', self.repo), self.repo)
        followup = replies.execute_followup

        def refresh_then_execute(context, operation, view):
            self.advance()
            self.repo.refresh()
            self.assertIs(view.cards, old_cards)
            return followup(context, operation, view)

        with patch.object(replies, 'execute_followup', side_effect=refresh_then_execute), \
             patch.object(replies, 'render_prepared', side_effect=lambda text, *args: replies.PreparedReply(text)):
            reply = replies.prepare_followup(context, Operation('detail', ''), self.repo)
        self.assertIn(old_cards[0].title, reply.text)
        self.assertNotEqual(reply.text, CHANGED)
        self.assertEqual(replies.prepare_followup(context, Operation('detail', ''), self.repo).text, CHANGED)

    def test_cli_direct_query_uses_the_same_local_capture_contract(self):
        from ournotes_bot import main
        self.repo.load()
        token_file = self.repo.cache_file.with_name('haneoka-token')
        settings = SimpleNamespace(data_base='', cache_file=self.repo.cache_file,
                                   cache_ttl_hours=6, chart_source='moenotes', data_source='haneoka',
                                   haneoka_token_file=token_file)
        args = SimpleNamespace(mode='query', message=['/查曲'])

        def answer(content, view):
            self.advance()
            self.repo.refresh()
            self.assertIsNot(view, self.repo)
            self.assertEqual((len(view.songs), len(self.repo.songs)), (2, 1))
            return handle_command(content, view)

        with patch.object(main, 'SongRepository', return_value=self.repo) as factory, \
             patch.object(main, 'AIQueryParser'), patch.object(self.repo, 'load'), \
             patch('ournotes_bot.sources.cutoff_history.configure_sources'), \
             patch.object(main, 'handle_command', side_effect=answer), patch('builtins.print') as output:
            main.run_local(args, settings)
        self.assertEqual(factory.call_args.kwargs['haneoka_token_file'], token_file)
        self.assertTrue(output.called)

    def test_version_hash_uses_captured_references_without_holding_publication_lock(self):
        self.repo.load()
        entered, release = threading.Event(), threading.Event()

        class PausedMetadata(dict):
            def __repr__(metadata):
                if threading.current_thread().name == "hash-reader":
                    entered.set()
                    if not release.wait(5):
                        raise RuntimeError("hash fixture was not released")
                return dict.__repr__(metadata)

        self.repo.metadata = PausedMetadata(self.repo.metadata)
        expected = catalog_version(self.repo)
        reader = self.start(lambda: catalog_version(self.repo), name="hash-reader")
        writer = None
        try:
            self.assertTrue(entered.wait(1))
            self.advance()
            writer = self.start(self.repo.refresh)
            self.assertTrue(writer[1].wait(1), "publication waited for catalog hashing")
            self.finish(writer)
            self.assertFalse(reader[1].is_set())
        finally:
            self.cleanup_workers(release, reader, writer)
        self.assertEqual(self.finish(reader), expected)
        self.assertNotEqual(catalog_version(self.repo), expected)

    def test_unowned_records_use_legacy_content_fingerprint(self):
        self.repo.load()
        self.repo.songs = list(reversed(self.repo.songs))
        self.assertIsNone(self.repo.capture_catalog().records_version)
        self.assertEqual(catalog_version(self.repo), self.previous_version())

    def test_metadata_and_alias_changes_invalidate_cached_records_version(self):
        self.repo.load()
        before = catalog_version(self.repo)
        records_version = self.repo.capture_catalog().records_version
        self.repo.metadata = {**self.repo.metadata, 'last_successful_sync_at': 'fixture-new-sync'}
        self.assertEqual(self.repo.capture_catalog().records_version, records_version)
        self.assertNotEqual(catalog_version(self.repo), before)
        current = catalog_version(self.repo)
        with patch('ournotes_bot.query.continuation.alias_version', return_value=-123):
            self.assertNotEqual(catalog_version(self.repo), current)

    def test_concurrent_cold_loads_initialize_one_source(self):
        entered, release, second_attempt = threading.Event(), threading.Event(), threading.Event()
        self.repo._catalog_repository = None
        self.repo._catalog_refresh_lock = ObservedLock(self.repo._catalog_refresh_lock,
                                                      {"second-load": second_attempt})

        def construct(path, ttl_hours, *, token_file):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("constructor fixture was not released")
            return self.source

        second = None
        with patch.object(catalog, "CatalogRepository", side_effect=construct) as factory:
            first = self.start(self.repo.load)
            try:
                self.assertTrue(entered.wait(1))
                second = self.start(self.repo.load, name="second-load")
                self.assertTrue(second_attempt.wait(1))
                self.assertEqual(factory.call_count, 1)
                self.assertFalse(second[1].is_set())
            finally:
                self.cleanup_workers(release, first, second)
            self.assertEqual(factory.call_count, 1)
        self.assertEqual(self.repo.cache_state, "cached")
        self.assertEqual(len(self.repo.songs), 2)


class CatalogWorkerTests(unittest.IsolatedAsyncioTestCase):
    def release_fixture(self):
        from ournotes_bot.sources.haneoka.public_queries import PublicQueries
        ids = {s: dict(schema='haneoka-resource-release-identity-v1', server=s,
                       releaseId='r-' + 'a' * 20, sourceId='src') for s in ('jp', 'intl')}
        self.remote = copy.deepcopy(ids)
        self.seen = []

        def fetch(url, limit, timeout):
            self.assertTrue(url.endswith('/release?projection=identity'))
            server = url.split('/')[-2]
            self.seen.append(server)
            return 200, json.dumps(self.remote[server]).encode(), {}

        snapshot = SimpleNamespace(source_snapshot={'identities': ids}, cache_state='fresh',
                                   metadata={}, songs=[], last_successful_sync_at=None)
        repo = SimpleNamespace(data_source='haneoka', public_queries=PublicQueries(fetch=fetch),
                               capture_catalog=lambda: snapshot, refresh_song_traits=lambda: None)
        self.published = threading.Event()

        def publish(*, scheduled):
            self.assertTrue(scheduled)
            snapshot.source_snapshot = {'identities': copy.deepcopy(self.remote)}
            self.published.set()

        repo.refresh = Mock(side_effect=publish)
        owner = RuntimeTasks(repo, SimpleNamespace(cutoff_sampling_enabled=False))
        self.addAsyncCleanup(owner.close)
        return owner, repo

    async def test_arena_change_wakes_one_catalog_owner_and_detaches(self):
        owner, repo = self.release_fixture()
        public = repo.public_queries
        owner.tasks.append(asyncio.create_task(owner.loop(owner.refresh_catalog, 10**10, True)))
        await asyncio.sleep(0)
        public.on_arena_release(self.remote['intl'])
        await asyncio.sleep(0)
        self.assertFalse(self.seen)
        self.remote['intl']['releaseId'] = 'r-' + 'b' * 20
        await asyncio.to_thread(lambda: [public.on_arena_release(self.remote['intl']) for _ in range(15)])
        self.assertTrue(await asyncio.to_thread(self.published.wait, 3))
        await owner.close()
        self.assertIsNone(public.on_arena_release)
        repo.refresh.assert_called_once_with(scheduled=True)
        self.assertEqual(self.seen, ['jp', 'intl'])

    async def test_release_timer_bypasses_cached_identity_and_detects_source_change(self):
        from ournotes_bot.application.runtime_tasks import _CatalogWatch
        import time
        owner, repo = self.release_fixture()
        watch = _CatalogWatch(repo)
        repo.public_queries._release('jp', time.monotonic() + 3)
        self.seen.clear()
        self.assertFalse(watch.changed())
        self.remote['jp']['sourceId'] = 'new-source'
        with patch.object(_CatalogWatch, 'interval', .05):
            owner.tasks.append(asyncio.create_task(owner.loop(owner.refresh_catalog, 10**10, True)))
            self.assertTrue(await asyncio.to_thread(self.published.wait, 3))
            await owner.close()
        repo.refresh.assert_called_once_with(scheduled=True)
        self.assertEqual(self.seen[:4], ['jp', 'intl', 'jp', 'intl'])

    async def test_poll_does_not_seed_arena_cache_or_share_failed_requests(self):
        from ournotes_bot.domain.public_queries import PublicQueryError
        owner, repo = self.release_fixture()
        public = repo.public_queries
        started, resume = threading.Event(), threading.Event()

        def fetch(url, limit, timeout):
            server = url.split('/')[-2]
            if '/arena?' in url:
                ident = dict(server=server, sourceId=self.remote[server]['sourceId'],
                             releaseId=parse_qs(urlsplit(url).query)['release'][0])
                body = dict(schema='haneoka-arena-v1', identity=ident, entries={
                    '1': dict(seasonId=1, title='test', startAt=1, endAt=2, leagues=[])})
                return 200, json.dumps(body).encode(), {}
            if server == 'intl' and not started.is_set():
                started.set()
                self.assertTrue(resume.wait(5))
                raise OSError('probe timeout')
            return 200, json.dumps(self.remote[server]).encode(), {}

        public.fetch = fetch
        task = asyncio.create_task(asyncio.to_thread(public.catalog_releases))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 3))
            self.remote['jp']['releaseId'] = 'r-' + 'd' * 20
            for region, server in [('jp', 'jp'), ('hk', 'intl')]:
                arena = await asyncio.wait_for(asyncio.to_thread(public.arena, region), 2)
                self.assertEqual(arena.release, self.remote[server]['releaseId'])
            previous = copy.deepcopy(self.remote)
            self.remote['intl']['sourceId'] = 'replacement'
            public.catalog_published(previous, self.remote)
            self.assertEqual(public.arena('hk').source_id, 'replacement')
        finally:
            resume.set()
            with self.assertRaises(PublicQueryError):
                await task

    async def test_release_rate_limit_defers_regular_refresh_until_retry(self):
        from ournotes_bot.application.runtime_tasks import _CatalogWatch
        owner, repo = self.release_fixture()
        public = repo.public_queries
        public.clock = Mock(return_value=1000)
        public.fetch = Mock(return_value=(429, b'', {'retry-after': '120'}))
        watch = _CatalogWatch(repo)
        watch.wake.set()
        with self.assertLogs('ournotes_bot.application.runtime_tasks', level='WARNING'):
            await watch.wait(.25, owner)
        self.assertGreater(watch.retry_at, 0)
        self.assertIn('/api/v1/servers/jp/release?projection=identity', public.cooldowns)
        result = owner.refresh_catalog()
        self.assertEqual(result, {'code': 'rate_limited', 'retry_after': 120})
        repo.refresh.assert_not_called()
        self.assertEqual(public.fetch.call_count, 1)
        public.clock.return_value += 120
        self.assertEqual(owner.refresh_catalog()['code'], 'fresh')
        repo.refresh.assert_called_once_with(scheduled=True)

    async def test_release_backoff_shared_by_both_transports_and_scoped_by_server(self):
        from ournotes_bot.sources.haneoka import transport
        from ournotes_bot.sources.haneoka.public_queries import PublicQueries
        from ournotes_bot.domain.public_queries import PublicQueryError
        owner, repo = self.release_fixture()
        jp = transport.ORIGIN + transport.RELEASE_PATHS['jp']
        intl = transport.ORIGIN + transport.RELEASE_PATHS['intl']
        clock = SimpleNamespace(monotonic=Mock(return_value=1000))
        with patch.dict(transport._release_until), patch.object(transport, 'time', clock), \
                patch.object(transport, '_response', side_effect=[
                    (429, b'', {'retry-after': '120'}), (200, b'other', {}), (200, b'ok', {}),
                    (429, b'', {'retry-after': '60'})]) as fetch:
            with self.assertRaises(transport.TemporaryFetchError):
                transport.public_get(jp, 8192, 2)
            self.assertEqual(transport.public_get(intl, 8192, 2)[0], b'other')
            with self.assertRaises(PublicQueryError) as failure:
                PublicQueries().arena('jp')
            self.assertEqual(failure.exception.retry_after, 120)
            self.assertEqual(owner.refresh_catalog()['code'], 'rate_limited')
            self.assertEqual(fetch.call_count, 2)
            clock.monotonic.return_value += 120
            self.assertEqual(transport.public_get(jp, 8192, 2)[0], b'ok')
            with self.assertRaises(PublicQueryError):
                PublicQueries().catalog_releases()
            with self.assertRaises(transport.TemporaryFetchError):
                transport.public_get(jp, 8192, 2)
            self.assertEqual(fetch.call_count, 4)

    async def test_internal_rate_limit_defers_existing_and_cold_refresh(self):
        from ournotes_bot.sources.haneoka import transport
        from ournotes_bot.application.runtime_tasks import _CatalogWatch
        for cold in (False, True):
            owner, repo = self.release_fixture()
            def refresh(*, scheduled):
                if repo.refresh.call_count == 1:
                    try:
                        transport.public_get(transport.ORIGIN + transport.RELEASE_PATHS['jp'], 8192, 2)
                    except transport.TemporaryFetchError:
                        if cold:
                            raise DataError('no cached catalog')
                        repo.capture_catalog().cache_state = 'stale'
                else:
                    repo.capture_catalog().cache_state = 'fresh'
                    self.published.set()

            repo.refresh.side_effect = refresh
            with self.subTest(cold=cold), patch.dict(transport._release_until), \
                    patch.object(transport, '_response', return_value=(429, b'', {'retry-after': '1'})), \
                    patch.object(_CatalogWatch, 'retry_interval', 60):
                owner.tasks.append(asyncio.create_task(owner.loop(owner.refresh_catalog, 10**10, True, immediate=True)))
                self.assertTrue(await asyncio.to_thread(self.published.wait, 4))
                await owner.close()
                self.assertEqual(repo.refresh.call_count, 2)
                self.assertFalse(self.seen)

    async def test_unsaved_seen_before_network_failure_still_recovers(self):
        from ournotes_bot.application.runtime_tasks import _CatalogWatch
        owner, repo = self.release_fixture()
        snapshot = repo.capture_catalog()
        snapshot.cache_state = 'unsaved'

        def refresh(*, scheduled):
            if repo.refresh.call_count == 1:
                snapshot.cache_state = 'stale'
            else:
                snapshot.cache_state = 'fresh'
                self.published.set()

        repo.refresh.side_effect = refresh
        with patch.object(_CatalogWatch, 'interval', .05), patch.object(_CatalogWatch, 'retry_interval', .05):
            owner.tasks.append(asyncio.create_task(owner.loop(owner.refresh_catalog, 10**10, True)))
            self.assertTrue(await asyncio.to_thread(self.published.wait, 3))
            await owner.close()
        self.assertEqual(repo.refresh.call_count, 2)

    async def test_unchanged_publication_dampens_repeated_arena_hints(self):
        from ournotes_bot.application.runtime_tasks import _CatalogWatch
        import time
        owner, repo = self.release_fixture()
        self.remote['intl']['releaseId'] = 'r-' + 'b' * 20
        repo.refresh.side_effect = None
        watch = _CatalogWatch(repo)
        watch.hint(self.remote['intl'])
        await watch.wait(30, owner)
        watch.refreshed(owner.refresh_catalog())
        self.assertGreater(watch.retry_at, time.monotonic() + 5)
        self.assertFalse(watch.deferred)

    async def test_rate_refresh_requires_guest_publication_and_checks_for_replacement(self):
        publication = SimpleNamespace(snapshot=dict(
            identities={s: {'server': s} for s in ('jp', 'intl')},
            documents={s: {'songs': {}} for s in ('jp', 'intl')}))
        repo = SimpleNamespace(data_source='haneoka', refresh_song_traits=lambda: None,
                               practice_publication=Mock(return_value=None),
                               song_metrics=SimpleNamespace(warm_rates=Mock(return_value=True)))
        owner = RuntimeTasks(repo, SimpleNamespace(cutoff_sampling_enabled=False))
        try:
            self.assertIn('song_rates', owner.recover()['restored'])
            self.assertIn('song_rates', owner.recover()['unchanged'])
            self.assertEqual(owner.refresh_song_rates()['code'], 'empty')
            repo.song_metrics.warm_rates.assert_not_called()
            repo.practice_publication.side_effect = [publication, publication, None]
            self.assertEqual(owner.refresh_song_rates()['code'], 'snapshot_changed')
            repo.song_metrics.warm_rates.assert_called_once_with({'server': 'jp'}, {})
            repo.practice_publication.side_effect = None
            repo.practice_publication.return_value = publication
            repo.song_metrics.warm_rates.side_effect = [False, True]
            self.assertEqual(owner.refresh_song_rates()['code'], 'partial')
            self.assertEqual(repo.song_metrics.warm_rates.call_count, 3)
        finally:
            await owner.close()

    async def test_practice_refresh_is_single_optional_and_pauses_for_catalog(self):
        repo = SimpleNamespace(data_source='haneoka', refresh_song_traits=lambda: None,
                               practice_publication=lambda: None)
        settings = SimpleNamespace(cutoff_sampling_enabled=False, chart_source='haneoka')
        for flag in ('OURNOTES_PRACTICE_REFRESH', 'OURNOTES_SONG_PRACTICE', ''):
            env = {key: '0' if key == flag else '1'
                   for key in ('OURNOTES_PRACTICE_REFRESH', 'OURNOTES_SONG_PRACTICE')}
            with patch.dict(os.environ, env):
                owner = RuntimeTasks(repo, settings)
                try:
                    first = owner.recover()
                    if flag:
                        self.assertNotIn('song_practice', first['restored'])
                        continue
                    self.assertIn('song_practice', first['restored'])
                    self.assertIn('song_practice', owner.recover()['unchanged'])
                    lock = owner.resource_locks.setdefault('refresh_catalog', threading.Lock())
                    def advance(now, *, available):
                        return {'code': 'ready' if available() else 'empty'}
                    with patch.object(owner.practice, 'advance', side_effect=advance):
                        with lock:
                            self.assertEqual(owner.refresh_practice()['code'], 'empty')
                        self.assertEqual(owner.refresh_practice()['code'], 'ready')
                finally:
                    await owner.close()
                self.assertTrue(all(t.done() for t in owner.tasks))

    async def test_manual_and_recurring_refresh_share_one_worker_and_copy_context(self):
        marker = ContextVar('catalog_test')
        seen = []
        def record():
            seen.append((threading.current_thread(), marker.get()))
            marker.set('worker-local')
        repo = SimpleNamespace(data_source='haneoka', refresh_song_traits=lambda: None,
                               synchronize_catalog=lambda *args: record(),
                               capture_catalog=lambda: SimpleNamespace(cache_state='cached', songs=[],
                                                                       metadata={}, last_successful_sync_at=None))
        owner = RuntimeTasks(repo, SimpleNamespace(cutoff_sampling_enabled=False))
        loop = asyncio.get_running_loop()
        completed = asyncio.Event()
        def refresh(*, scheduled):
            self.assertTrue(scheduled)
            record()
            loop.call_soon_threadsafe(completed.set)
        repo.refresh = refresh
        try:
            marker.set('scheduled')
            task = asyncio.create_task(owner.loop(owner.refresh_catalog, 1800, True, immediate=True))
            owner.tasks.append(task)
            await asyncio.wait_for(completed.wait(), 3)
            marker.set('manual')
            await asyncio.to_thread(owner.synchronize_catalog, True, None)
            self.assertEqual(owner.observations['refresh_catalog']['consecutive_failures'], 0)
            self.assertIs(seen[0][0], seen[1][0])
            self.assertEqual([value for _, value in seen], ['scheduled', 'manual'])
            self.assertEqual(marker.get(), 'manual')
        finally:
            await owner.close()
        with self.assertRaises(RuntimeError):
            owner.synchronize_catalog(False, None)

    async def test_shutdown_waits_for_worker_and_signals_cancellation(self):
        started, release, done = threading.Event(), threading.Event(), threading.Event()
        signals = []
        def refresh(*, scheduled):
            signals.append(thread_cancel_event.get())
            started.set()
            release.wait(5)
            done.set()
        repo = SimpleNamespace(data_source='haneoka', refresh=refresh, refresh_song_traits=lambda: None,
                               capture_catalog=lambda: SimpleNamespace(cache_state='fresh', songs=[],
                                                                       metadata={}, last_successful_sync_at=None))
        owner = RuntimeTasks(repo, SimpleNamespace(cutoff_sampling_enabled=False), refresh_catalog_on_start=True)
        owner.start()
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 3))
            owner.request_stop()
            self.assertTrue(await asyncio.to_thread(signals[0].wait, 2))
            self.assertFalse(done.is_set())
            self.assertFalse(owner.named_tasks['catalog'].done())
        finally:
            release.set()
            await owner.close()
        self.assertTrue(done.is_set())


if __name__ == "__main__":
    unittest.main()
