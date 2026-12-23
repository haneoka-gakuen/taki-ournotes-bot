# L3: Fresh identity, bounded immutable-release resources, validated Meta records.
# Effects: Scoped public HTTP; same-release Catalog reuse, per-server cache, no stale fallback.
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Lock
from urllib.parse import urlencode

from ...domain.meta_query import ChartReference, MetaError, MetaSnapshot, MetaSong, MetaSource, DIFFICULTIES
from ...domain.query_cancellation import music_deadline, thread_cancel_event
from ..json_validation import decode_json
from ..errors import ChartDataError
from .identity import release_identity, check_headers
from .catalog import check_visible_index
from .transport import ORIGIN, public_get, public_http_scope
from .catalog_assets import asset_url
from .chart_rates import chart_counts, decode_rate_rows


logger = logging.getLogger(__name__)


def _public_music(url, limit, timeout):
    return public_get(url, limit, timeout, music=True)


def _band_partitions(rows, spec):
    """Only use a manifest-declared, exhaustive partition of public song records."""
    entities = spec.get('entities')
    relations = spec.get('relations')
    band = relations.get('band') if isinstance(relations, dict) else None
    if (spec.get('access') != 'api/v1/catalog/songs/access.json'
            or not isinstance(entities, dict) or entities.get('algorithm') != 'fnv1a32-mod-256'
            or entities.get('count') != spec['count'] or not isinstance(band, dict)
            or band.get('algorithm') != entities['algorithm'] or band.get('valueMode') != 'records'
            or band.get('prefix') != 'api/v1/catalog/songs/relations/band/'
            or band.get('entityCount') != spec['count'] or type(band.get('count')) is not int
            or not 1 <= band['count'] <= 12):
        return ()
    groups = set()
    for row in rows.values():
        key = row.get('bandId') if isinstance(row, dict) else None
        if type(key) is not int or not 0 <= key <= 999999:
            return ()
        groups.add(key)  # Includes band 0. Never guess a hidden group's ID.
    return sorted(groups) if len(groups) == band['count'] else ()


def number(value, *, integer=False, zero=False):
    return value if (type(value) in ((int,) if integer else (int, float))
                     and (value >= 0 if zero else value > 0) and value < 2**53) else None


def text_value(value):
    if not isinstance(value, list):
        return ''
    # Same Japanese-first fallback as the catalog's source display names.
    return next((v[:300] for v in value if isinstance(v, str) and v.strip()), '')


def _chart_reference(item, values, source_id):
    """Keep only published observations under known website reference settings."""
    if not isinstance(item, dict) or 'play_level' not in values:
        return ChartReference()
    chart = item.get('chart')
    if (not isinstance(chart, dict) or chart.get('metaStatus') != 'available'
            or not values.get('notes') or chart.get('n') != values['notes']):
        return ChartReference()
    score = efficiency = share = gek_score = gek_eff = just = fc = None
    normal = chart.get('reference')
    if (isinstance(normal, dict) and normal.get('downtimeSeconds') == 30
            and chart.get('referenceId') == 'legacy-normal-theory-relative-v1'
            and chart.get('scoreKind', 'chart-relative-factor') == 'chart-relative-factor'):
        score, efficiency = number(chart.get('score')), number(chart.get('eff'))
        share = number(chart.get('sr'), zero=True)
        if share is not None and share > 1:
            share = None
    gek = item.get('gekisou')
    if (isinstance(gek, dict) and gek.get('metaStatus') == 'available'
            and gek.get('referenceId') == 'legacy-gekisou-fixed-rank3-chronological-v2'
            and gek.get('scoreKind') == 'gekisou-relative'
            and isinstance(gek.get('reference'), dict) and gek['reference'].get('segmentRank') == 3
            and gek['reference'].get('downtimeSeconds') == 30):
        gek_score, gek_eff = number(gek.get('score')), number(gek.get('eff'))
        if gek.get('justableKind') == 'type-eligible-not-mission-achievable':
            just = number(gek.get('justableTotal'), integer=True, zero=True)
            if just is not None and just > values['notes']:
                just = None
    fc = _fc_estimate(chart.get('difficultyEstimate'), values['notes'], source_id)
    return ChartReference(score, efficiency, share, gek_score, gek_eff, just, fc)


