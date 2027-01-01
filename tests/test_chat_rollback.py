"""Offline rollback check against the actual delivery and chat schemas."""
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from ournotes_bot.application.chat_store import ChatStore
from ournotes_bot.application.delivery_ledger import Ledger
from scripts.check_chat_rollback import check


class ChatRollbackTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.ledger_path = self.root / 'deliveries-v1.sqlite3'
        self.chat_path = self.root / 'chat-v1.sqlite3'
        identity = 'demo\0app'
        now = time.time()
        scope = dict(instance_id='demo', app_id='app', platform='qq', conversation_id='g', kind='group')
        request = SimpleNamespace(request_id='r', content_digest='hash', gateway_epoch='e',
                                  context_id='c', ingress_seq=1, timestamp_ms=int(now*1000))
        with (closing(Ledger(self.ledger_path, identity, 'runtime', now)) as ledger,
              closing(ChatStore(self.chat_path, identity)) as chat):
            ledger.register('e')
            ledger.admit(request, 'runtime', 'd', now)
            draft = chat.stage_final('d', '0:f', scope, 'fixture', {}, [], None, now+60)
            ledger.prepared('d', 1, projections=[('0', *draft[1:])])
            ledger.fallback('d', '0')
            ledger.intent('d', '0:f', 'attempt')
            ledger.ack('d', '0:f', 'attempt', 'success', 'message', now=now)
            self.assertTrue(chat.project_final(chat.final_candidate('d', '0:f'), 'message', now))
            ledger.projection_done('d', '0:f', 'done')
            ledger.finish('d', 'finished')
            ledger.retire('e')

    def change(self, path, sql, params=()):
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(sql, params)

    def test_closed_consistent_pair_and_missing_file(self):
        before = {f: f.read_bytes() for f in self.root.iterdir()}
        check(self.root)
        self.assertEqual(before, {f: f.read_bytes() for f in self.root.iterdir()})
        self.chat_path.rename(self.root / 'other.sqlite3')
        with self.assertRaises(FileNotFoundError):
            check(self.root)
        self.assertFalse(self.chat_path.exists())

    def test_closed_wal_pair_never_creates_sidecars(self):
        for path in (self.chat_path, self.ledger_path):
            self.change(path, 'PRAGMA journal_mode=WAL')
        before = {f: f.read_bytes() for f in self.root.iterdir()}
        check(self.root)
        self.assertEqual(before, {f: f.read_bytes() for f in self.root.iterdir()})
        check(self.root)
        Path(str(self.chat_path) + '-wal').touch()
        with self.assertRaisesRegex(ValueError, 'need_closed_databases'):
            check(self.root)

    def test_rejects_old_split_key_and_unapplied_revocation(self):
        self.change(self.chat_path, "UPDATE chat_projection_history SET part='0'")
        with self.assertRaisesRegex(ValueError, 'inconsistent_history'):
            check(self.root)
        self.change(self.chat_path, "UPDATE chat_projection_history SET part='0:f'")
        self.change(self.ledger_path, "UPDATE projections SET state='blocked'")
        with self.assertRaisesRegex(ValueError, 'inconsistent_history'):
            check(self.root)

    def test_missing_recent_ledger_blocks_but_old_retained_history_is_allowed(self):
        with closing(sqlite3.connect(self.ledger_path)) as connection, connection:
            connection.execute('PRAGMA foreign_keys=ON')
            connection.execute('DELETE FROM requests')
        with self.assertRaisesRegex(ValueError, 'inconsistent_history'):
            check(self.root)
        self.change(self.chat_path, 'UPDATE chat_projection_history SET created=created-90000')
        check(self.root)

    def test_refuses_unsettled_or_unrelated_pair(self):
        for state in ('candidate', 'pending', 'gap'):
            self.change(self.ledger_path, 'UPDATE projections SET state=?', (state,))
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, 'unresolved_projection'):
                check(self.root)
        self.change(self.ledger_path, "UPDATE parts SET status='uncertain'")
        with self.assertRaisesRegex(ValueError, 'unresolved_send'):
            check(self.root)
        self.change(self.chat_path, "UPDATE meta SET value='other' WHERE key='identity'")
        with self.assertRaisesRegex(ValueError, 'incompatible_database_pair'):
            check(self.root)
