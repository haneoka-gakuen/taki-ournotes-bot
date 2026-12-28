"""Append-only log of forecasts actually issued for the first PT event."""
from contextlib import closing
import hmac
import json
import logging
from pathlib import Path
import sqlite3
import time
import zlib

from ..domain.player_watch import Entry, Frame
from .history_compression import envelope, unenvelope

from ..domain.point_forecasting import VERSION, forecasts


def identity(event):
    return (event.server, event.event_id, event.start_ms, event.end_ms, VERSION)


class PointExperiment:
    def __init__(self, path, *, clock=time.time):
        self.path = Path(path)
        self.clock = clock

    def _read(self):
        return sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro', uri=True, timeout=0.2)

    def bind(self, event):
        """Pin one event, including its schedule and algorithm version, across restarts."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS event (
                id INTEGER PRIMARY KEY CHECK (id=1), server TEXT, event_id TEXT,
                start_ms INTEGER, end_ms INTEGER, version TEXT)''')
            db.execute('''CREATE TABLE IF NOT EXISTS trials (
                position INTEGER, observed INTEGER, score TEXT, issued INTEGER,
                predictions TEXT, selected TEXT, errors TEXT, checks INTEGER,
                PRIMARY KEY(position, observed))''')
            db.execute('''CREATE TABLE IF NOT EXISTS players (
                first_pos INTEGER, observed INTEGER, tags BLOB, payload BLOB,
                PRIMARY KEY(first_pos, observed))''')
            db.execute('CREATE INDEX IF NOT EXISTS players_by_time ON players(observed)')
            db.execute('CREATE TABLE IF NOT EXISTS salt (id INTEGER PRIMARY KEY, key BLOB)')
            db.execute('INSERT OR IGNORE INTO salt VALUES (1, randomblob(32))')
            db.execute('INSERT OR IGNORE INTO event VALUES (1,?,?,?,?,?)', identity(event))
            return db.execute('SELECT * FROM event').fetchone()[1:] == identity(event)

    def expire(self):
        if self.path.is_file():
            with closing(sqlite3.connect(self.path)) as db, db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='players'").fetchone():
                    db.execute('DELETE FROM players WHERE observed<?', (int(self.clock()*1000)-30*86400000,))

    def frames(self, event, profiles, through, *, start=0, include_all=False):
        """Only reconstruct requested identities. Names and raw IDs never enter SQLite."""
        if not profiles or not self.path.is_file():
            return []
        frames = {}
        try:
            with closing(self._read()) as db:
                if db.execute('SELECT * FROM event').fetchone()[1:] != identity(event):
                    return []
                key, = db.execute('SELECT key FROM salt WHERE id=1').fetchone()
                lookup = {hmac.digest(key, pid.encode('ascii'), 'sha256')[:16]: pid for pid in profiles}
                where = ' OR '.join('instr(tags,?)' for _ in lookup)
                query = ('SELECT observed,tags,payload FROM players WHERE observed<=? '
                         'AND observed>=? AND (' + where + ')')
                if include_all:
                    query = query.replace('AND (instr', 'AND (first_pos=1 OR instr')
                since = max(start, event.start_ms, int(self.clock()*1000)-30*86400000)
                for stamp, tags, payload in db.execute(query, (through, since, *lookup)):
                    rows = frames.setdefault(stamp, {})
                    for i, (position, rank, score) in enumerate(json.loads(unenvelope(payload))):
                        tag = tags[16*i:16*i+16]
                        pid = lookup.get(tag)
                        if include_all and position <= 10 and not pid:
                            pid = tag
                        if pid:
                            rows[pid] = Entry(position, rank, score, None) if pid not in rows else None
        except (sqlite3.Error, TypeError, ValueError, zlib.error) as exc:
            logging.getLogger(__name__).warning("PT observations unavailable type=%s", type(exc).__name__)
            return []
        return [Frame(t, {p: row for p, row in rows.items() if row}, False)
                for t, rows in sorted(frames.items())]

    def record(self, event, samples, pages=()):
        """Never issue retrospectively, even if a later fetch backfills old data."""
        pending = []
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT * FROM event').fetchone()[1:] != identity(event):
                return 0
            for position, (at, score) in samples.items():
                if not event.start_ms <= at < event.end_ms:
                    continue
                last = db.execute('SELECT max(observed) FROM trials WHERE position=?', (position,)).fetchone()[0]
                if last is not None and at <= last:
                    continue
                pairs = [(t, int(s) if s is not None else None) for t, s in db.execute(
                    'SELECT observed,score FROM trials WHERE position=? ORDER BY observed', (position,))]
                pairs.append((at, score))
                frame = next((f for f in forecasts(pairs, event.start_ms, event.end_ms) if f.at == at), None)
                pending.append((position, at, None if score is None else str(score), frame))
            issued = int(self.clock()*1000)
            if issued >= event.end_ms:
                return 0
            rows = [(p, at, score, issued, json.dumps(f.values) if f else None,
                     f.selected if f else None, json.dumps(f.errors) if f else None, f.checks if f else 0)
                    for p, at, score, f in pending if at <= issued]
            for first, page in pages:
                entries = [e for e in page if e.profile and e.value is not None and e.position <= 1000]
                if not entries or not event.start_ms <= entries[0].observed_ms <= issued:
                    continue
                key, = db.execute('SELECT key FROM salt WHERE id=1').fetchone()
                tags = b''.join(hmac.digest(key, e.profile.encode('ascii'), 'sha256')[:16] for e in entries)
                scores = [(e.position, e.rank, e.value) for e in entries]
                db.execute('INSERT OR IGNORE INTO players VALUES (?,?,?,?)',
                           (first, entries[0].observed_ms, tags, envelope(json.dumps(scores).encode())))
            db.executemany('INSERT INTO trials VALUES (?,?,?,?,?,?,?,?)', rows)
            return len(rows)

    def history(self, event, positions):
        """Read the recorded stream for a chart without creating or updating any file."""
        if not self.path.is_file():
            return {}
        try:
            with closing(self._read()) as db:
                if db.execute('SELECT * FROM event').fetchone()[1:] != identity(event):
                    return {}
                result = {}
                for p, through in positions.items():
                    scores, recorded = {}, {}
                    for t, s, payload, selected in db.execute(
                            'SELECT observed, score, predictions, selected FROM trials '
                            'WHERE position=? AND observed<=? ORDER BY observed', (p, through)):
                        scores[t] = int(s) if s is not None else None
                        if payload:
                            recorded[t] = (selected, json.loads(payload)[selected])
                    if scores:
                        result[p] = scores, recorded
                return result
        except (sqlite3.Error, TypeError, KeyError, ValueError) as exc:
            logging.getLogger(__name__).warning("PT history unavailable type=%s", type(exc).__name__)
            return {}

    def checkpoints(self, event, positions, horizons):
        """Only use predictions issued by the checkpoint and based on fresh observations."""
        with closing(self._read()) as db:
            if db.execute('SELECT * FROM event').fetchone()[1:] != identity(event):
                raise ValueError('活动、时间或算法版本与采样库不符')
            for hours in horizons:
                cutoff = event.end_ms - hours*3_600_000
                for p in positions:
                    row = db.execute('''SELECT observed, issued, predictions, selected FROM trials
                        WHERE position=? AND observed>=? AND issued<=? AND predictions IS NOT NULL
                        ORDER BY issued DESC, observed DESC LIMIT 1''', (p, cutoff-900_000, cutoff)).fetchone()
                    if row:
                        observed, issued, payload, model = row
                        yield hours, p, observed, issued, json.loads(payload), model
