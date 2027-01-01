# L3: Receipt-bound scoped topics and immutable prepared display snapshots.
# Effects: Bounded volatile memory; lineage invalidation removes all derived anchors.
# confirm explicitly reports projection failure; no repository reads/rendering/platform IO.
from __future__ import annotations
import time
import json
from collections import OrderedDict
from dataclasses import dataclass, replace, asdict

from ..query.continuation import ContextKey, QueryContext
from ..domain.query_context import ReadOnlyContext


@dataclass(frozen=True)
class Anchor:
    key: ContextKey
    lineage: int
    context: object
    snapshot_id: str
    page: int
    expires: float
    delivery: str = ''
    order: tuple[str, int, int] | None = None


@dataclass(frozen=True)
class DisplaySnapshot:
    snapshot_id: str
    scope: tuple
    key: ContextKey
    lineage: int
    pages: tuple
    created: float
    expires: float
    layout_version: str = 'prepared-reply/1'
    chat: bool = False
    catalog_grant: tuple | None = None
    catalog_version: tuple | None = None
    ranking_owner: str | None = None
    chat_source: str | None = None

    @property
    def retained_bytes(self):
        return sum(len(p.image or b'') for p in self.pages) + self.text_bytes

    @property
    def text_bytes(self):
        return sum(len(p.text.encode()) + (len(json.dumps(asdict(p.context),ensure_ascii=False).encode())
                   if isinstance(p.context,ReadOnlyContext) else 0)
                   + len(json.dumps([asdict(lease) for lease in p.evidence],ensure_ascii=False).encode()) for p in self.pages)


