"""A claim is a preview; only the live gateway may record an intent, once, before a QQ request."""
from contextlib import closing
import json
import re
import uuid

from .backend_protocol import identity, require
from .news_settings import GID, TTL
from ..sources.news_feed import media_type


def present(backend, gid):
    if backend.notices is None:
        return False
    with closing(backend.notices.store.connect()) as db:
        row = db.execute('SELECT present,allowed FROM groups WHERE app=? AND gid=?',
                         (backend.app_id,gid)).fetchone()
        return bool(row and row[0] and row[1]!=0)


def ack(store, epoch, data):
    token, result, receipt = (data.get(k) for k in ('token','result','receipt'))
    require(identity(token) and result in ('success','failed','uncertain','aborted') and
            (identity(receipt) if result=='success' else receipt is None),'news_receipt')
    row = store.one('SELECT * FROM outbox WHERE token=? AND epoch=?',(token,epoch))
    require(row is not None,'news_attempt')
    if row['status']=='sending':
        state = 'pending' if result=='aborted' else result
        with store.db:
            store.db.execute('UPDATE outbox SET status=?,receipt=?,updated=? WHERE token=?',
                             (state,receipt,store.clock(),token))
    return {'ok':True}


def delivery(service, data):
    store, backend = service.store, service.runtime.backend
    require(isinstance(data,dict) and data.get('app')==backend.app_id and identity(data.get('epoch')),'news_gateway')
    epoch = data['epoch']
    if data.get('event')=='ack':
        return ack(store,epoch,data)
    require(backend.accepting() and backend.ledger.active(epoch) and not backend.recovery_revoked,'news_stopped',409)
    scope = data.get('scope')
    require(isinstance(scope,dict) and scope.get('kind') in ('selected','all'),'news_scope')
    selected = scope['kind']=='selected'
    ids = scope.get('group_ids' if selected else 'exclude_group_ids')
    require(isinstance(ids,list) and len(ids)<=128 and all(
        isinstance(x,str) and re.fullmatch(GID,x) for x in ids),'news_scope')
    scoped = service.handoff.intersection(ids) if selected else service.handoff.difference(ids)
    rev,cfg = store.settings()
    if not cfg['enabled'] or not scoped:
        return {}
    now = store.clock()
    with store.db:
        store.age_queue(now)
    # Older failed/unknown parts block only their own story. Do not starve a second group.
    rows = store.db.execute("""SELECT o.*, e.info,e.reason,e.observed,s.translated,s.published FROM outbox o
        JOIN events e ON e.id=o.ref JOIN stories s ON s.post=o.post
        JOIN subscriptions r ON r.gid=o.gid AND r.handle=e.handle AND r.kind=json_extract(e.info,'$.kind')
        WHERE o.status='pending' AND s.status='ready' AND s.published>? AND r.since<=e.observed
        AND (o.part=0 OR e.observed>?)
        AND NOT EXISTS (SELECT 1 FROM outbox p WHERE p.gid=o.gid AND p.post=o.post
            AND p.part<o.part AND p.status!='success')
        AND NOT EXISTS (SELECT 1 FROM outbox q WHERE q.gid=o.gid AND q.status='sending')
        ORDER BY o.ref,o.gid,o.part""",(now-TTL,now-604800))
    skipped = set()
    for row in rows:
        gid,part = row['gid'],row['part']
        if gid not in scoped or gid in skipped:
            continue
        skipped.add(gid)
        if not present(backend,gid):
            continue
        last = store.one("SELECT MAX(updated) FROM outbox WHERE gid=? AND status='success'",(gid,))[0]
        wait = 2 if part else cfg['interval']*(2 if now-row['published']>=21600 else 1)
        if last and now-last<wait:
            continue
        key = dict(gid=gid,post=row['post'],part=part,ref=row['ref'],rev=rev)
        if data.get('event')=='intent':
            if key!=data.get('key'):
                continue
            token = uuid.uuid4().hex
            with store.db:
                changed = store.db.execute("""UPDATE outbox SET status='sending',token=?,epoch=?,updated=?
                    WHERE gid=? AND post=? AND part=? AND status='pending'""",
                    (token,epoch,now,gid,row['post'],part))
                require(changed.rowcount==1,'news_changed',409)
            return dict(token=token)
        require(data.get('event')=='next','news_event')
        if not part:
            return dict(key=key,body=store.preview(row,cfg))
        url = json.loads(row['info'])['media'][part-1]
        return dict(key=key,url=url,kind=media_type(url))
    return {}