def _fc_estimate(estimate, count, source_id):
    if (isinstance(estimate, dict) and estimate.get('target') == 'fc-operation-load'
            and source_id and estimate.get('sourceId') == source_id):
        quality = estimate.get('quality')
        constant = number(estimate.get('estimatedConstant'))
        if (constant and isinstance(quality, dict) and quality.get('status') in ('estimated', 'low-confidence')
                and quality.get('canonicalJudgedCount', count) == count):
            confidence = '低' if quality['status'] == 'low-confidence' else {
                'low': '低', 'medium': '中', 'high': '高'}.get(str(quality.get('confidence')), '未标注')
            return constant, confidence
    return None


def _index_fc(rows, source_id):
    """Require complete, independently count-bound estimates before omitting song-meta."""
    result = {}
    for key, row in rows.items():
        entries = row.get('difficulty') if isinstance(row, dict) else None
        if not isinstance(entries, list) or not entries or not text_value(row.get('musicTitle')):
            return None
        charts = {}
        for entry in entries:
            if not isinstance(entry, dict) or type(entry.get('difficulty')) is not int:
                return None
            count = number(entry.get('noteCount'), integer=True)
            estimate = entry.get('difficultyEstimate')
            fc = _fc_estimate(estimate, count, source_id)
            if (not count or not fc or type(estimate['quality'].get('canonicalJudgedCount')) is not int
                    or not number(entry.get('playLevel'), integer=True)):
                return None
            charts[entry['difficulty']] = count, fc
        result[key] = charts
    return result


def normalize_song(key, row, meta, bands, server, release, source_id='', *, indexed=None):
    if not isinstance(row, dict) or row.get('musicId') != int(key):
        raise MetaError('source_incomplete', '歌曲详情身份不一致。')
    title = text_value(row.get('musicTitle'))
    if not title:
        raise MetaError('source_incomplete', '歌曲标题缺失。')
    ids = row.get('bandIds')
    ids = tuple(ids) if (isinstance(ids, list) and ids and all(
        type(v) is int and str(v) in bands for v in ids)) else None
    band = ' / '.join(text_value(bands[str(v)].get('bandName')) for v in ids) if ids else '乐队未知'
    jacket = row.get('jacketThumbUrl') or row.get('jacketUrl') or ''
    prefix = f'/assets/{server}/'
    try:
        jacket = asset_url(jacket, release) if isinstance(jacket, str) and jacket.startswith(prefix) else ''
    except ValueError:
        jacket = ''
    expected = row.get('difficulty')
    if not isinstance(expected, list) or not expected or any(not isinstance(d, dict) for d in expected):
        raise MetaError('source_incomplete', '歌曲难度目录不完整。')
    difficulties = [d.get('difficulty') for d in expected]
    if any(type(d) is not int or d not in range(4) for d in difficulties) or len(set(difficulties)) != len(difficulties):
        raise MetaError('source_incomplete', '歌曲难度目录包含未核定或重复难度。')
    play_levels = {d['difficulty']: number(d.get('playLevel'), integer=True) for d in expected}
    meta = meta if isinstance(meta, dict) else {}
    charts, times, levels, warnings = [], [], [], set()
    for i, _ in enumerate(DIFFICULTIES):
        item = meta.get(str(i), {})
        ch = item.get('chart', {}) if isinstance(item, dict) else {}
        ch = ch if isinstance(ch, dict) else {}
        published_chart = i in difficulties
        available = published_chart and ch.get('metaStatus') == 'available'
        reference = ch.get('reference', {})
        reference = reference if isinstance(reference, dict) else {}
        duration = number(ch.get('time')) if (available and reference.get('durationBasis') ==
            'maximum-last-judged-note-time-across-song-difficulties') else None
        for warning in ch.get('metaWarnings', []) if isinstance(ch.get('metaWarnings'), list) else []:
            if isinstance(warning, str):
                warnings.add(warning[:200])
        quality = ch.get('metadataQuality')
        if isinstance(quality, str):
            warnings.add(quality[:200])
        level = play_levels.get(i)
        if 'playLevel' in ch and number(ch['playLevel'], integer=True) != level:
            level = None
        values = {'level': level, 'notes': number(ch.get('n'), integer=True) if available else None,
                  'nps': number(ch.get('nps'), zero=True) if available else None}
        if published_chart:
            if indexed is not None:
                values['notes'] = indexed[i][0]
            times.append(duration)
            levels.append(level)
            values['play_level'] = level
        for field, raw in (('bpm_first', 'firstBpm'), ('bpm_min', 'minBpm'), ('bpm_max', 'maxBpm')):
            values[field] = number(ch.get(raw)) if available else None
        if all(values[k] is not None for k in ('bpm_min', 'bpm_first', 'bpm_max')) and not (
                values['bpm_min'] <= values['bpm_first'] <= values['bpm_max']):
            raise MetaError('source_incomplete', 'BPM 范围不一致。')
        charts.append(tuple(values.items()))
    known = {t for t in times if t is not None}
    if len(known) > 1:
        raise MetaError('source_incomplete', '跨难度的歌曲时长不一致，暂不能排名。')
    duration = times[0] if times and all(t is not None for t in times) else None
    published = row.get('publishedAt', [])
    published = tuple(v if type(v) in (int, float) and math.isfinite(v) else None for v in published[:10]) if isinstance(published, list) else ()
    sound = row.get('musicSound')
    audio_duration = number(sound.get('durationMs')) if isinstance(sound, dict) else None
    max_level = max(levels) if all(level is not None for level in levels) else None
    references = tuple(ChartReference(fc=indexed[i][1]) if indexed and i in indexed else
                       _chart_reference(meta.get(str(i)), dict(chart), source_id)
                       for i, chart in enumerate(charts))
    titles = tuple(v[:300] for v in row['musicTitle'] if isinstance(v, str) and v.strip())
    return MetaSong(key, title, ids, band, jacket, duration, tuple(charts), published,
                    tuple(sorted(warnings))[:30], audio_duration, max_level=max_level,
                    titles=titles, references=references)