class Conversations:
    def __init__(self, contexts, *, clock=time.monotonic, capacity=1024, byte_capacity=128_000_000, valid_evidence=lambda leases: not leases):
        self.contexts, self.clock = contexts, clock
        self.capacity, self.byte_capacity = capacity, byte_capacity
        self.snapshots = OrderedDict()
        self.anchors = OrderedDict()
        self.recent = OrderedDict()
        self.valid_evidence = valid_evidence

    @staticmethod
    def scope(request):
        return tuple(request.scope.values())

    def sweep(self):
        now = self.clock()
        self.contexts.sweep()
        for key, snap in list(self.snapshots.items()):
            if now >= snap.expires:
                self.snapshots.pop(key, None)
        for key, anchor in list(self.anchors.items()):
            if now >= anchor.expires or anchor.snapshot_id not in self.snapshots:
                self.anchors.pop(key, None)
        for key, anchor in list(self.recent.items()):
            if now >= anchor.expires or anchor.snapshot_id not in self.snapshots:
                self.recent.pop(key, None)

    def resolve(self, request, *, query_only=False):
        self.sweep()
        scope = self.scope(request)
        def visible(anchor):
            snapshot = self.snapshots[anchor.snapshot_id]
            return (snapshot.catalog_grant == request.catalog_grant
                    and (snapshot.ranking_owner is None or snapshot.ranking_owner == request.context_id))

        if request.reference is not None:
            anchor = self.anchors.get((scope, request.reference['message_id']))
            return anchor if anchor and visible(anchor) else None
        # A quote preview carries no verified display ID. An operation on
        # that quote must not silently switch to the group's recent list.
        if query_only and (getattr(request, 'quote_hint', None) or getattr(request, 'quoted_text', '')):
            return None
        choices = [a for (s, _), a in self.recent.items() if s == scope and visible(a)
                   and (not query_only or not self.snapshots[a.snapshot_id].chat
                        or isinstance(a.context, QueryContext))]
        if not query_only or len(choices) <= 1:
            return choices[0] if len(choices) == 1 else None
        # An older one-page notice has no selectable rows. Keep cursors,
        # competing lists and newer or unordered notices ambiguous.
        topics = [a for a in choices if not isinstance(a.context, ReadOnlyContext)
                  or len(self.snapshots[a.snapshot_id].pages) > 1]
        if len(topics) != 1:
            return None
        focus = topics[0]
        query = getattr(focus.context, 'query_context', focus.context)
        if not focus.order or not isinstance(query, QueryContext) or not query.visible_indices:
            return None
        epoch, source, sent = focus.order
        if all(a is focus or a.order and a.order[0] == epoch
               and a.order[1] < source and a.order[2] < sent for a in choices):
            return focus
        return None

    def revoke_catalog(self, scope):
        topics = {(s.key, s.lineage) for s in self.snapshots.values()
                  if s.scope == scope and s.catalog_grant is not None}
        for key, lineage in topics:
            self.invalidate(key, lineage)

    def clear_scope(self,scope):
        keys={snapshot.key for snapshot in self.snapshots.values() if snapshot.scope==scope}
        for key,snapshot in list(self.snapshots.items()):
            if snapshot.scope==scope:self.snapshots.pop(key,None)
        for mapping in (self.anchors,self.recent):
            for key in list(mapping):
                if key[0]==scope:mapping.pop(key,None)
        for key in keys:self.contexts.discard(key)

    def invalidate(self, key, lineage):
        """Revoke all pages/anchors of a topic; durable delivery facts live elsewhere."""
        self.contexts.invalidate(key, lineage)
        for identity, snapshot in list(self.snapshots.items()):
            if snapshot.key == key and snapshot.lineage == lineage:
                self.snapshots.pop(identity, None)
        for mapping in (self.anchors, self.recent):
            for identity, anchor in list(mapping.items()):
                if anchor.key == key and anchor.lineage == lineage:
                    mapping.pop(identity, None)

    def revoke_messages(self, scope, removed):
        """Retire dependent selections even after the original chat anchor was evicted."""
        topics = {(s.key, s.lineage) for s in self.snapshots.values()
                  if s.scope == scope and s.chat_source in removed}
        for key, lineage in topics:
            self.invalidate(key, lineage)

    def revoke_delivery(self, delivery):
        """A later denial can arrive after the delivery worker was removed."""
        snapshot = self.snapshots.get(delivery)
        if snapshot is not None:
            self.invalidate(snapshot.key, snapshot.lineage)
        else:
            # Pagination reuses the original snapshot under another delivery ID.
            for anchor in tuple(self.anchors.values()):
                if anchor.delivery == delivery:
                    self.invalidate(anchor.key, anchor.lineage)

    def supersede_lists(self, work, pending):
        """Only promote when source order and first send grants agree."""
        request = work.request
        scope = self.scope(request)
        order = getattr(work, 'send_order', None)
        chat = getattr(work, 'chat', False)
        previous_source, previous_sent = getattr(work, 'prior_lists', (0, 0))
        competing = []
        for key, anchor in self.recent.items():
            if key[0] != scope:
                continue
            query = getattr(anchor.context, 'query_context', anchor.context)
            if not isinstance(query, QueryContext) or not (chat or query.origin == 'model'):
                continue
            if order and anchor.order and anchor.order[0] == order[0]:
                previous_source = max(previous_source, anchor.order[1])
                previous_sent = max(previous_sent, anchor.order[2])
                # A late middle receipt still retires older displays and
                # pending sends. Only a strictly newer focus is untouched.
                if order[1] < anchor.order[1] and order[2] < anchor.order[2]:
                    continue
            competing.append(key)

        if order is None:
            for key in competing:
                self.recent.pop(key)
            return not competing
        epoch, source, sent = order
        # Preserve the order on overlapping requests even if the newer
        # display is revoked, evicted, or only delivered as a caption.
        for other in pending:
            if (other is work or not other.active or not (chat or other.chat)
                    or other.request.gateway_epoch != epoch or other.request.scope != request.scope):
                continue
            before, grant = other.prior_lists
            other.prior_lists = max(before, source), max(grant, sent)
        for key in competing:
            self.recent.pop(key)
        # A tie or contradictory orders cannot authorize an implicit choice.
        return source > previous_source and sent > previous_sent

    def _page_turn(self, work):
        if work.anchor is None or work.operation is None or work.operation.kind != 'page':
            return False
        snapshot = self.snapshots.get(work.anchor.snapshot_id)
        # A single chat image has no next page. Its error reply gets its own
        # read-only snapshot, not an invalid index in the original display.
        return (not snapshot or not snapshot.chat_source
                or 0 <= work.anchor.page + work.operation.value < len(snapshot.pages))

    def capture(self, work, pages):
        self.sweep()
        if self._page_turn(work):
            return self.snapshots.get(work.anchor.snapshot_id)
        if work.lease is None:
            return None
        deadline = min([self.contexts.deadline(work.key),
                        *(p.evidence_deadline for p in pages if p.evidence_deadline is not None)])
        if deadline <= self.clock():
            return None
        parent = self.snapshots.get(work.anchor.snapshot_id) if work.anchor else None
        snapshot = DisplaySnapshot(work.delivery, self.scope(work.request), work.key,
                                   work.lease.generation if work.lineage is None else work.lineage,
                                   tuple(pages), self.clock(), deadline, chat=bool(getattr(work,'chat',False)),
                                   catalog_grant=work.request.catalog_grant, catalog_version=work.catalog_version,
                                   ranking_owner=work.ranking_owner, chat_source=parent.chat_source if parent else None)
        versions = {p.layout_version for p in pages if p.business_status!='processing_hint'}
        if len(versions) == 1:
            snapshot = replace(snapshot, layout_version=next(iter(versions)))
        if snapshot.retained_bytes > self.byte_capacity:
            return None
        self.snapshots[work.delivery] = snapshot
        scoped = [(key,s) for key,s in self.snapshots.items() if s.scope == snapshot.scope]
        # Dialogue text has a per-conversation budget. Captured business display
        # pages use the global snapshot byte budget, preserving complete lists.
        def dialogue_chars(items):
            return sum(len(p.context.text) if isinstance(p.context, ReadOnlyContext) else len(p.text)
                       for _,s in items for p in s.pages if s.chat or isinstance(p.context, ReadOnlyContext))
        while scoped and (len(scoped) > 20 or dialogue_chars(scoped) > 16000):
            key,_ = scoped.pop(0)
            self.snapshots.pop(key,None)
        while (len(self.snapshots) > self.capacity or
               sum(s.retained_bytes for s in self.snapshots.values()) > self.byte_capacity or
               sum(s.text_bytes for s in self.snapshots.values()) > 8*1024*1024):
            self.snapshots.popitem(last=False)
        self.sweep()
        return self.snapshots.get(work.delivery)

    def confirm(self, work, message_id, page, context, *, fallback_notice=False, implicit=True):
        self.sweep()
        is_page = self._page_turn(work)
        snapshot = self.snapshots.get(work.anchor.snapshot_id if is_page else work.delivery)
        if is_page:
            page = work.anchor.page + work.operation.value
        if snapshot is None or not 0 <= page < len(snapshot.pages):
            return False
        if not self.valid_evidence(snapshot.pages[page].evidence):
            return False
        if self.contexts.lineage(work.key) != snapshot.lineage:
            return False
        indices = snapshot.pages[page].visible_indices
        query = getattr(context, 'query_context', context)
        if snapshot.chat and indices and not isinstance(query, QueryContext):
            # The fallback delivered only the chat caption. Keep no image or row
            # metadata in the quotable snapshot.
            caption = replace(snapshot.pages[page], image=None, context=context, visible_indices=(), image_commands=())
            self.snapshots[snapshot.snapshot_id] = replace(
                snapshot, pages=(*snapshot.pages[:page], caption, *snapshot.pages[page + 1:]))
        if fallback_notice:
            # Only the short fallback notice was sent. /continue may deliver the
            # frozen text cursor; it grants neither row selection nor image paging.
            page = -1
        elif indices and isinstance(query, QueryContext):
            query = replace(query, visible=tuple(query.visible[i-1] for i in indices), visible_indices=indices)
            context = replace(context, query_context=query) if hasattr(context, 'query_context') else query
        elif isinstance(query, QueryContext) and len(query.visible) > 1:
            if query.selected is not None:
                query = replace(query, visible=(query.selected,), visible_indices=())
                context = replace(context, query_context=query) if hasattr(context, 'query_context') else query
            else:
                context = (replace(context, query_context=None) if hasattr(context, 'query_context')
                           else ReadOnlyContext(snapshot.pages[page].text, query.origin))
        order = getattr(work.anchor, 'order', None) if work.anchor else getattr(work, 'send_order', None)
        anchor = Anchor(work.key, snapshot.lineage, context, snapshot.snapshot_id, page, snapshot.expires, work.delivery, order)
        existing = self.anchors.get((snapshot.scope, message_id))
        if existing is not None and existing != anchor:
            # A conflicting receipt cannot silently redirect an already visible message.
            return False
        if snapshot.chat and indices and isinstance(query, QueryContext):
            # A queued detail can outlive either anchor index. Keep its
            # source on the display it actually used, through page turns.
            self.snapshots[snapshot.snapshot_id] = replace(snapshot, chat_source=message_id)
        self.anchors[(snapshot.scope, message_id)] = anchor
        # Help and explicit references are quotable without stealing focus.
        # A queued detail may finish after a different list superseded its topic.
        topic = (snapshot.scope, snapshot.key)
        previous = self.recent.get(topic)
        if (implicit and getattr(work.request, 'reference', None) is None
                and not (snapshot.chat_source and isinstance(context, ReadOnlyContext))
                and (work.anchor is None or previous and previous.lineage == snapshot.lineage)
                and (len(snapshot.pages) != 1 or not snapshot.pages[0].is_help)):
            if (snapshot.chat_source and isinstance(query, QueryContext) and query.selected is not None
                    and previous and previous.lineage == snapshot.lineage
                    and isinstance(previous.context, QueryContext) and previous.context.visible_indices):
                # A quote sees only the detail. Unquoted choices still use the
                # confirmed list's row numbers, with the latest selection.
                anchor = replace(anchor, context=replace(previous.context, selected=query.selected))
            self.recent[topic] = anchor
        scoped = [key for key in self.anchors if key[0] == snapshot.scope]
        for key in scoped[:-20]: self.anchors.pop(key,None)
        while len(self.anchors) > self.capacity:
            self.anchors.popitem(last=False)
        while len(self.recent) > self.capacity:
            self.recent.popitem(last=False)
        return True

    def page(self, anchor, offset):
        self.sweep()
        if anchor.page < 0:
            return None
        snapshot = self.snapshots.get(anchor.snapshot_id)
        index = anchor.page + offset
        if snapshot is None or not 0 <= index < len(snapshot.pages):
            return None
        if snapshot.pages[index].business_status=='processing_hint':
            return None
        return snapshot.pages[index]

    def clear(self):
        self.snapshots.clear()
        self.anchors.clear()
        self.recent.clear()

    def discard_unconfirmed(self, snapshot_id):
        if not any(a.snapshot_id == snapshot_id for a in self.anchors.values()):
            self.snapshots.pop(snapshot_id, None)
