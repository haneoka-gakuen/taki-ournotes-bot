"""Record one live round of anonymous PT forecasts for a pinned event."""
from argparse import ArgumentParser
from contextlib import closing
from http.client import HTTPException, HTTPSConnection
import json
from pathlib import Path
import re
import sqlite3
import time

from ournotes_bot.domain.point_forecasting import MODELS, VERSION, forecasts
from ournotes_bot.query.ranking_positions import PT_POSITIONS

ARCHIVE_VERSION = VERSION + '-hourly'
SERVERS = ('jp', 'tw', 'kr', 'en')
MAX_AGE = 900_000


def now_ms():
    return time.time_ns() // 1_000_000


def bind(db, event_id, start, end):
    key = (1, event_id, start, end, ARCHIVE_VERSION)
    with db:
        db.execute('''CREATE TABLE IF NOT EXISTS event (
            id INTEGER PRIMARY KEY CHECK(id=1), event_id TEXT, start_ms INTEGER,
            end_ms INTEGER, version TEXT)''')
        db.execute('INSERT OR IGNORE INTO event VALUES (?,?,?,?,?)', key)
        if db.execute('SELECT * FROM event').fetchone() != key:
            raise ValueError('Different event, schedule or algorithm in forecast ledger')
        db.execute('''CREATE TABLE IF NOT EXISTS trials (
            server TEXT, position INTEGER, observed INTEGER, score TEXT,
            issued INTEGER, predictions TEXT, selected TEXT,
            PRIMARY KEY(server,position,observed))''')


class StopRound(Exception):
    pass


def fetch(path, end):
    if now_ms() >= end:
        raise StopRound('ended')
    with closing(HTTPSConnection('haneoka.org', timeout=6)) as conn:
        conn.request('GET', '/api/' + path, headers={'User-Agent': 'Taki-PT/1'})
        response = conn.getresponse()
        if response.status == 429:
            raise StopRound('rate_limited')
        if response.status != 200:
            raise ValueError('HTTP status')
        body = response.read(1_048_577)
        if len(body) > 1_048_576:
            raise ValueError('Oversized response')
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError('Invalid response')
        return data


def active(server, event_id, start, end):
    data = fetch(f'v1/game/records/{server}/events/current', end)
    event = data.get('event')
    stamp = data.get('serverTimeMs')
    # A delayed header can identify a pinned event, never certify the age of its PT.
    return (data.get('region') == server and data.get('provider') == 'official'
            and type(data.get('stale')) is bool and isinstance(event, dict)
            and type(stamp) is int and start <= stamp < end and abs(now_ms()-stamp) <= MAX_AGE
            and event.get('id') == event_id and event.get('startAtMs') == start
            and event.get('endAtMs') == end and event.get('status') == 'nowOn'
            and event.get('pointRankingEnabled') is True and event.get('pointRankingStatus') == 'collecting')


def timeline(server, event_id, position, start, end):
    path = f'v2/game/records/{server}/events/{event_id}/points/timeline?rank={position}'
    pairs = []
    before = None
    for _ in range(4):
        data = fetch(path + (f'&before={before}' if before else ''), end)
        rows = data['samples']
        if (data.get('stale', False) is not False or data.get('region', server) != server or data.get('eventId', event_id) != event_id
                or data.get('provider', 'official') != 'official' or 'challengeId' in data
                or type(data.get('rank', position)) is not int or data.get('rank', position) != position
                or not isinstance(rows, list) or len(rows) > 256):
            raise ValueError('Wrong timeline')
        through = now_ms()
        previous = before
        for row in rows:
            at, score = row['atMs'], row['score']
            if type(at) is not int or at <= 0 or at >= end or at > through or (previous and at >= previous):
                raise ValueError('Invalid observation time')
            previous = at
            if at < start:
                continue
            if isinstance(score, str) and re.fullmatch(r'0|[1-9][0-9]{0,18}', score):
                score = int(score)
            if score is not None and (type(score) is not int or not 0 <= score < 10**19):
                raise ValueError('Invalid PT')
            pairs.append((at, score))
        before = data['nextBefore']
        if before is None or (previous and previous <= start):
            return pairs[::-1]
        if type(before) is not int or not rows or before != previous:
            raise ValueError('Invalid cursor')
    raise ValueError('Incomplete timeline')


def record(db, server, position, pairs, start, end):
    if not pairs or pairs[-1][1] is None:
        return 0
    observed, score = pairs[-1]
    if not observed <= now_ms() <= observed + MAX_AGE:
        return 0
    frame = next((f for f in forecasts(pairs, start, end, hourly_archive=True) if f.at == observed), None)
    if frame is None or set(frame.values) != set(MODELS):
        return 0
    with db:
        db.execute('BEGIN IMMEDIATE')
        last, = db.execute('SELECT max(observed) FROM trials WHERE server=? AND position=?',
                           (server, position)).fetchone()
        issued = now_ms()
        if (last is not None and observed <= last) or not observed <= issued <= observed + MAX_AGE or issued >= end:
            return 0
        db.execute('INSERT INTO trials VALUES (?,?,?,?,?,?,?)',
                   (server, position, observed, str(score), issued, json.dumps(frame.values), frame.selected))
    return 1


def collect(db, event_id, start, end):
    for server in SERVERS:
        position = None
        written = 0
        try:
            if not active(server, event_id, start, end):
                print(server, 'inactive_or_stale')
                continue
            for position in PT_POSITIONS:
                try:
                    pairs = timeline(server, event_id, position, start, end)
                    written += record(db, server, position, pairs, start, end)
                except (HTTPException, OSError, KeyError, TypeError, ValueError) as exc:
                    print(server, position, type(exc).__name__)
            print(server, 'written', written)
        except StopRound as exc:
            print(server, position, str(exc))
            return
        except (HTTPException, OSError, KeyError, TypeError, ValueError) as exc:
            print(server, type(exc).__name__)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('event_id')
    parser.add_argument('start_ms', type=int)
    parser.add_argument('end_ms', type=int)
    args = parser.parse_args()
    if not re.fullmatch('[1-9][0-9]{0,18}', args.event_id) or not 0 < args.start_ms < args.end_ms:
        parser.error('Invalid event or schedule')
    if args.start_ms <= now_ms() < args.end_ms:
        args.output.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(args.output / 'pt-forecasts.sqlite3')) as store:
            bind(store, args.event_id, args.start_ms, args.end_ms)
            collect(store, args.event_id, args.start_ms, args.end_ms)
