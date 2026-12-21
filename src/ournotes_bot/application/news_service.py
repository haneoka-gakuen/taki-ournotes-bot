"""Personal-only news lifecycle. Idle until configured. No QQ credentials or legacy state."""
import asyncio
import logging
import os
import re
import sqlite3

from aiohttp import web

from ..domain.model_calls import ModelError
from ..sources.news_feed import timeline, FeedError
from .backend_protocol import require, ProtocolError
from .news_store import NewsStore
from .news_settings import GID, TTL
from .news_delivery import delivery
from .news_translation import month_cost

log = logging.getLogger(__name__)


class NewsService:
    def __init__(self,runtime,path):
        self.runtime = runtime
        self.path = path
        self._store = None
        self.tasks = []
        self.fetching = set()
        self.error = {}
        scope = os.getenv('TAKI_NEWS_HANDOFF_GROUPS','').split(',')
        self.handoff = set(scope) if len(scope)<=32 and all(re.fullmatch(GID,x) for x in scope) else set()

    @property
    def store(self):
        if self._store is None:
            b = self.runtime.backend
            self._store = NewsStore(self.path,b.instance_id+'\0'+b.app_id,handoff=self.handoff if b.notices else ())
        return self._store

    def active(self):
        b = self.runtime.backend
        return b.accepting() and not b.recovery_revoked and not b.closing

    def start(self):
        if self.path.exists():
            self.wake()

    def wake(self):
        if not self.tasks:
            self.tasks = [asyncio.create_task(self.loop(task),name='news-'+task.__name__)
                          for task in (self.fetch,self.second_fetch,self.translate,self.cleanup)]

    def cancel(self):
        for task in self.tasks:
            task.cancel()

    async def stop(self):
        self.cancel()
        await asyncio.gather(*self.tasks,return_exceptions=True)
        self.tasks.clear()
        if self._store:
            self._store.db.close()
            self._store = None

    async def loop(self, task):
        while True:
            try:
                if self.active():
                    await task()
                    self.error.pop(task.__name__,None)
            except Exception as exc:
                self.error[task.__name__] = type(exc).__name__
                log.warning('News task %s unavailable: %s',task.__name__,self.error)
                await asyncio.sleep(30)
            await asyncio.sleep(2 if task!=self.cleanup else 300)

    async def cleanup(self):
        self.store.clean()

    async def second_fetch(self):
        # A slow timeline must not block the remaining accounts.
        await asyncio.sleep(1)
        await self.fetch()

    async def fetch(self):
        store = self.store
        rev,cfg = store.settings()
        if not cfg['enabled']:
            return
        sources = {r['handle']:r for r in store.db.execute("SELECT * FROM sources WHERE due<=?",(store.clock(),))}
        ready = [a for a in cfg['accounts'] if a['enabled'] and a['handle'] in sources and a['handle'] not in self.fetching]
        if not ready:
            return
        account = min(ready,key=lambda a:sources[a['handle']]['due'])
        name = account['handle']
        state = sources[name]
        self.fetching.add(name)
        try:
            batch = await asyncio.wait_for(timeline(name,state['anchor']),60)
            if self.active() and rev==store.settings()[0]:
                store.ingest(account,batch)
        except Exception as exc:
            if rev!=store.settings()[0]:
                return
            error = exc.code if isinstance(exc,ProtocolError) else str(exc) if isinstance(exc,FeedError) else 'unavailable'
            now = store.clock()
            pause = min(3600,60*2**min(6,state['failures']))
            with store.db:
                store.db.execute("""UPDATE sources SET checked=?,due=?,failures=failures+1,error=?
                    WHERE handle=?""",(now,now+pause,error,name))

        finally:
            self.fetching.discard(name)

    async def translate(self):
        store = self.store
        _,cfg = store.settings()
        if not cfg['enabled'] or not cfg['monthly'] or not self.runtime.agent:
            return
        enabled = {a['handle']:a['types'] for a in cfg['accounts'] if a['enabled'] and a['translate']}
        now = store.clock()
        row = next((r for r in store.db.execute("""SELECT s.*,e.handle,json_extract(e.info,'$.kind') kind
            FROM stories s JOIN events e USING(post) WHERE e.reason='' AND s.due<=? AND s.published>?
            AND s.status IN ('pending','retry','budget') ORDER BY e.id""",(now,now-TTL))
            if r['kind'] in enabled.get(r['handle'],[])),None)
        if not row:
            return
        post = row['post']
        with store.db:
            store.db.execute("UPDATE stories SET status='translating' WHERE post=?",(post,))
        result, state, delay = None,'review',0
        tries = row['tries']
        try:
            result = await self.runtime.agent.translate_news(row['source_text'],cfg)
            state = 'ready'
        except ModelError as exc:
            if str(exc) in ('news_budget','primary_budget_exceeded','quota_exceeded','model_rate_limited'):
                state,delay = 'budget',300
        except (OSError,asyncio.TimeoutError):
            tries += 1
            state,delay = ('retry',600) if tries<3 else ('review',0)
        finally:
            with store.db:
                store.db.execute("""UPDATE stories SET translated=?,status=?,due=?,tries=?
                    WHERE post=? AND status='translating'""",(result,state,store.clock()+delay,tries,post))

    def snapshot(self,offset):
        value = self.store.status(offset)
        cfg = value['config']
        try:
            profile = (self.runtime.config if cfg['model']=='main' else self.runtime.fallback).snapshot().profile
            model = dict(name=profile.model,currency=profile.price.currency)
        except (ValueError,OSError):
            model = None
        costs = month_cost(self.runtime.usage,self.store.clock())
        return dict(**value,model=model,agent=bool(self.runtime.agent),error=bool(self.error),
                    costs={k:float(v/1000000) for k,v in costs.items()},
                    handoff=sorted(self.handoff) if self.runtime.backend.notices else [])

    def routes(self,read_json,respond):
        async def handle(request):
            data = await read_json(request)
            require(isinstance(data,dict),'news_input')
            try:
                if request.path=='/v1/news/delivery':
                    return respond(delivery(self,data))
                require(self.active(),'news_stopped',409)
                offset = data.get('offset',0)
                require(type(offset) is int and 0<=offset<=100000,'news_input')
                if 'change' in data:
                    require(self.runtime.backend.ledger.active(data.get('epoch','')),'news_gateway',409)
                    self.store.change(data['change'])
                    self.wake()
                return respond(self.snapshot(offset))
            except (sqlite3.Error,OSError):
                raise ProtocolError('news_unavailable',503) from None
        return [web.post('/v1/admin/news',handle),web.post('/v1/news/delivery',handle)]
