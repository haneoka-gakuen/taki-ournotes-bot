"""Single-worker practice index builder. Never called by chat."""
import argparse
import hashlib
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from ..domain.practice_runs import tap_runs
from ..domain.query_cancellation import thread_cancel_event
from ..domain.regions import REGIONS
from ..query.song_practice import MAX_BYTES, encode, index_path, read_index
from ..rendering.song_detail_layout import judged_times
from ..sources.errors import ChartDataError
from ..sources.haneoka.catalog import CatalogRepository
from ..sources.haneoka.chart_data import DIFFICULTIES, load_chart
from ..sources.haneoka.transport import public_http_scope


def extract(score, expected):
    # Validate before invoking the source clock (which can expand long notes).
    bpms = score['events']['bpm']
    if not bpms or bpms[0]['t'] != 0 or any(not 1 <= b['bpm'] <= 2000 for b in bpms):
        raise ValueError("unsupported tempo")
    work = 0
    for note in score['notes']:
        kind = note.get('type', 'tap')
        nodes = note.get('node', [note])
        if kind in ('long', 'guide'):
            if len(nodes) < 2:
                raise ValueError("incomplete chain")
            work += (nodes[-1]['t'] - nodes[0]['t']) // 240
        elif kind not in ('tap', 'trace', 'flick') or 'node' in note:
            raise ValueError("unsupported operation")
        work += len(nodes)
        if work > 100_000:
            raise ValueError("score expansion limit")
        previous = -1
        for node in nodes:
            if type(node['t']) is not int or not previous <= node['t'] <= 2_000_000 or node['t'] < 0:
                raise ValueError("unsupported tick")
            previous = node['t']
    events = []
    times = judged_times(score, observe=lambda *event: events.append(event))
    if not times or len(times) != expected:
        raise ValueError("judgment count mismatch")
    best = {}
    for run in tap_runs(events):
        if run.kind not in best or run.rank < best[run.kind].rank:
            best[run.kind] = run
    return [asdict(run) for run in best.values()]


def publish(path, rows):
    raw = encode(dict(rows=rows, sha256=hashlib.sha256(path.stem.encode() + encode(rows)).hexdigest()))
    if len(raw) > MAX_BYTES:
        raise ValueError("index too large")
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@public_http_scope()
def build(identity, songs, difficulty, low, high, limit, *, after=0, current=lambda: True,
          full_catalog=False, deferred=()):
    server = identity["server"]
    release, source = identity["releaseId"], identity["sourceId"]
    path = index_path(server, release, source, difficulty)
    rows = read_index(path)
    # This detached cache is never queried by chat. Across releases, the old
    # result is eligible for reuse only after verification of the new bytes.
    reuse_path = index_path(server, 'previous', 'verified', difficulty)
    previous = read_index(reuse_path)
    attempts = total = ready = reused = 0
    missing = []
    pending = []
    visible = set()
    stop = thread_cancel_event.get()
    def active():
        return (not stop or not stop.is_set()) and current()

    for song in songs:
        for chart in song.charts:
            if chart.difficulty != difficulty or not low <= chart.level <= high:
                continue
            total += 1
            key = str(song.id)
            captured = song.catalog.get("chart_source", {})
            if (captured.get("identity") != identity or captured.get("memory_only")
                    or not chart.notes or not chart.chart_file):
                missing.append(key)
                continue
            try:
                entry, = (d for d in captured["song"]["difficulty"] if d["difficultyName"] == difficulty.lower())
                fields = dict(score=entry["scoreId"], level=chart.level, notes=chart.notes, file=entry["file"])
                if (entry.get("noteCount") != chart.notes or entry["playLevel"] != chart.level
                        or not fields['file'] or captured["song"]["musicId"] != song.id):
                    raise ValueError("catalog mismatch")
                if all(rows.get(key, {}).get(k) == v for k, v in fields.items()):
                    visible.add(key)
                    ready += 1
                elif song.id > after:
                    unchanged = all(previous.get(key, {}).get(k) == v for k, v in fields.items())
                    pending.append((unchanged, song, chart, fields))
            except (ChartDataError, ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, OSError):
                missing.append(key)
    if full_catalog:
        removed = rows.keys() - visible
        for key in removed:
            del rows[key]
        eligible = visible | {str(song.id) for _, song, _, _ in pending}
        previous = {k: v for k, v in previous.items() if k in eligible}
    else:
        removed = set()
    # New/changed entries first. The background owner rotates failures to
    # the end, so an inaccessible song never blocks the rest of the catalog.
    if full_catalog:
        pending.sort(key=lambda p: (str(p[1].id) in deferred, p[0]))
    for _, song, chart, fields in pending[:limit]:
        if not active():
            break
        attempts += 1
        key = str(song.id)
        try:
            data = load_chart(song, chart, path.parent, revalidate=True)
            if (data.cache_state not in ("fresh", "cached") or not data.raw_sha256
                    or (data.source, data.server, data.release_id, data.source_id)
                    != ("haneoka", server, release, source)):
                raise ValueError("source mismatch")
            old = previous.get(key)
            if (old and old["sha256"] == data.raw_sha256 and old["notes"] == chart.notes
                    and old["score"] == fields["score"]):
                runs = old["runs"]
                reused += 1
            else:
                runs = extract(data.score, chart.notes)
            rows[key] = dict(**fields, sha256=data.raw_sha256, runs=runs)
            ready += 1
        except (ChartDataError, ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, OSError):
            missing.append(key)
    if not active():
        return dict(code='superseded', total=total, ready=0, attempts=attempts, missing=[], reused=0)
    if (attempts and ready) or removed:
        publish(path, rows)
        publish(reuse_path, {**previous, **rows})
    return dict(total=total, ready=ready, attempts=attempts, missing=missing, reused=reused)


