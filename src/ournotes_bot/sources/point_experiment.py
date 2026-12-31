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
from ..domain.point_lines import RecordedPoints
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
            # Additive migration: keep old players rows untouched. A disputed page
            # can never become usable again just by replaying its first version.
            db.execute('''CREATE TABLE IF NOT EXISTS player_conflicts (
                first_pos INTEGER, observed INTEGER, PRIMARY KEY(first_pos, observed))''')
            # Rank conflicts live as long as the immutable trials they qualify.
            # They are not deleted with the shorter-lived anonymous player pages.
            db.execute('''CREATE TABLE IF NOT EXISTS point_conflicts (
                position INTEGER, observed INTEGER, PRIMARY KEY(position, observed))''')
            db.execute('CREATE TABLE IF NOT EXISTS salt (id INTEGER PRIMARY KEY, key BLOB)')
            db.execute('INSERT OR IGNORE INTO salt VALUES (1, randomblob(32))')
            db.execute('INSERT OR IGNORE INTO event VALUES (1,?,?,?,?,?)', identity(event))
            return db.execute('SELECT * FROM event').fetchone()[1:] == identity(event)

    def expire(self):
        if self.path.is_file():
            with closing(sqlite3.connect(self.path)) as db, db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='players'").fetchone():
                    cutoff = int(self.clock()*1000)-30*86400000
                    db.execute('DELETE FROM players WHERE observed<?', (cutoff,))
                    if self._has_conflicts(db):
                        db.execute('DELETE FROM player_conflicts WHERE observed<?', (cutoff,))

    @staticmethod
    def _has_conflicts(db):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='player_conflicts'").fetchone()

    def frames(self, event, profiles, through, *, start=0, include_all=False, top_endpoint=False, current_at=None):
        """Only reconstruct requested identities. Names and raw IDs never enter SQLite."""
        if not profiles or not self.path.is_file():
            return []
        frames, observed_pages, disputed, top_times = {}, {}, set(), set()
        try:
            with closing(self._read()) as db:
                db.execute('BEGIN')  # Discover relevant pages and read them from one snapshot.
                if db.execute('SELECT * FROM event').fetchone()[1:] != identity(event):
                    return []
                key, = db.execute('SELECT key FROM salt WHERE id=1').fetchone()
                lookup = {hmac.digest(key, pid.encode('ascii'), 'sha256')[:16]: pid for pid in profiles}
                expected = {row.position: pid for pid, row in profiles.items() if row.position is not None}
                where = ' OR '.join('instr(tags,?)' for _ in lookup)
                since = max(start, event.start_ms, int(self.clock()*1000)-30*86400000)
                # A page observed without the target is evidence of a missing
                # sample, not proof of leaving the whole board. Retain its time.
                # Rotating unrelated pages must not create artificial gaps.
                bounds = 'observed BETWEEN ? AND ?'
                pages = {first for (first,) in db.execute(
                    'SELECT DISTINCT first_pos FROM players WHERE ' + bounds + ' AND (' + where + ')',
                    (since, through, *lookup))}
                pages.update((row.position-1)//100*100+1 for row in profiles.values()
                             if row.position is not None and 1 <= row.position <= 1000)
                if include_all or top_endpoint:
                    pages.add(1)
                if not pages:
                    return []
                placeholders = ','.join('?' for _ in pages)
                query = ('SELECT p.first_pos,p.observed,p.tags,p.payload,'
                         + ('c.observed IS NOT NULL FROM players p LEFT JOIN player_conflicts c '
                            'USING(first_pos, observed)' if self._has_conflicts(db) else '0 FROM players p')
                         + ' WHERE p.' + bounds + ' AND p.first_pos IN (' + placeholders + ')')
                for first, stamp, tags, payload, conflict in db.execute(query, (since, through, *sorted(pages))):
                    rows = frames.setdefault(stamp, {})
                    observed_pages.setdefault(stamp, set()).add(first)
                    if first == 1:
                        top_times.add(stamp)
                    if conflict:
                        disputed.add(stamp)
                        continue
                    for i, (position, rank, score) in enumerate(json.loads(unenvelope(payload))):
                        tag = tags[16*i:16*i+16]
                        pid = lookup.get(tag)
                        # Compare known occupants before filtering other identities out.
                        if stamp == current_at and position in expected and expected[position] != pid:
                            disputed.add(stamp)
                        if include_all and position <= 10 and not pid:
                            pid = tag
                        if pid:
                            if pid in rows:
                                disputed.add(stamp)
                                rows[pid] = None
                            else:
                                rows[pid] = Entry(position, rank, score, None)
        except (sqlite3.Error, TypeError, ValueError, zlib.error) as exc:
            logging.getLogger(__name__).warning("PT observations unavailable type=%s", type(exc).__name__)
            return []
        # A later rotating page does not become the top-ten snapshot. A
        # disputed/empty last top page is retained rather than silently skipped.
        if top_endpoint:
            if not top_times:
                return []
            through = max(top_times)
        # Discovery spans the whole window. Once a player moves, polls of
        # their former page alone no longer say anything about their absence.
        last_page = {}
        result = []
        for stamp, rows in sorted(frames.items()):
            if stamp > through:
                break
            if (not rows and stamp not in disputed and not (include_all and stamp in top_times)
                    and observed_pages[stamp].isdisjoint(last_page.values())):
                continue
            valid = {pid: row for pid, row in rows.items() if row}
            if stamp not in disputed:
                for pid, row in valid.items():
                    if pid in profiles:
                        last_page[pid] = (row.position-1)//100*100+1
            result.append(Frame(stamp, valid, False, unreliable=stamp in disputed))
        return result

    @staticmethod
    def _rank_conflicts(db, position, through):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='point_conflicts'").fetchone():
            return set()
        return {stamp for (stamp,) in db.execute(
            'SELECT observed FROM point_conflicts WHERE position=? AND observed<=?', (position, through))}

    def _record_pages(self, db, event, pages, issued):
        key, = db.execute('SELECT key FROM salt WHERE id=1').fetchone()
        for first, page in pages:
            if not page or not event.start_ms <= page[0].observed_ms <= issued:
                continue
            at = page[0].observed_ms
            if any(e.observed_ms != at for e in page):
                # No single coherent observation time can be assigned to this batch.
                continue
            entries = [e for e in page if e.profile and e.value is not None and e.position <= 1000]
            incoming = {e.position: (hmac.digest(key, e.profile.encode('ascii'), 'sha256')[:16],
                                     e.rank, e.value) for e in entries}
            prior = db.execute('SELECT tags,payload FROM players WHERE first_pos=? AND observed=?',
                               (first, at)).fetchone()
            merged = incoming
            if prior is not None:
                try:
                    stored = {p: (prior[0][16*i:16*i+16], r, v)
                              for i, (p, r, v) in enumerate(json.loads(unenvelope(prior[1])))}
                except (TypeError, ValueError, zlib.error):
                    db.execute('INSERT OR IGNORE INTO player_conflicts VALUES (?,?)', (first, at))
                    continue
                shared = stored.keys() & incoming.keys()
                differing_scores = [(p, at) for p in shared if stored[p][2] != incoming[p][2]]
                db.executemany('INSERT OR IGNORE INTO point_conflicts VALUES (?,?)', differing_scores)
                candidate = {**stored, **incoming}
                if any(stored[p] != incoming[p] for p in shared) or len({v[0] for v in candidate.values()}) < len(candidate):
                    db.execute('INSERT OR IGNORE INTO player_conflicts VALUES (?,?)', (first, at))
                # Retain the first version of overlapping rows (now masked by
                # the conflict marker), but remember additional known positions
                # so a later contradictory value there is detectable as well.
                merged = {**incoming, **stored}
                if merged == stored:
                    continue  # identical replay or merely absent fields
            # Combine non-conflicting coverage; missing fields alone are not a
            # contradictory measurement, and never delete previously known rows.
            tags = b''.join(row[0] for _, row in sorted(merged.items()))
            scores = [(p, row[1], row[2]) for p, row in sorted(merged.items())]
            payload = envelope(json.dumps(scores).encode())
            db.execute('''INSERT INTO players VALUES (?,?,?,?) ON CONFLICT(first_pos,observed)
                DO UPDATE SET tags=excluded.tags,payload=excluded.payload''', (first, at, tags, payload))

    def record(self, event, samples, pages=()):
        """Never issue retrospectively, even if a later fetch backfills old data."""
        pending = []
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT * FROM event').fetchone()[1:] != identity(event):
                return 0
            received = int(self.clock()*1000)
            if received >= event.end_ms:
                return 0
            self._record_pages(db, event, pages, received)
            for position, (at, score) in samples.items():
                if not event.start_ms <= at <= received or at >= event.end_ms:
                    continue
                prior = db.execute('SELECT score FROM trials WHERE position=? AND observed=?',
                                   (position, at)).fetchone()
                if prior is not None:
                    if score is not None and prior[0] is not None and int(prior[0]) != score:
                        db.execute('INSERT OR IGNORE INTO point_conflicts VALUES (?,?)', (position, at))
                    continue
                last = db.execute('SELECT max(observed) FROM trials WHERE position=?', (position,)).fetchone()[0]
                if last is not None and at <= last:
                    continue
                disputed = self._rank_conflicts(db, position, at)
                known = {t: int(s) if s is not None else None for t, s in db.execute(
                    'SELECT observed,score FROM trials WHERE position=? ORDER BY observed', (position,))}
                known[at] = score
                known.update(dict.fromkeys(disputed))
                pairs = sorted(known.items())
                frame = next((f for f in forecasts(pairs, event.start_ms, event.end_ms) if f.at == at), None)
                pending.append((position, at, None if score is None else str(score), frame))
            issued = int(self.clock()*1000)
            if issued >= event.end_ms:
                db.rollback()
                return 0
            rows = [(p, at, score, issued, json.dumps(f.values) if f else None,
                     f.selected if f else None, json.dumps(f.errors) if f else None, f.checks if f else 0)
                    for p, at, score, f in pending if at <= issued]
            db.executemany('INSERT INTO trials VALUES (?,?,?,?,?,?,?,?)', rows)
            return len(rows)

    def history(self, event, positions):
        """Read the recorded stream for a chart without creating or updating any file."""
        if not self.path.is_file():
            return {}
        try:
            with closing(self._read()) as db:
                db.execute('BEGIN')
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
                    disputed = self._rank_conflicts(db, p, through)
                    scores.update(dict.fromkeys(disputed))
                    if scores:
                        result[p] = RecordedPoints(scores, recorded, frozenset(disputed))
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
