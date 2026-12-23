"""SQLite ownership of monitoring, canonical translations and per-group, per-part receipts."""
import hashlib
import json
import re
import sqlite3
import time

from .backend_protocol import require
from .news_settings import DEFAULTS, TTL, caption, encode, targets, validate


class NewsStore:
    def __init__(self, path, namespace, *, clock=time.time, handoff=()):
        self.handoff = frozenset(handoff)
        self.clock = clock
        self.db = db = sqlite3.connect(path, timeout=.25)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA max_page_count=131072")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS settings(singleton INTEGER PRIMARY KEY, binding TEXT, rev INTEGER, body TEXT);
            CREATE TABLE IF NOT EXISTS sources(handle TEXT PRIMARY KEY, actor TEXT, anchor TEXT, checked REAL,
                success REAL, due REAL, failures INTEGER, error TEXT);
            CREATE TABLE IF NOT EXISTS handoffs(gid TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS approvals(gid TEXT, ref INTEGER, PRIMARY KEY(gid,ref));
            CREATE TABLE IF NOT EXISTS subscriptions(gid TEXT, handle TEXT, kind TEXT, since REAL, PRIMARY KEY(gid,handle,kind));
            CREATE TABLE IF NOT EXISTS stories(post TEXT PRIMARY KEY, source_text TEXT, translated TEXT, status TEXT,
                due REAL, tries INTEGER, published REAL);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, handle TEXT, post TEXT, info TEXT,
                reason TEXT, observed REAL, UNIQUE(handle,post));
            CREATE TABLE IF NOT EXISTS outbox(gid TEXT, post TEXT, ref INTEGER, part INTEGER, status TEXT, token TEXT,
                epoch TEXT, updated REAL, receipt TEXT, PRIMARY KEY(gid,post,part));
            CREATE UNIQUE INDEX IF NOT EXISTS outbox_attempt ON outbox(token) WHERE token IS NOT NULL;
            CREATE INDEX IF NOT EXISTS by_status ON outbox(status,ref,part);
            CREATE INDEX IF NOT EXISTS by_post ON events(post);
            CREATE INDEX IF NOT EXISTS by_story_status ON stories(status,due);
            CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY, digest TEXT, created REAL);
            """)
            with db:
                db.execute("INSERT OR IGNORE INTO settings VALUES(1,?,0,?)", (namespace,encode(DEFAULTS)))
                require(self.one("SELECT binding FROM settings")[0] == namespace, 'news_instance')
                db.execute("UPDATE outbox SET status='uncertain' WHERE status='sending'")
                db.execute("UPDATE stories SET status='review' WHERE status='translating'")
                # A shadow run must never accumulate a deliverable backlog, even across restarts.
                previous = {r[0] for r in db.execute('SELECT gid FROM handoffs')}
                db.executemany("UPDATE subscriptions SET since=? WHERE gid=?",
                               ((clock(),gid) for gid in self.handoff - previous))
                db.execute("DELETE FROM handoffs")
                db.executemany("INSERT INTO handoffs VALUES(?)", ((gid,) for gid in self.handoff))
                for row in db.execute("SELECT DISTINCT gid FROM outbox").fetchall():
                    if row[0] not in self.handoff:
                        db.execute("UPDATE outbox SET status='preview' WHERE gid=? AND status IN ('pending','manual','failed')",(row[0],))
                self.clean()
        except BaseException:
            db.close()
            raise

    def one(self, sql, args=()):
        return self.db.execute(sql,args).fetchone()

    def settings(self):
        row = self.one("SELECT rev,body FROM settings")
        cfg = json.loads(row['body'])
        validate(cfg)
        return row['rev'], cfg

    def change(self, value):
        require(isinstance(value,dict) and set(value)=={'id','rev','action','data'}
                and isinstance(value['id'],str) and re.fullmatch('[0-9a-f]{32}',value['id'])
                and type(value['rev']) is int, 'news_input')
        signature = hashlib.sha256(encode(value).encode()).hexdigest()
        now = self.clock()
        with self.db as db:
            db.execute('BEGIN IMMEDIATE')
            old = self.one("SELECT digest FROM operations WHERE id=?", (value['id'],))
            if old:
                require(old[0] == signature,'news_conflict',409)
                return
            rev, cfg = self.settings()
            require(value['rev']==rev,'news_conflict',409)
            obj = value['data']
            if value['action']=='save':
                validate(obj)
                before, after = targets(cfg), targets(obj)
                db.executemany('DELETE FROM subscriptions WHERE gid=? AND handle=? AND kind=?',before-after)
                db.executemany('INSERT INTO subscriptions VALUES(?,?,?,?)', (k+(now,) for k in after-before))
                for a in obj['accounts']:
                    db.execute("INSERT OR IGNORE INTO sources VALUES(?,NULL,NULL,NULL,NULL,0,0,'')",(a['handle'],))
                active = {a['handle'] for a in obj['accounts'] if a['enabled'] and obj['enabled']}
                for row in db.execute('SELECT handle FROM sources').fetchall():
                    if row[0] not in {a['handle'] for a in obj['accounts']}:
                        db.execute('DELETE FROM sources WHERE handle=?',(row[0],))
                    elif row[0] not in active:
                        db.execute('UPDATE sources SET anchor=NULL,due=0,error='',failures=0 WHERE handle=?',(row[0],))
                db.execute("""UPDATE outbox SET status='cancelled' WHERE status IN ('pending','manual','failed')
                    AND NOT EXISTS(SELECT 1 FROM events e JOIN subscriptions s ON s.handle=e.handle
                    AND s.kind=json_extract(e.info,'$.kind') WHERE e.id=ref AND s.gid=outbox.gid AND s.since<=e.observed)""")
                cfg = obj
            else:
                self.action(value['action'],obj,now)
            db.execute("UPDATE settings SET rev=rev+1, body=?", (encode(cfg),))
            db.execute("INSERT INTO operations VALUES(?,?,?)",(value['id'],signature,now))

    def action(self, action, obj, now):
        require(isinstance(obj,dict) and type(obj.get('event')) is int and 0<obj['event']<2**63,'news_action')
        row = self.one('SELECT post FROM events WHERE id=?',(obj['event'],))
        require(row is not None,'news_gone',409)
        post = row[0]
        if action=='remove':
            self.erase(post)
        elif action=='translate':
            current = self.one('SELECT status FROM stories WHERE post=?',(post,))
            require(current and current[0] in ('pending','retry','review','budget') and
                    self.one("SELECT 1 FROM events WHERE post=? AND reason=''",(post,)), 'news_not_translatable')
            self.db.execute("UPDATE stories SET due=0,status='pending',tries=0 WHERE post=?",(post,))
        else:
            require(action in ('approve','retry') and isinstance(obj.get('group'),str),'news_action')
            prev = 'manual' if action=='approve' else 'failed'
            require(obj['group'] in self.handoff,'news_stopped',409)
            updated = self.db.execute("""UPDATE outbox SET status='pending', token=NULL, updated=? WHERE
                ref=? AND gid=? AND status=?""",(now,obj['event'],obj['group'],prev))
            require(updated.rowcount>0,'news_changed',409)
            self.db.execute("INSERT OR IGNORE INTO approvals VALUES(?,?)",(obj['group'],obj['event']))

    def erase(self,post):
        self.db.execute("DELETE FROM approvals WHERE ref IN (SELECT id FROM events WHERE post=?)",(post,))
        self.db.execute("DELETE FROM events WHERE post=?",(post,))
        self.db.execute("DELETE FROM stories WHERE post=?",(post,))
        self.db.execute("""UPDATE outbox SET status='cancelled' WHERE post=?
                           AND status IN ('manual','pending','failed')""",(post,))
        self.db.execute("INSERT OR IGNORE INTO withdrawn VALUES(?)",(post,))

    def clean(self):
        now = self.clock()
        with self.db as db:
            db.execute('CREATE TABLE IF NOT EXISTS withdrawn(post TEXT PRIMARY KEY)')
            for row in db.execute("SELECT post FROM stories WHERE published<=? LIMIT 200",(now-TTL,)).fetchall():
                self.erase(row[0])
            db.execute("DELETE FROM operations WHERE created<?",(now-TTL,))
            self.age_queue(now)
            db.execute("UPDATE outbox SET status='uncertain' WHERE status='sending' AND updated<?",(now-90,))
            db.execute("""UPDATE outbox SET status='cancelled' WHERE part>0 AND status IN ('manual','pending','failed')
                AND ref IN (SELECT id FROM events WHERE observed<=?)""",(now-604800,))

    def age_queue(self, now):
        # A long translation or delivery outage can turn a fresh post into a manual backfill.
        self.db.execute("""UPDATE outbox SET status='manual' WHERE status='pending' AND part=0
            AND post IN (SELECT post FROM stories WHERE published<?)
            AND NOT EXISTS (SELECT 1 FROM approvals a WHERE a.gid=outbox.gid AND a.ref=outbox.ref)""",
            (now-86400,))

    def ingest(self, account, batch):
        """Newest first, including the previous anchor. Commit only complete pages and durable queue together."""
        now = self.clock()
        name = account['handle']
        with self.db as db:
            src = self.one("SELECT * FROM sources WHERE handle=?",(name,))
            actor = batch[0]['actor']
            require(all(x['actor']==actor and x['source']==name for x in batch)
                    and src['actor'] in (None,actor),'news_identity_changed')
            if src['anchor']:
                require(batch[-1]['post']==src['anchor'],'news_gap')
                for info in reversed(batch[:-1]):
                    self.record(info,now)
            db.execute("""UPDATE sources SET actor=?,anchor=?,checked=?,success=?,due=?,failures=0,error=''
                          WHERE handle=?""",(actor,batch[0]['post'],now,now,now+account['minutes']*60,name))

    def record(self, info, now):
        db = self.db
        post, published, name = info['post'], info['published'], info['source']
        if published<=now-TTL or self.one('SELECT 1 FROM withdrawn WHERE post=?',(post,)):
            return
        sql = "INSERT OR IGNORE INTO stories VALUES(?,?,NULL,'pending',0,0,?)"
        db.execute(sql,(post,info['text'],published))
        reason = info['reason']
        if self.one('SELECT source_text FROM stories WHERE post=?',(post,))[0]!=info['text']:
            reason = 'changed'
            db.execute("UPDATE stories SET status='review' WHERE post=?",(post,))
            db.execute("UPDATE events SET reason='changed' WHERE post=?",(post,))
        insert = db.execute("INSERT OR IGNORE INTO events(handle,post,info,reason,observed) VALUES(?,?,?,?,?)",
                            (name,post,encode(info),reason,now))
        if not insert.rowcount or reason:
            return
        # Repost timestamps are unknown. Do not infer freshness from the time the original was written.
        stamp = now if info['kind']=='repost' else published
        for group in db.execute("SELECT gid FROM subscriptions WHERE handle=? AND kind=? AND since<=?",
                                (name,info['kind'],stamp)):
            gid = group[0]
            state = 'preview' if gid not in self.handoff else ('manual' if now-published>86400 else 'pending')
            if self.one("SELECT 1 FROM outbox WHERE gid=? AND post=? AND status!='cancelled'",(gid,post)):
                continue
            db.execute("DELETE FROM outbox WHERE gid=? AND post=? AND status='cancelled'",(gid,post))
            db.executemany("INSERT INTO outbox VALUES(?,?,?,?,?,NULL,NULL,?,NULL)",
                ((gid,post,insert.lastrowid,i,state,now) for i in range(len(info['media'])+1)))

    def preview(self, row, cfg):
        info = json.loads(row['info'])
        label = next((a['label'] for a in cfg['accounts'] if a['handle']==info['source']),info['source'])
        return caption(info,label,row['translated']) if row['translated'] and not row['reason'] else ''

    def status(self, offset=0):
        rev,cfg = self.settings()
        history = []
        for row in self.db.execute("""SELECT e.*,s.status,s.translated FROM events e JOIN stories s USING(post)
                WHERE s.published>? ORDER BY e.id DESC LIMIT 11 OFFSET ?""",(self.clock()-TTL,offset)):
            info = json.loads(row['info'])
            deliveries = [dict(x) for x in self.db.execute(
                "SELECT gid,part,status,receipt FROM outbox WHERE ref=? ORDER BY gid,part",(row['id'],))]
            history.append(dict(id=row['id'],handle=row['handle'],post=row['post'],author=info['author'],
                kind=info['kind'],stamp=info['published'],original=info['text'],media=len(info['media']),
                reason=row['reason'] or row['status'],preview=self.preview(row,cfg),deliveries=deliveries))
        sources = {r['handle']:dict(r) for r in self.db.execute('SELECT * FROM sources')
                   if any(r['handle']==a['handle'] for a in cfg['accounts'])}
        return dict(rev=rev,config=cfg,sources=sources,history=history[:10],more=len(history)>10,
                    pending=self.one("SELECT count(*) FROM outbox WHERE status='pending'")[0],
                    review=self.one("SELECT count(*) FROM outbox WHERE status IN ('uncertain','manual','failed')")[0])