class SongMetricsRepository:
    def __init__(self, *, fetch=_public_music, clock=time.time, monotonic=time.monotonic, documents=None):
        self.fetch, self.clock, self.monotonic = fetch, clock, monotonic
        self.documents = documents
        self._locks = {s: Lock() for s in ('jp', 'intl')}
        self._cache = {}
        self._listing_keys = {}
        self._progress = {}
        self._verified_groups = {}
        self._rates = {}
        self._analysis_locks = {s: Lock() for s in self._locks}
        self._rate_locks = {s: Lock() for s in self._locks}
        self._observations = {}

    def status(self):
        """Published observations only; opening Console never retrieves Meta."""
        return {'origin':ORIGIN,'servers':{server:dict(self._observations.get(server,
            {'code':'not_observed','release_id':None,'observed_at':None})) for server in ('jp','intl')}}

    @public_http_scope()
    def current_fc(self, server):
        """Share one request-scoped connection across identity and optional enrichment."""
        snapshot = self.current(server, fc_only=True)
        enriched, rows = self.analysis(snapshot, references=True, rates=True)
        if enriched.source != snapshot.source:
            raise MetaError('source_incomplete', '歌曲目录和谱面指标版本不一致，暂时无法合并比较。')
        return enriched, rows

    @public_http_scope()
    def current(self, server, *, fc_only=False):
        if server not in self._locks:
            raise MetaError('invalid_argument', '歌曲指标区服只支持 jp / intl。')
        now = self.monotonic()
        end = music_deadline.get()
        deadline = min(now + 18, end if end is not None else math.inf)
        if deadline <= now or not self._locks[server].acquire(timeout=deadline - now):
            raise MetaError('source_unavailable', '歌曲指标查询繁忙，请稍后重试。')
        try:
            snapshot=self._collect(server, deadline, fc_only=fc_only)
            coverage = {
                'duration_seconds': sum(s.duration_seconds is not None for s in snapshot.songs),
                'max_level': sum(s.max_level is not None for s in snapshot.songs),
            }
            for field in ('level','notes','nps','bpm_first','bpm_min','bpm_max'):
                coverage[field]=sum(dict(chart).get(field) is not None for song in snapshot.songs for chart in song.charts)
            self._observations[server]={'code':'ready','release_id':snapshot.source.release_id,
                'source_id':snapshot.source.source_id,'observed_at':snapshot.source.checked_at,
                'songs':len(snapshot.songs),'charts':4*len(snapshot.songs),'field_coverage':coverage}
            return snapshot
        except MetaError as exc:
            self._observations[server]={**self._observations.get(server,{}),'code':exc.status,'failed_at':self.clock()}
            raise
        finally:
            self._locks[server].release()

    def _collect(self, server, deadline, *, fc_only=False):
        total = 0
        size_lock = Lock()
        documents = {}
        stop = thread_cancel_event.get()
        def account(raw, limit):
            nonlocal total
            with size_lock:
                total += len(raw)
                if len(raw) > limit or total > 32_000_000:
                    raise MetaError('source_incomplete', '歌曲指标响应超出读取预算。')

        def get(resource, identity=None, ids=(), *, page=()):
            remaining = deadline - self.monotonic()
            if remaining <= 0 or stop and stop.is_set():
                raise MetaError('source_unavailable', '歌曲指标来源读取超时。')
            query = [('release', identity['releaseId'])] if identity else [('projection', 'identity')]
            query += [('id', key) for key in ids]
            query.extend(page)
            limit = 512_000 if identity is None else 8_000_000
            reused = identity is not None and resource in documents and not page
            try:
                if reused:
                    value = documents[resource]
                    if resource == 'songs':
                        if ids:
                            value = {'items': {k: value[k] for k in ids if k in value},
                                     'missing': [k for k in ids if k not in value]}
                        else:
                            value = {k: {'musicId': row['musicId']} for k, row in value.items()}
                    # Retain decoded size/aggregate budgets and isolate the consumer
                    # from the published Catalog objects. No fabricated HTTP headers.
                    raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
                    headers = None
                else:
                    raw, headers = self.fetch(f'{ORIGIN}/api/v1/servers/{server}/{resource}?{urlencode(query)}', limit, remaining)
            except (OSError, TimeoutError, ChartDataError) as exc:
                raise MetaError('source_unavailable', '歌曲指标来源暂不可用，请稍后重试。') from exc
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                raise MetaError('source_incomplete', '复用的歌曲资料结构不完整。') from exc
            account(raw, limit)
            try:
                value = decode_json(raw)
                if not isinstance(value, dict):
                    raise ValueError('object required')
                if not reused:
                    check_headers(headers, identity or release_identity(value, server))
            except (ValueError, TypeError, KeyError, ChartDataError) as exc:
                raise MetaError('source_incomplete', '歌曲指标来源版本或响应结构不一致。') from exc
            return value

        # Every new query checks identity; cached content alone cannot establish currentness.
        identity = release_identity(get('release'), server)
        source = MetaSource(server, identity['releaseId'], identity['sourceId'], self.clock())
        cached = self._cache.get(server)
        if self.documents is not None:
            documents = self.documents(server, identity) or {}
        if documents:
            self._progress.pop(server, None)
            self._verified_groups.pop(server, None)
        # Visibility may change within a single release. A current guest publication
        # can confirm the same ID set, otherwise verify the public index again.
        same_release = cached and (cached.source.release_id, cached.source.source_id) == (source.release_id, source.source_id)
        if same_release and cached.fc_only and (documents or not fc_only):
            same_release = False
        if same_release and isinstance(documents.get('songs'), dict) and (
                documents['songs'].keys() == {song.song_id for song in cached.songs}):
            return replace(cached, source=source)
        parallel = not documents and self.fetch is _public_music
        listing = None
        if parallel:
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix='taki-music') as pool:
                manifest = pool.submit(get, 'catalog', identity)
                listing = get('songs', identity)
                catalog = manifest.result()
        else:
            catalog = get('catalog', identity)
        if catalog.get('server') != server or catalog.get('sourceId') != source.source_id:
            raise MetaError('source_incomplete', '目录来源版本不一致。')
        resources = catalog.get('resources')
        if not isinstance(resources, dict):
            raise MetaError('source_incomplete', '来源目录缺失。')
        page_songs = {}
        spec = resources.get('songs')
        listing_key = None
        if parallel:
            listing_key = hashlib.sha256(json.dumps([identity, spec, listing], sort_keys=True).encode()).digest()
            if listing_key != self._listing_keys.get(server):
                same_release = False
        if (parallel and isinstance(spec, dict) and type(spec.get('count')) is int
                and 0 < len(listing) < spec['count'] <= 5000):
            # Only the independently verified public collection gets a
            # reserve. Never reset the clock per page or extend a chat turn.
            end = music_deadline.get()
            deadline = min(deadline + 12, end if end is not None else math.inf)
        elif parallel:
            self._progress.pop(server, None)

        def collection(name, pool=None):
            info = resources.get(name, {})
            count = info.get('count') if isinstance(info, dict) else None
            if type(count) is not int or not 1 <= count <= 5000:
                raise MetaError('source_incomplete', '来源目录数量无效。')
            rows = listing if name == 'songs' and listing is not None else get(name, identity)
            if any(not re.fullmatch(r'[1-9][0-9]{0,15}', k) for k in rows):
                raise MetaError('source_incomplete', '来源目录数量或 ID 不完整。')
            if name == 'songs' and len(rows) < count and name not in documents:
                groups = _band_partitions(rows, info) if pool else ()
                if groups:
                    self._progress.pop(server, None)
                    self._verify_bands(pool, get, identity, rows, listing_key, groups)
                    page_songs.update(rows)
                    return rows
                try:
                    page_songs.update(self._visible_songs(identity, rows, info,
                                      lambda page: get(name, identity, page=page), account))
                except MetaError:
                    raise
                except (ValueError, TypeError, KeyError) as exc:
                    raise MetaError('source_incomplete', '公开歌曲目录和分页结果不一致。') from exc
            elif len(rows) != count:
                raise MetaError('source_incomplete', '来源目录数量或 ID 不完整。')
            return rows
        indexed = _index_fc(listing, source.source_id) if parallel and fc_only else None
        meta = bands = None
        if parallel:
            # Independent public band groups share the original time/byte
            # budgets. Older manifests still require the full cursor chain.
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix='taki-music') as pool:
                if not same_release:
                    if indexed is None:
                        meta_job = pool.submit(collection, 'song-meta')
                    band_job = pool.submit(collection, 'bands')
                songs = collection('songs', pool)
                if not same_release:
                    bands = band_job.result()
                    if indexed is None:
                        meta = meta_job.result()
        else:
            songs = collection('songs')
        if any(not isinstance(v, dict) or v.get('musicId') != int(k) for k, v in songs.items()):
            raise MetaError('source_incomplete', '歌曲索引身份不一致。')
        if self.monotonic() > deadline or stop and stop.is_set():
            raise MetaError('source_unavailable', '歌曲指标来源读取超时。')
        if same_release and songs.keys() == {song.song_id for song in cached.songs}:
            return replace(cached, source=source)
        if indexed is not None:
            if bands is None:
                bands = collection('bands')
            page_songs = songs
            meta = dict.fromkeys(songs)
        elif meta is None:
            meta, bands = collection('song-meta'), collection('bands')
        # Storage metadata can include invisible entries only up to the verified
        # manifest gap. Never fetch, cache or expose their song details.
        if (not songs.keys() <= meta.keys() or len(meta) > resources['songs']['count']
                or any(not isinstance(v, dict) or v.get('bandId') != int(k) for k, v in bands.items())):
            raise MetaError('source_incomplete', '歌曲指标或乐队目录不完整。')
        meta = {k: meta[k] for k in songs}
        records = []
        keys = sorted(songs, key=int)
        for start in range(0, len(keys), 100):
            requested = keys[start:start + 100]
            if all('difficulty' in page_songs.get(k, {}) and 'musicTitle' in page_songs[k] for k in requested):
                records.extend(normalize_song(k, page_songs[k], meta[k], bands, server,
                                              source.release_id, source.source_id,
                                              indexed=indexed[k] if indexed is not None else None) for k in requested)
                continue
            batch = get('songs', identity, requested)
            items = batch.get('items')
            if batch.get('missing') != [] or not isinstance(items, dict) or set(items) != set(requested):
                raise MetaError('source_incomplete', '歌曲详情批次不完整。')
            records.extend(normalize_song(k, items[k], meta[k], bands, server, source.release_id, source.source_id)
                           for k in requested)
        # The cache can hold a reduced song-meta projection after a size-limited save.
        compact = 'song-meta' in documents and not any(
            'gekisou' in row for row in meta.values() if isinstance(row, dict))
        snapshot = MetaSnapshot(source, tuple(records), compact, fc_only=indexed is not None)
        if self.monotonic() > deadline or stop and stop.is_set():
            raise MetaError('source_unavailable', '歌曲指标来源读取超时。')
        self._cache[server] = snapshot
        self._listing_keys[server] = listing_key
        return snapshot

    def _verify_bands(self, pool, get, identity, rows, key, groups):
        # A proof is reusable only after a NEW anonymous listing, manifest and
        # identity match. Keep no relation records or IDs of hidden songs.
        server = identity['server']
        now = self.monotonic()
        saved = self._verified_groups.pop(server, None)
        started, verified = (saved[1:] if saved and saved[0] == key and now - saved[1] < 120 else (now, set()))
        pending = [group for group in groups if group not in verified]
        expected = {group: {} for group in pending}
        for song, row in rows.items():
            if row['bandId'] in expected:
                expected[row['bandId']][song] = row

        @public_http_scope()
        def check(batch):
            done = []
            for group in batch:
                try:
                    found = get(f'songs/relations/band/{group}', identity)
                except MetaError as exc:
                    return done, exc
                if found != expected[group]:
                    return done, MetaError('source_incomplete', '公开歌曲分组和目录不一致。')
                done.append(group)
            return done, None

        # Reuse the listing connection and two scoped worker connections.
        jobs = [pool.submit(check, pending[i::3]) for i in (1, 2) if i < len(pending)]
        failure = None
        for done, error in [check(pending[::3]), *(job.result() for job in jobs)]:
            verified.update(done)
            if error:
                if error.status != 'source_unavailable':
                    raise error
                failure = error
        if verified:
            self._verified_groups[server] = key, started, verified
        if failure:
            raise failure

    def _visible_songs(self, identity, rows, info, fetch, account):
        # Keep only a bounded, in-memory prefix on transient failure. Recheck
        # identity, manifest, full guest listing AND the cursor chain on retry.
        server = identity['server']
        key = hashlib.sha256(json.dumps([identity, info, rows], sort_keys=True).encode()).digest()
        now = self.monotonic()
        saved = self._progress.pop(server, None)
        started, prefix = (saved[1:] if saved and saved[0] == key and now - saved[1] < 120 else (now, {}))
        pages = {}
        def page(query):
            cursor = tuple(query)
            if cursor in prefix:
                value = prefix[cursor]
                account(json.dumps(value).encode(), 8_000_000)
            else:
                value = fetch(query)
            pages[cursor] = value
            return value
        try:
            return check_visible_index('songs', rows, info['count'], identity, info, page, collect=True)
        except MetaError as exc:
            # The validator only asks for another page after accepting its predecessor.
            if (exc.status == 'source_unavailable' and pages and
                    len(json.dumps(list(pages.values())).encode()) <= 8_000_000):
                self._progress[server] = key, started, pages
            raise

    def warm_rates(self, identity, songs):
        """Only stage validated guest charts. This does not publish a metrics snapshot."""
        server = identity['server']
        key = identity['releaseId'], identity['sourceId']
        counts = {}
        for song_id, song in songs.items():
            for entry in song.get('difficulty', ()):
                i, count = entry.get('difficulty'), entry.get('noteCount')
                if type(i) is not int or i not in range(4) or not number(count, integer=True):
                    return False
                counts[f'{song_id}:{i}'] = count
        if not counts or not self._rate_locks[server].acquire(blocking=False):
            return False
        try:
            # Independent background budget. No current() lock, identity
            # request or full catalog download on behalf of an optional file.
            rows = self._rate_rows(server, key, counts, self.monotonic() + 18)
            return rows.keys() == counts.keys() and all(r.peak for r in rows.values())
        finally:
            self._rate_locks[server].release()

    def _rate_rows(self, server, key, counts, deadline):
        cached = self._rates.get(server)
        rows = {}
        if cached and cached[0] == key:
            rows = {k: row for k, row in cached[1].items() if counts.get(k) == row.notes}
            self._rates[server] = key, rows
            if rows.keys() == counts.keys():
                return rows
        remaining = deadline - self.monotonic()
        stop = thread_cancel_event.get()
        if remaining <= 0 or stop and stop.is_set():
            return rows
        try:
            raw, _ = self.fetch(f'{ORIGIN}/data/chart-rates/{server}.json', 4_000_000, remaining)
            missing = {k: count for k, count in counts.items() if k not in rows}
            decoded = decode_rate_rows(raw, *key, missing)
        except (OSError, ValueError, ChartDataError) as exc:
            logger.warning('Haneoka %s 同版打分表不可用 (%s)', server, type(exc).__name__)
            return rows
        # A partial/empty table must not suppress retries. Keep good rows
        # when a new chart appears within the same publication.
        decoded.update(rows)
        if decoded and decoded.keys() == counts.keys() and all(row.peak for row in decoded.values()):
            self._rates[server] = key, decoded
        else:
            logger.warning('Haneoka %s 同版打分表判定时间不完整', server)
        return decoded

    @public_http_scope()
    def analysis(self, snapshot, *, references=False, rates=True):
        """Optional enrichment never substitutes data for a different release or blocks basic metrics."""
        source = snapshot.source
        server = source.server
        now = self.monotonic()
        end = music_deadline.get()
        deadline = min(now + 6, end if end is not None else math.inf)
        if deadline <= now or not self._analysis_locks[server].acquire(timeout=deadline - now):
            return snapshot, {}
        try:
            current = self._cache.get(server)
            if current is None or (current.source.release_id, current.source.source_id) != (
                    source.release_id, source.source_id) or (
                    current.songs is not snapshot.songs and
                    tuple(s.song_id for s in current.songs) != tuple(s.song_id for s in snapshot.songs)):
                return snapshot, {}
            if references and current.compact:
                try:
                    url = f'{ORIGIN}/api/v1/servers/{server}/song-meta?' + urlencode({'release': source.release_id})
                    raw, headers = self.fetch(url, 8_000_000, max(.01, deadline - self.monotonic()))
                    check_headers(headers, {'releaseId': source.release_id, 'sourceId': source.source_id})
                    meta = decode_json(raw)
                    if not isinstance(meta, dict) or not all(song.song_id in meta for song in current.songs):
                        raise ValueError('missing public chart profiles')
                    def restore(song):
                        row = meta[song.song_id]
                        if not isinstance(row, dict):
                            raise ValueError('invalid chart profiles')
                        return replace(song, references=tuple(
                            _chart_reference(row.get(str(i)), dict(chart), source.source_id)
                            for i, chart in enumerate(song.charts)))
                    enriched = replace(current, songs=tuple(map(restore, current.songs)), compact=False)
                    if self._cache.get(server) is current:
                        self._cache[server] = enriched
                    current = enriched
                except (OSError, ValueError, ChartDataError) as exc:
                    logger.warning('Haneoka %s 完整乐曲参考暂缺，保留已核实的精简字段 (%s)', server, type(exc).__name__)
            snapshot = replace(current, source=source)
        finally:
            self._analysis_locks[server].release()
        # A slow background download must not block independent reference-only reads.
        if not rates or not self._rate_locks[server].acquire(timeout=max(0, deadline - self.monotonic())):
            return snapshot, {}
        try:
            key = (source.release_id, source.source_id)
            return snapshot, self._rate_rows(server, key, chart_counts(snapshot), deadline)
        finally:
            self._rate_locks[server].release()