class PracticeRefresh:
    """One bounded batch at a time, alternating servers and difficulties."""
    def __init__(self, repository, *, batch=8):
        self.repository = repository
        self.batch = batch
        self.revision = None
        self.scopes = []
        self.coverage = {}
        self.deferred = {}
        self.retry = {}
        self.recheck = 0

    def advance(self, now, *, available=lambda: True):
        publication = self.repository.practice_publication()
        if publication is None or not available():
            return {'code': 'empty'}
        if publication.delivery_revision is not self.revision or not self.scopes and now >= self.recheck:
            self.revision = publication.delivery_revision
            self.recheck = now + 300
            self.scopes = [(server, diff) for diff in reversed(DIFFICULTIES) for server in ('jp', 'intl')]
            self.coverage.clear()
            self.deferred.clear()
            self.retry.clear()

        def current():
            return available() and self.repository.practice_publication() is publication

        for _ in range(len(self.scopes)):
            scope = self.scopes.pop(0)
            self.scopes.append(scope)
            if self.retry.get(scope, 0) > now:
                continue
            server, diff = scope
            region = REGIONS['jp' if server == 'jp' else 'tw']
            songs = self.repository.practice_songs(publication, region)
            if not current():
                return {'code': 'superseded'}
            ident = publication.snapshot['identities'][server]
            result = build(ident, songs, diff, 1, 99, self.batch, current=current, full_catalog=True,
                           deferred=self.deferred.get(scope, ()))
            if not current() or result.get('code') == 'superseded':
                return {'code': 'superseded'}
            ready, total = result['ready'], result['total']
            self.coverage[scope] = (ready, total)
            failed = self.deferred.setdefault(scope, set())
            failed.update(result['missing'])
            if ready == total:
                self.scopes.remove(scope)
                if not self.scopes:
                    self.recheck = now + 300
            elif not result['attempts'] or total - ready <= len(failed):
                self.retry[scope] = now + 300
                failed.clear()
            return dict(code='ready' if ready == total else 'partial', server=server,
                        difficulty=diff, ready=ready, total=total, attempts=result['attempts'],
                        reused=result['reused'], missing=len(result['missing']))
        return {'code': 'cached'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, required=True)
    parser.add_argument('--server', choices=('jp', 'intl'), default='jp')
    parser.add_argument('--difficulty', choices=DIFFICULTIES, default='EXPERT')
    parser.add_argument('--low', type=int, default=24)
    parser.add_argument('--high', type=int, default=29)
    parser.add_argument('--limit', type=int, default=8)
    parser.add_argument('--after', type=int, default=0)
    args = parser.parse_args()
    if not 1 <= args.low <= args.high <= 99 or not 1 <= args.limit <= 100:
        parser.error('invalid level range or batch size')
    if hasattr(os, 'nice'):
        os.nice(10)
    region = REGIONS['jp' if args.server == 'jp' else 'tw']
    catalog = CatalogRepository(args.catalog)
    identity, songs = catalog.public_chart_songs(region)
    if catalog.probe_identities()[args.server] != identity:
        parser.error('refresh the anonymous catalog first')
    print(identity['releaseId'], build(identity, songs, args.difficulty, args.low, args.high, args.limit, after=args.after))


if __name__ == '__main__':
    main()
