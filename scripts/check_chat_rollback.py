"""Check receipt and chat projection compatibility on a stopped backend's state copy."""
import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


def check(state_dir: Path) -> None:
    """Read only the pair of databases. Never repair, replay or print message data."""
    def database(name):
        path = (state_dir / name).resolve(strict=True)
        if not path.is_file() or any(Path(str(path) + suffix).exists() for suffix in ('-journal', '-wal', '-shm')):
            raise ValueError('need_closed_databases')
        return path.as_uri() + '?mode=ro&immutable=1'

    with closing(sqlite3.connect(database('deliveries-v1.sqlite3'), uri=True, timeout=0)) as db:
        db.execute('ATTACH DATABASE ? AS chat', (database('chat-v1.sqlite3'),))
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        ledger = dict(db.execute('SELECT key,value FROM main.meta'))
        chat = dict(db.execute('SELECT key,value FROM chat.meta'))
        if (ledger.get('schema') != '2' or chat.get('schema') != 'chat/1'
                or db.execute('PRAGMA chat.user_version').fetchone() != (4,)
                or not ledger.get('namespace') or ledger['namespace'] != chat.get('identity')):
            raise ValueError('incompatible_database_pair')
        for schema in ('main', 'chat'):
            if (db.execute(f'PRAGMA {schema}.quick_check').fetchall() != [('ok',)]
                    or db.execute(f'PRAGMA {schema}.foreign_key_check').fetchone()):
                raise ValueError('database_integrity')

        def reject(sql, reason):
            if db.execute(sql + ' LIMIT 1').fetchone():
                raise ValueError(reason)

        reject("SELECT 1 FROM requests WHERE status IN ('preparing','prepared')", 'in_flight')
        reject("SELECT 1 FROM parts WHERE status IN ('pending','sending','uncertain')", 'unresolved_send')
        reject("""
            SELECT 1 FROM parts WHERE mode NOT IN ('primary','fallback')
               OR id != CAST(position AS TEXT) || CASE mode WHEN 'fallback' THEN ':f' ELSE '' END
        """, 'invalid_part_id')
        reject("SELECT 1 FROM projections WHERE state NOT IN ('done','blocked','expired')", 'unresolved_projection')
        reject('SELECT 1 FROM chat.chat_final_candidates', 'unresolved_candidate')
        # The delivery ledger has a shorter lifetime than chat. A retained
        # delivery must agree exactly, including a subsequent denial of context.
        # A deleted/expired chat message never needs to be recreated for rollback.
        reject("""
            SELECT 1 FROM chat.chat_projection_history h
            LEFT JOIN requests r ON r.delivery=h.delivery
            LEFT JOIN projections p ON p.delivery=h.delivery AND p.part=h.part
            LEFT JOIN parts s ON s.delivery=h.delivery AND s.id=h.part
            WHERE CASE WHEN r.delivery IS NULL THEN h.created >= CAST(strftime('%s','now') AS INTEGER) - 86400
                  ELSE p.state IS NOT 'done' OR s.receipt IS NOT 'success'
                    OR s.message IS NOT h.message_id OR p.acknowledged IS NOT h.created
                    OR p.digest IS NOT h.digest END
        """, 'inconsistent_history')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', type=Path, required=True)
    args = parser.parse_args()
    try:
        check(args.state_dir)
    except (OSError, sqlite3.Error, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else 'database_unavailable'
        parser.exit(1, f'Chat rollback blocked ({reason}). Recover with the current backend first.\n')
    print('Chat receipt and projection checks passed.')


if __name__ == '__main__':
    main()
