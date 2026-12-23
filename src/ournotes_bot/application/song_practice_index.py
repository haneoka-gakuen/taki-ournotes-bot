"""Offline, single-worker practice index builder. Never called by chat."""
import argparse
import hashlib
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from ..domain.practice_runs import tap_runs
from ..domain.regions import REGIONS
from ..query.song_practice import MAX_BYTES, encode, index_path, read_index
from ..rendering.song_detail_layout import judged_times
from ..sources.chart_data import ChartDataError, load_chart_data
from ..sources.haneoka.catalog import CatalogRepository
from ..sources.haneoka.chart_data import DIFFICULTIES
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
def build(identity, songs, difficulty, low, high, limit, *, after=0):
    server = identity["server"]
    release, source = identity["releaseId"], identity["sourceId"]
    path = index_path(server, release, source, difficulty)
    rows = read_index(path)
    attempts = total = ready = 0
    missing = []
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
                fields = dict(score=entry["scoreId"], level=chart.level, notes=chart.notes)
                if entry.get("noteCount") != chart.notes or entry["playLevel"] != chart.level:
                    raise ValueError("catalog mismatch")
                if not all(rows.get(key, {}).get(k) == v for k, v in fields.items()):
                    if attempts >= limit or song.id <= after:
                        continue
                    attempts += 1
                    data = load_chart_data(song, chart, path.parent, source="haneoka")
                    if (data.cache_state not in ("fresh", "cached") or not data.raw_sha256
                            or (data.source, data.server, data.release_id, data.source_id)
                            != ("haneoka", server, release, source)):
                        raise ValueError("source mismatch")
                    runs = extract(data.score, chart.notes)
                    rows[key] = dict(**fields, sha256=data.raw_sha256, runs=runs)
                ready += 1
            except (ChartDataError, ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, OSError):
                missing.append(key)
    if attempts and ready:
        publish(path, rows)
    return dict(total=total, ready=ready, attempts=attempts, missing=missing)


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
