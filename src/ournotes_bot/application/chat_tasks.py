# L3: Short-lived actor-local research plans and public group song references.
# Effects: Bounded memory only; delivery ACK publishes a plan, never source facts.
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass, field
import json
import time
import re
import unicodedata

from ..query.entity_lexicon import EntityRef, find_anchor, named_song_versions
from ..query.song_analysis_intent import Deck, SongAnalysis
from ..query.song_selection import SongSelection
from ..structured_query import QuerySpec, resolve_query
from .site_lookup import card_skill_fields


CHART_FIELDS = ('notes', 'level', 'play_level')
SKILL_FIELDS = ('skills', 'skill_mechanics', 'skill_localized')
FIELDS = ('summary', *SKILL_FIELDS, 'attributes', 'color', 'missions', *CHART_FIELDS, 'difficulties')
RESOURCES = {'song': 'songs', 'card': 'cards', 'support_card': 'support_cards'}
CATALOG_ENTITY_KINDS = frozenset({'song', 'card', 'support_card', 'gacha', 'event', 'character'})
_MAX_DISCOVERED_ENTITIES = 12
_MAX_READ_ITEMS = 16
_MAX_OPEN_GAPS = 6
_MAX_QUESTION_CHARS = 240
_MAX_GAP_CHARS = 120
_MAX_LABEL_CHARS = 80
_MAX_SESSION_CONTEXT_CHARS = 800
_SUPPORT_CUE = re.compile(r'SNAP|留影|快照|支援卡', re.I)
_MEMBER_CUE = re.compile(r'角色卡|成[员員]卡')


_JOIN = r'、|以及|(?<![涉以])及(?!时)|与|和(?!声)'
_NAMED_LIST = re.compile(r'(?<!日服)(?<!国际服)(?:' + _JOIN + ')')
_REGION = re.compile('日服|国际服')
_EXCHANGE_REGION = re.compile(r'^(日服|国际服)[:： ]*')
_PROPERTY = re.compile(
    r'(?:(?:领取|兑换|生效|参与|开放|获取|获得|使用|触发|归还|结算|发放|刷新|解锁|申请|完成)?'
    r'(?:规则|条件|方式|流程|地点|位置|时间|时限|日期|范围|数量|要求|限制|价格|消耗|效果|概率)'
    r'|(?:分数|次数|数量|得分|体力|等级)?(?:上限|下限|倍率|加成|数值)|有效期|名称|颜色)$')
_QUESTION_LIST = re.compile(
    r'[,，/;；]|还有|另外|顺便|同时|然后|或者|跟|'
    r'再(?=问|查)|(?:还|也)(?:想|请|要)(?=知道|看|查|问)|' + _NAMED_LIST.pattern)
_ASK_PREFIX = re.compile(
    r'^(?:请问|想问(?:一下)?|问一下|问(?=[\w·・ -]{2,32}(?:' + _JOIN + r')[\w·・ -]{2,32})|'
    r'请|帮我|告诉我|把|查(?:询|一下)?|核对|核实|确认|关于|说明|'
    r'知道|看看?|是不是有|是否有|分别(?=问|查|核|确认))+')


def _normalize_label(text):
    return unicodedata.normalize('NFKC', text).casefold().strip()


def _asked_items(phrase):
    for raw in _QUESTION_LIST.split(_ASK_PREFIX.sub('', phrase.strip())):
        item = _ASK_PREFIX.sub('', raw.strip())
        if item:
            yield item


def _focus_parts(label):
    # Keep the owner intact. Only a recognized property can imply a missing 的.
    label = _normalize_label(label)
    owner, sep, field = label.rpartition('的')
    if not sep and (suffix := _PROPERTY.search(label)) and suffix.start() >= 2:
        return label[:suffix.start()], suffix[0]
    return owner, field


def _requirement_preserves(old: dict, new: dict) -> bool:
    if _normalize_label(old.get('label', '')) != _normalize_label(new.get('label', '')):
        return False
    if not set(old.get('entity_refs', ())) <= set(new.get('entity_refs', ())):
        return False
    if not set(old.get('fields', ())) <= set(new.get('fields', ())):
        return False
    if old.get('knowledge') and not new.get('knowledge'):
        return False
    return old.get('difficulty', '') == new.get('difficulty', '')


def _merge_requirements(baseline, proposed):
    """Keep previous slots if a second set silently drops or weakens one.

    The protocol allows six entries, including entries with the same label.
    Match each new requirement once, so one binding cannot erase a second slot.
    """
    edges = [
        [j for j, cand in enumerate(proposed) if _requirement_preserves(req, cand)]
        for req in baseline
    ]
    matched_by = {}

    def assign(i, seen):
        for j in edges[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in matched_by or assign(matched_by[j], seen):
                matched_by[j] = i
                return True
        return False

    for i in range(len(baseline)):
        assign(i, set())
    if len(matched_by) == len(baseline):
        return proposed, False
    kept = list(baseline)
    for j, i in matched_by.items():
        kept[i] = proposed[j]
    return kept, True


def _compact_text(value, limit: int) -> str:
    text = ' '.join(str(value or '').split())
    return text[:limit] if len(text) > limit else text


@dataclass
class ResearchTask:
    goal: str = ''
    requirements: list = field(default_factory=list)
    entities: dict = field(default_factory=dict)
    targets: list = field(default_factory=list)
    readings: dict = field(default_factory=dict)
    # Chunk IDs actually present in this turn's model transcript. Each binding
    # in a requirement identifies the object the model says the passage supports.
    knowledge_chunks: set = field(default_factory=set)
    verified_knowledge: set = field(default_factory=set)
    plan_question: str = ''
    plan_server: str = ''
    turn_question: str = ''
    priority_only: bool = False
    turn_first: tuple = ()
    turn_planned: bool = False
    turn_cancelled: bool = False
    turn_evidence_rejected: bool = False
    turn_corrected: bool = False
    turn_knowledge_requested: bool = False
    source_messages: dict = field(default_factory=dict)
    updated: float = 0
    revision: int = 0
    delivery: str = ''
    transition: str = ''
    analysis: SongAnalysis | None = None
    selection: SongSelection | None = None
    selection_ack_ms: int = 0
    last_question: str = ''
    discovered_entities: dict[str, dict] = field(default_factory=dict)
    read_items: list[dict] = field(default_factory=list)
    open_gaps: list[str] = field(default_factory=list)
    input_limited: bool = False
    catalog_version: str = ''

    def has_findings(self) -> bool:
        return bool(self.discovered_entities or self.read_items or self.open_gaps)

    def record_entity(self, kind: str, ident, title: str, *, server: str = 'jp') -> str:
        ref = entity_ref(kind, ident)
        clean_title = _compact_text(title, _MAX_LABEL_CHARS)
        clean_server = _compact_text(server, 16)
        previous = self.entities.get(ref, {})
        if previous and previous.get('server') != clean_server:
            self.verified_knowledge = {row for row in self.verified_knowledge if row[1] != ref}
        self.discovered_entities.pop(ref, None)
        self.discovered_entities[ref] = dict(kind=kind, id=ident, title=clean_title, server=clean_server)
        while len(self.discovered_entities) > _MAX_DISCOVERED_ENTITIES:
            self.discovered_entities.pop(next(iter(self.discovered_entities)))
        if kind in RESOURCES:
            self.entities[ref] = {
                **previous,
                'ref': ref,
                'kind': kind,
                'id': ident,
                'server': clean_server,
                # Task identities use the exact catalogue title for later
                # lookups. Only the compact session summary is abbreviated.
                'name': title or previous.get('name', ''),
            }
        return ref

    def record_read(self, tool: str, ref: str, label: str = '', *, server: str = '') -> None:
        clean_tool = _compact_text(tool, 40)
        clean_ref = _compact_text(ref, 80)
        clean_label = _compact_text(label, _MAX_LABEL_CHARS)
        clean_server = _compact_text(server, 16)
        if not clean_tool and not clean_ref:
            return
        entry = dict(tool=clean_tool, ref=clean_ref, label=clean_label, server=clean_server)
        self.read_items = [
            item for item in self.read_items
            if item != entry and not (
                clean_label and not item.get('label')
                and item.get('tool') == clean_tool
                and item.get('ref') == clean_ref
                and item.get('server') == clean_server
            )
        ]
        self.read_items.append(entry)
        if len(self.read_items) > _MAX_READ_ITEMS:
            self.read_items = self.read_items[-_MAX_READ_ITEMS:]

    def record_gap(self, gap: str) -> None:
        text = _compact_text(gap, _MAX_GAP_CHARS)
        if not text:
            return
        self.open_gaps = [item for item in self.open_gaps if item != text]
        self.open_gaps.append(text)
        if len(self.open_gaps) > _MAX_OPEN_GAPS:
            self.open_gaps = self.open_gaps[-_MAX_OPEN_GAPS:]

    def clear_gaps(self) -> None:
        self.open_gaps.clear()

    def session_context(self) -> dict:
        if not self.has_findings():
            return {}
        payload = {}
        question = _compact_text(self.last_question, _MAX_QUESTION_CHARS)
        if question:
            payload['last_question'] = question
        if self.discovered_entities:
            payload['discovered_entities'] = {
                ref: dict(item) for ref, item in list(self.discovered_entities.items())[-_MAX_DISCOVERED_ENTITIES:]
            }
        if self.read_items:
            payload['read_items'] = [dict(item) for item in self.read_items[-_MAX_READ_ITEMS:]]
        if self.open_gaps:
            payload['open_gaps'] = [_compact_text(item, _MAX_GAP_CHARS) for item in self.open_gaps[-_MAX_OPEN_GAPS:]]

        def serialized_len() -> int:
            return len(json.dumps(payload, ensure_ascii=False))

        while serialized_len() >= _MAX_SESSION_CONTEXT_CHARS:
            if payload.get('read_items'):
                payload['read_items'].pop(0)
                if not payload['read_items']:
                    payload.pop('read_items', None)
            elif len(payload.get('discovered_entities', ())) > 2:
                entities = payload['discovered_entities']
                entities.pop(next(iter(entities)))
            elif len(payload.get('last_question', '')) > 80:
                payload['last_question'] = payload['last_question'][:80]
            elif len(payload.get('open_gaps', ())) > 2:
                payload['open_gaps'].pop(0)
            elif payload.get('discovered_entities'):
                entities = payload['discovered_entities']
                entities.pop(next(iter(entities)))
                if not entities:
                    payload.pop('discovered_entities', None)
            elif payload.get('open_gaps'):
                payload['open_gaps'].pop(0)
                if not payload['open_gaps']:
                    payload.pop('open_gaps', None)
            elif payload.get('last_question'):
                payload.pop('last_question', None)
            else:
                break
        return payload

    def focus_question(self, question):
        """Apply explicit scope changes to this turn's private copy of the plan."""
        if not self.plan_question or not all(row['knowledge'] for row in self.requirements):
            return '', False
        pending = len(self.requirements) > 1 and self.coverage()['status'] != 'completed'
        if pending and re.fullmatch(r'(?:请)?(?:先)?(?:别|不要)取消(?:任务)?[。！!]?', question.strip()):
            return self.plan_question, True
        order = re.fullmatch(r'((?:别|不要)取消(?:任务)?[，,。]?)?(?:请|麻烦)?(先|优先|只)(?:告诉我|说说?|讲讲?|查查?|回答|看看?|核对)'
                             r'(?:一下)?([\w ]{2,32}?)(?:吧)?(?:[，,](?:(?P<veto>(?:别|不要)取消(?:任务)?)|'
                             r'(?P<later>[\w ]{2,32}?)(?:等一?下|稍后|以后)(?:再说)?))?'
                             r'[。！!？?]?', question.strip())
        if not order:
            if question.startswith('只查') and '，' in question:
                return question[2:], False
            return '', False
        focus = _normalize_label(order[3])
        if not pending:
            known = [row['label'] for row in self.requirements if focus in
                     (_normalize_label(row['label']), _normalize_label(row['label'].rsplit('的', 1)[-1]))]
            if len(known) == 1 and known[0] in self.plan_question:
                return known[0], False
            return order[3], False
        owner, field = _focus_parts(focus)
        matches = []
        scoped = []
        query = re.sub(r'[\r\n]+', '，', self.plan_question)

        def owners(label):
            suffix = _PROPERTY.search(label)
            if not suffix:
                return (), ''
            names = _NAMED_LIST.split(label[:suffix.start()].removesuffix('的'))
            if len(set(names)) != len(names) or any(len(n) < 2 for n in names):
                return (), ''
            return names, suffix[0]

        # Expand only exact lists from the user's question. Rebuild this view
        # on every reorder, even after the original shared row has been split.
        subjects = {}
        for row in self.requirements:
            if not row['entity_refs']:
                names, prop = owners(row['label'])
                subjects.setdefault(prop, set()).update(names)
            elif _PROPERTY.fullmatch(row['label']):
                subjects.setdefault(row['label'], set()).update(
                    title for ref in row['entity_refs'] if (title := self.entities.get(ref, {}).get('name')))
        # Separate a request or server prefix only before an exact first
        # owner. Keep the server in this turn's view and the saved plan intact.
        join = _NAMED_LIST.search(query)
        if join and len(set(_REGION.findall(query))) <= 1:
            head = query[:join.start()]
            known = {n for names in subjects.values() for n in names}
            title = _ASK_PREFIX.sub('', head).lstrip()
            region = _EXCHANGE_REGION.match(title)
            if region:
                title = title[region.end():]
            if head not in known and title in known:
                query = (region[1] + '，' if region else '') + title + query[join.start():]
        for prop, names in subjects.items():
            if not 2 <= len(names) <= 6:
                continue
            name = '(?:' + '|'.join(map(re.escape, sorted(names))) + ')'
            group = name + '(?:(?:' + _NAMED_LIST.pattern + ')' + name + ')+'
            query = re.sub(r'(^|[,，;；、])(' + group + ')的?(?:各自|分别)?' + prop + r'(?=$|[,，;；、。？！?!]|' + _JOIN + ')',
                           lambda m: m[1] + '、'.join(n + '的' + prop for n in _NAMED_LIST.split(m[2])), query)
        asked = {_focus_parts(term) for term in _asked_items(query.rstrip('。？！?!'))}

        def by_owner(row):
            # Split a shared property only if the question identifies every owner.
            # These rows describe the next turn. Never copy another owner's links.
            refs = row['entity_refs']
            label = row['label']
            if not refs:
                names, prop = owners(label)
                if len(names) < 2 or not all((_normalize_label(n), prop) in asked for n in names):
                    return [row]
                return [dict(row, label=n + '的' + prop, evidence=[]) for n in names]
            if not _PROPERTY.fullmatch(label):
                return [row]
            bound = []
            for ref in refs:
                entity = self.entities.get(ref, {})
                title = entity.get('name')
                if not title or title not in self.plan_question:
                    return [row]
                name = title + '的' + label
                if name not in self.plan_question and title + label in self.plan_question:
                    name = title + label
                if (_normalize_label(title), label) not in asked:
                    return [row]
                item = dict(row, label=name, entity_refs=[ref])
                item.pop('evidence', None)
                bound.append(item)
            return bound

        for row in (item for req in self.requirements for item in by_owner(req)):
            scoped.append(row)
            subject, name = _focus_parts(row['label'])
            shorthand = (not owner and len(field) == 2 and field.endswith('法')
                         and name.startswith(field[0]) and (order[1] or order['veto'] or
                             len(name) >= 4 and _PROPERTY.fullmatch(name)))
            if focus == subject or (not owner or owner == subject) and (field == name or shorthand):
                matches.append(row)
        if matches:
            if len(scoped) > 6:
                # Keep the unsplit plan instead of discarding pending owners.
                return self.plan_question, True
            later = order['later']
            if later and later not in ('其他', '其余', '剩下的'):
                # Accept a whole deferred owner only outside the selected rows.
                selected = {_focus_parts(r['label'])[0] for r in matches}
                remaining = {_focus_parts(r['label']) for r in scoped if r not in matches}
                others = {subject for subject, _ in remaining if subject} - selected
                implicit = later == '另一张' and len(others) == len(selected) == 1 and '' not in selected
                deferred = _normalize_label(later)
                if (not implicit and deferred not in others and deferred.removesuffix('的') not in others
                        and _focus_parts(later) not in remaining):
                    return '', False
            if order[2] == '只' and not later:
                self.requirements = matches
                refs = {ref for item in matches for ref in item['entity_refs']}
                if refs:
                    self.targets = [ref for ref in self.targets if ref in refs]
            else:
                self.requirements = scoped
                self.turn_first = tuple(row['label'] for row in matches)
            return query, True
        return order[3], False

    def set_requirements(self, goal, targets, proposed, proofs, *, question='', server=''):
        narrowed = False
        if self.priority_only:
            # Ordering and explicit reductions cannot introduce extra slots or
            # move a reading onto a different owner of the same field.
            accepted = []
            for item in proposed:
                owner, field = _focus_parts(item['label'])
                matches = []
                for old in self.requirements:
                    subject, name = _focus_parts(old['label'])
                    if ((not owner or owner == subject) and field == name
                            and set(old['entity_refs']) == set(item['entity_refs'])):
                        matches.append(old['label'])
                if len(set(matches)) == 1:
                    accepted.append(dict(item, label=matches[0]))
            # A different owner's evidence alone cannot answer a named priority.
            if self.turn_first and not any(item['label'] in self.turn_first for item in accepted):
                accepted = []
            proposed = accepted
            targets = self.targets
        if not self.turn_planned and not self.priority_only:
            self.plan_question = question if len(question) <= _MAX_QUESTION_CHARS else ''
            self.plan_server = ''
        if server and not self.priority_only:
            self.plan_server = server
        if self.turn_planned or self.priority_only:
            proposed, narrowed = _merge_requirements(self.requirements, proposed)
            narrowed = narrowed or not set(self.targets).issubset(targets)
            # Dropping an explicit link is different from never naming one.
            def links(items):
                return {(_normalize_label(item['label']), row['entity_ref'], row['chunk_id'])
                        for item in items for row in item.get('evidence', ())}
            if narrowed or links(self.requirements) - links(proposed):
                self.turn_evidence_rejected = True
        if not narrowed:
            self.goal, self.targets = goal, targets
        self.turn_planned = True
        self.requirements = proposed
        self.verified_knowledge = set(self._verified_links(proofs, server))
        return narrowed

    def refresh_knowledge(self, proofs, *, server=''):
        """Refresh visibility without granting new bindings."""
        self.knowledge_chunks = {chunk.chunk_id for proof in proofs for chunk in proof.chunks}
        if self.verified_knowledge:
            self.verified_knowledge = set(self._verified_links(proofs, server, existing=self.verified_knowledge))

    def _verified_links(self, proofs, server='', *, existing=None):
        """Only bind visible, approved chunks to declared slots in the current scope."""
        if self.input_limited or self.turn_evidence_rejected or not proofs:
            return
        chunk_servers = {chunk.chunk_id: proof.scope.server for proof in proofs for chunk in proof.chunks}
        for index, item in enumerate(self.requirements):
            if not item.get('knowledge'):
                continue
            allowed_refs = set(item['entity_refs']) or {''}
            for binding in item.get('evidence', ()):
                cid, ref = binding['chunk_id'], binding['entity_ref']
                if existing is not None and (index, ref, cid) not in existing:
                    continue
                if cid not in self.knowledge_chunks or cid not in chunk_servers or ref not in allowed_refs:
                    continue
                if server in ('jp', 'intl') and chunk_servers[cid] not in (server, 'common'):
                    continue
                if ref:
                    if ref not in self.entities:
                        continue
                    ent_server = self.entities[ref].get('server', '')
                    if server in ('jp', 'intl') and ent_server in ('jp', 'intl') and ent_server != server:
                        continue
                yield index, ref, cid

    def evidence_fields(self):
        if not self.goal:
            return {'task_status': 'no_task'}
        coverage = self.coverage()
        return {'task_status': coverage['status'],
                'task_missing': sum(not row['complete'] for row in coverage['items'])}

    def coverage(self):
        rows = []
        for index, item in enumerate(self.requirements):
            missing = [f'{ref}/{name}' for ref in item['entity_refs'] for name in item['fields']
                       if name not in self.readings.get(ref, ()) and
                       (not item.get('difficulty') or f"{name}:{item['difficulty']}" not in self.readings.get(ref, ()))]
            if item['fields'] and not item['entity_refs']: missing.append('entity')
            if item['knowledge']:
                supported = {binding['entity_ref'] for binding in item.get('evidence', ())
                             if binding['chunk_id'] in self.knowledge_chunks and
                             (index, binding['entity_ref'], binding['chunk_id']) in self.verified_knowledge}
                for ref in item['entity_refs'] or ['']:
                    if ref not in supported:
                        missing.append(f'{ref}/knowledge' if ref else 'knowledge')
            rows.append(dict(label=item['label'], complete=not missing, missing=missing))
        status = ('completed' if self.analysis or rows and all(row['complete'] for row in rows) else
                  'partial' if self.readings or self.knowledge_chunks else 'waiting')
        if self.input_limited and status == 'completed':
            status = 'partial'
        return dict(status=status, items=rows)

    def context(self):
        return dict(goal=self.goal, requirements=self.requirements, entities=list(self.entities.values()),
                    targets=[self.entities[ref] for ref in self.targets],
                    coverage=self.coverage(), note='上轮任务记录；对象身份可续用，字段事实本轮重新读取，当前用户修改优先。')


def strip_evidence_marker(text: str) -> str:
    """Discard legacy receipts, including an incomplete suffix from a truncated reply."""
    return re.sub(r'\[?TAKI_EVIDENCE(?:[ \t]*:[^\]\r\n]*)?\]?', '', text, flags=re.I).strip()


def evaluate_knowledge_task(task: ResearchTask, visible_knowledge, text: str) -> tuple[str, dict, bool]:
    """Report binding coverage separately from the model's explanation."""
    knowledge_rows = [(i, row) for i, row in enumerate(task.requirements) if row['knowledge']]
    total = sum(len(row['entity_refs']) or 1 for _, row in knowledge_rows)
    supported = {(i, ref) for i, ref, cid in task.verified_knowledge if cid in task.knowledge_chunks}
    confirmed = sum((i, ref) in supported for i, row in knowledge_rows for ref in row['entity_refs'] or [''])
    clean_text = strip_evidence_marker(text)
    if task.turn_evidence_rejected or task.input_limited or not (confirmed or visible_knowledge) or not clean_text:
        return '没查到能确认的资料。', dict(reply_total=total, reply_confirmed=0, reply_source='unverified'), True
    if not confirmed:
        # A visible passage may inform a reply without completing a task slot.
        return clean_text, {}, False
    source = 'model' if confirmed == total else 'local'
    return clean_text, dict(reply_total=total, reply_confirmed=confirmed, reply_source=source), False


@dataclass(frozen=True)
class GroupAnalysis:
    """Only the scope and displayed order of an acknowledged public comparison."""
    source_id: str
    delivery: str
    speaker: str
    updated: float
    analysis: SongAnalysis
    sources: tuple[str, ...]


class TaskContexts:
    def __init__(self, *, clock=time.monotonic, window=900, capacity=1024):
        self.clock, self.window, self.capacity = clock, window, capacity
        self.tasks = OrderedDict()
        self.paused = {}
        self.topic_cutoffs = {}
        self.generations = OrderedDict()
        self.group_analyses = OrderedDict()

    @staticmethod
    def key(request):
        return tuple(request.scope.values()), request.user_id

    def sweep(self):
        now = self.clock()
        for key, ref in list(self.group_analyses.items()):
            if now - ref.updated >= min(300, self.window):
                self.group_analyses.pop(key, None)
        for tasks in (self.tasks, self.paused):
            for key, task in list(tasks.items()):
                if now - task.updated >= self.window: tasks.pop(key, None)
        for key, (_, _, updated) in list(self.topic_cutoffs.items()):
            if now - updated >= self.window: self.topic_cutoffs.pop(key, None)

    def knowledge_plan(self, request, valid_source, *, include_paused=False):
        """Look up a single acknowledged plan owned by this speaker."""
        self.sweep()
        key = self.key(request)
        plan = self.tasks.get(key)
        if include_paused and key in self.paused:
            if plan:
                return None
            plan = self.paused[key]
        if (plan and plan.goal and plan.requirements and all(row['knowledge'] for row in plan.requirements)
                and all(valid_source(mid, stamp) for mid, stamp in plan.source_messages.items())):
            return plan
        return None

    def topic_cutoff(self, request, valid_source, transition):
        if transition == 'switch': return request.message_id, request.timestamp_ms
        if transition == 'resume': return None
        key = self.key(request)
        cutoff = self.topic_cutoffs.get(key)
        if cutoff is None: return None
        mid, stamp, updated = cutoff
        if self.clock() - updated >= self.window or not valid_source(mid, stamp):
            self.topic_cutoffs.pop(key, None)
            return None
        return mid, stamp

    def last_analysis(self, request, valid_source):
        task = self.tasks.get(self.key(request))
        if (task and task.analysis and self.clock() - task.updated < self.window
                and len(task.source_messages) < 40
                and all(valid_source(mid, stamp) for mid, stamp in task.source_messages.items())):
            return task.analysis

    def song_selection(self, request, rows, preview, valid_source, *, share=False):
        """Only an acknowledged, visible answer and its actual user can anchor a scope."""
        current = request.message_id
        reference = request.reference and request.reference['message_id']
        # Persisted ACK timestamps are nudged past all sources when timestamps tie.
        # Use actual receipt time below, not that derived ordering timestamp.
        earlier = [r for r in rows if r['message_id'] != current]
        if not earlier:
            return None
        by_id = {r['message_id']: r for r in earlier}
        scope_key = self.key(request)
        if reference:
            answer = by_id.get(reference)
        elif share:
            # Commit order is the order of receipts, including when the wall
            # clock is tied. Never search past a different most recent topic.
            latest = next((task for key, task in reversed(self.tasks.items())
                           if key[0] == scope_key[0] and task.delivery in by_id), None)
            answer = by_id.get(latest.delivery) if latest else None
            if earlier[-1]['role'] != 'assistant' or not any(
                    task.delivery == earlier[-1]['message_id'] and key[0] == scope_key[0]
                    for key, task in self.tasks.items()):
                return None
        else:
            # Another speaker can receive a reply while this player is typing.
            # The player's own delivered clarification retains its exact identity.
            own = self.tasks.get(scope_key)
            answer = by_id.get(own.delivery) if own and own.selection else None
        if not answer or answer['role'] != 'assistant' or (not reference and preview and
                preview.strip() != answer['text'].strip()):
            return None
        user = by_id.get(answer.get('reply_to'))
        if not user or user['role'] != 'user':
            return None
        key = (scope_key[0], user['speaker_id'])
        task = self.tasks.get(key)
        if (not task or not task.selection or task.delivery != answer['message_id']
                or not 0 < task.selection_ack_ms <= request.timestamp_ms
                or user['message_id'] not in task.source_messages
                or self.clock() - task.updated >= self.window or len(task.source_messages) >= 40
                or not all(valid_source(mid, stamp) for mid, stamp in task.source_messages.items())
                or not valid_source(answer['message_id'], answer['timestamp_ms'])):
            return None
        return task, answer, user['speaker_id'] != request.user_id

    def close_group_analysis(self, request):
        self.group_analyses.pop(self.key(request)[0], None)

    def group_analysis(self, request):
        if request.kind == 'group':
            ref = self.group_analyses.get(self.key(request)[0])
            # A stand-alone song can be someone's personal drill. Only an
            # explicit comparison/ranking can be continued by another speaker.
            if (ref and self.clock() - ref.updated < min(300, self.window)
                    and (ref.speaker == request.user_id or len(ref.analysis.titles) != 1)):
                return ref

    def delivered_analysis(self, request, delivery, analysis, previous=None):
        if request.kind != 'group':
            return
        scope = self.key(request)[0]
        self.group_analyses.pop(scope, None)
        if not analysis or analysis.deck != Deck() or not analysis.picks:
            return
        sources = previous.sources if previous else ()
        if len(sources) >= 40:
            return
        self.group_analyses[scope] = GroupAnalysis(
            request.message_id, delivery, request.user_id, self.clock(), analysis,
            (*sources, request.message_id, delivery))
        while len(self.group_analyses) > self.capacity:
            self.group_analyses.popitem(last=False)

    def begin(self, request, valid_source, *, inherit=True, transition='', catalog_version='', question=''):
        self.sweep()
        key = self.key(request)
        source = self.paused if transition == 'resume' and key in self.paused else self.tasks
        previous = source.get(key) if inherit and transition != 'switch' else None
        # ChatStore.read accepts 48 sources. Start a fresh plan after a long
        # exchange instead of silently dropping the provenance of old choices.
        if previous and len(previous.source_messages) >= 40:
            source.pop(key, None); previous = None
        if previous and not all(valid_source(mid, stamp) for mid, stamp in previous.source_messages.items()):
            source.pop(key, None); previous = None
        generation = self.generations.get(key, 0) + 1
        self.generations[key] = generation
        self.generations.move_to_end(key)
        while len(self.generations) > self.capacity:
            old, _ = self.generations.popitem(last=False)
            self.tasks.pop(old, None); self.paused.pop(old, None)
            self.topic_cutoffs.pop(old, None)
        task = deepcopy(previous) if previous else ResearchTask()
        task.turn_first = ()
        if previous and transition == 'resume':
            question = _RESUME_PREFIX.sub('', _transition_text(question))
        task.turn_question, task.priority_only = (task.focus_question(question)
                                                  if previous and question else ('', False))
        task.selection = None
        task.revision = generation
        task.transition = transition
        task.readings = {}; task.knowledge_chunks.clear()
        task.verified_knowledge.clear()
        task.turn_planned = task.turn_cancelled = task.turn_evidence_rejected = False
        task.turn_knowledge_requested = False
        task.turn_corrected = False
        task.input_limited = False
        for item in task.requirements:
            item.pop('evidence', None)
        if transition == 'switch':
            task.last_question = ''
            task.discovered_entities.clear()
            task.read_items.clear()
            task.open_gaps.clear()
        if catalog_version:
            if task.catalog_version != catalog_version:
                stale_refs = {
                    ref for ref, item in task.discovered_entities.items()
                    if item.get('kind') in CATALOG_ENTITY_KINDS
                }
                for ref in stale_refs:
                    task.discovered_entities.pop(ref, None)
                if stale_refs:
                    pinned = set(task.targets) | {
                        ref for item in task.requirements for ref in item.get('entity_refs', ())
                    }
                    for ref in stale_refs - pinned:
                        task.entities.pop(ref, None)
                catalog_tools = frozenset(('site_search', 'site_read', 'read_entity_fields', 'catalog_info'))
                task.read_items = [
                    item for item in task.read_items
                    if item.get('ref') not in stale_refs and item.get('tool') not in catalog_tools
                ]
            task.catalog_version = catalog_version
        task.source_messages[request.message_id] = request.timestamp_ms
        return task

    def commit(self, request, task, delivery):
        key = self.key(request)
        if task.turn_cancelled or self.generations.get(key) != task.revision: return False
        now = self.clock()
        if task.transition == 'switch':
            self.topic_cutoffs[key] = (request.message_id, request.timestamp_ms, now)
            previous = self.tasks.pop(key, None)
            if previous: self.paused[key] = previous
        elif task.transition == 'resume':
            self.topic_cutoffs.pop(key, None)
        elif key in self.topic_cutoffs:
            mid, stamp, updated = self.topic_cutoffs[key]
            if now - updated < self.window: self.topic_cutoffs[key] = (mid, stamp, now)
            else: self.topic_cutoffs.pop(key, None)
        if not task.goal and not task.analysis and not task.selection and not task.has_findings():
            previous = self.tasks.get(key)
            if previous and (previous.analysis or previous.selection or (
                    not previous.goal and previous.source_messages.keys() <= task.source_messages.keys())):
                self.tasks.pop(key, None)
            return False
        if task.transition == 'resume': self.paused.pop(key, None)
        saved = deepcopy(task)
        saved.last_question = _compact_text(saved.last_question, _MAX_QUESTION_CHARS)
        discovered_refs = list(saved.discovered_entities)[-_MAX_DISCOVERED_ENTITIES:]
        saved.discovered_entities = {ref: saved.discovered_entities[ref] for ref in discovered_refs}
        saved.read_items = saved.read_items[-_MAX_READ_ITEMS:]
        saved.open_gaps = saved.open_gaps[-_MAX_OPEN_GAPS:]
        retained = (
            set(saved.targets)
            | {ref for item in saved.requirements for ref in item['entity_refs']}
            | set(saved.discovered_entities)
        )
        saved.entities = {ref: identity for ref, identity in saved.entities.items() if ref in retained}
        saved.readings = {ref: values for ref, values in saved.readings.items() if ref in retained}
        saved.updated = now; saved.delivery = delivery
        self.tasks[key] = saved; self.tasks.move_to_end(key)
        while len(self.tasks) > self.capacity: self.tasks.popitem(last=False)
        return True

    def clear(self, scope, user_id=None, *, clear_topic=True):
        scope = tuple(scope.values()) if isinstance(scope, dict) else scope
        ref = self.group_analyses.get(scope)
        if ref is not None and (user_id is None or ref.speaker == user_id):
            self.group_analyses.pop(scope, None)
        for key in list(self.generations):
            if key[0] == scope and (user_id is None or key[1] == user_id):
                self.generations[key] += 1
                self.tasks.pop(key, None); self.paused.pop(key, None)
                if clear_topic: self.topic_cutoffs.pop(key, None)

    def status(self, scope):
        self.sweep()
        scope = tuple(scope.values()) if isinstance(scope, dict) else scope
        statuses = [task.coverage()['status'] for key, task in self.tasks.items()
                    if key[0] == scope and (task.goal or task.analysis)]
        return dict(active_tasks=len(statuses), waiting_tasks=statuses.count('waiting'),
                    partial_tasks=statuses.count('partial'), completed_tasks=statuses.count('completed'),
                    window_seconds=self.window)


_RESUME_PREFIX = re.compile(r'^(?:我们)?(?:先)?(?:回到|接着聊)(?:刚才|上一个|之前)(?:的)?(?:话题|问题)[\s，,、：:。]*')


def _transition_text(question):
    return re.sub(r'^(?:taki(?![a-z0-9_])|立希)[\s，,、：:]*', '', question.strip(), flags=re.I)


def task_transition(question):
    text = _transition_text(question)
    if re.match(r'^(?:我们)?(?:先|来)?(?:换(?:一个|个)?(?:话题|问题)|聊点别的)', text):
        return 'switch'
    if _RESUME_PREFIX.match(text):
        return 'resume'
    return ''


def entity_ref(kind, ident):
    return f'{kind}:{ident}'


def explicit_entities(repository, text):
    """Reuse the query lexicon for identities literally named in this request."""
    identities = {}
    support = bool(_SUPPORT_CUE.search(text))
    member = bool(_MEMBER_CUE.search(text))
    default_intents = (('song', 'card', 'support_card') if support and member
                       else ('song', 'support_card') if support else ('song', 'card'))
    # Keep punctuation and conjunctions inside a quoted title. Independent
    # clauses can each contain an exact match, even for a one-character song.
    boundary = r'(?:[和与與跟、，,。？?；;\n]|比[较較]|[对對]比|[换換]成|改成|\bvs\.?\b)(?![^《》\n]{0,96}》)'
    song_clauses = []
    card_kind = rf'(?:{_MEMBER_CUE.pattern}|卡牌|card|(?:{_SUPPORT_CUE.pattern})卡?)'
    paired = re.sub(
        rf'(({card_kind})\s*#?\d+)\s*(?:[和与與跟、]|vs\.?)\s*(#?\d+)(?:\s*[号號]\s*({card_kind}))?'
        r'(?![^《》\n]{0,96}》)',
        lambda m: m[1] + '和' + (m[4] or m[2]) + m[3], text, flags=re.I)
    for part in re.split(boundary, paired, maxsplit=24, flags=re.I)[:24]:
        if not part.strip(): continue
        if support and member:
            part_support = bool(_SUPPORT_CUE.search(part))
            part_member = bool(_MEMBER_CUE.search(part))
            part_intents = (('song', 'support_card') if part_support and not part_member
                            else ('song', 'card') if part_member and not part_support
                            else default_intents)
        else:
            part_intents = default_intents
        for intent in part_intents:
            anchor = find_anchor(intent, part, repository, explicit_card_ids=True)
            if intent == 'song':
                song_clauses.append((part, anchor.entity.value if anchor.entity and anchor.entity.kind == 'song' else None))
            if anchor.entity is None or anchor.entity.kind not in RESOURCES: continue
            kind, ident = anchor.entity.kind, anchor.entity.value
            row = next((row for row in getattr(repository, RESOURCES[kind]) if row.id == ident), None)
            if row is not None:
                ref = entity_ref(kind, ident)
                identities[ref] = dict(ref=ref, kind=kind, id=ident, name=row.title)
    song_ids = {row['id'] for row in identities.values() if row['kind']=='song'}
    versions = named_song_versions(text, repository, anchored_ids=song_ids, include_choices=True,
                                   song_clauses=song_clauses)
    if versions:
        # A separate clause may have identified a different song. Keep it.
        for song in versions:
            ref = entity_ref('song', song.id)
            identities[ref] = dict(ref=ref, kind='song', id=song.id, name=song.title, band=song.band)
    return identities if len(identities) <= 4 else {}


def read_entity_fields(repository, identity, fields, difficulty=''):
    """Use the deterministic query entry for an identity already issued by the host."""
    kind, ident = identity['kind'], identity['id']
    values = {}; incomplete = set()
    if kind in ('card', 'support_card'):
        result = resolve_query(QuerySpec(kind, EntityRef(kind, ident)), repository)
        rows = result.catalog.cards if result.catalog else result.cards or result.support_cards
        card = next((row for row in rows if row.id == ident), None)
        if card:
            summary = dict(id=ident, title=card.title, character=card.character, rarity=card.rarity)
            bands = card.catalog.get('bands')
            if bands:
                summary['bands'] = list(bands)
            elif getattr(card, 'band', ''):
                summary['bands'] = [card.band]
            if 'just_window_expand' in card.catalog and card.catalog['just_window_expand'] is not None:
                summary['just_window_expand'] = card.catalog['just_window_expand']
            values['summary'] = summary
            values['color'] = card.card_type
            if card.catalog.get('source') == 'haneoka' or any((card.performance, card.technic, card.visual)):
                scale = 100 if kind == 'support_card' else 1
                values['attributes'] = dict(performance=card.performance / scale, technic=card.technic / scale,
                    visual=card.visual / scale, unit='percent' if scale == 100 else 'points', state='满级基础值')
            source = repository.capture_catalog() if 'skill_mechanics' in fields else None
            values.update(card_skill_fields(card, source, card.catalog.get('server', 'jp'), fields, compact=True))
            if 'skill_localized' in fields and card.skills:
                levels = card.catalog.get('skill_levels') or []
                localized = []
                for index, skill in enumerate(card.skills):
                    entries = levels[index] if index < len(levels) else []
                    if skill.localized or any(isinstance(v, dict) and v for v in entries):
                        localized.append(dict(kind=skill.kind, name=skill.name, localized=skill.localized, levels=entries))
                if localized:
                    values['skill_localized'] = localized
                if len(localized) != len(card.skills):
                    incomplete.add('skill_localized')
            if not card.skills:
                values.pop('skills', None)
            if not card.catalog.get('skill_index_complete', card.catalog.get('detail_loaded', False)):
                incomplete.update(SKILL_FIELDS)
    else:
        for name in dict.fromkeys('level' if f == 'play_level' else f for f in fields):
            if name in SKILL_FIELDS or name == 'attributes': continue
            spec = QuerySpec('song', EntityRef('song', ident)) if name == 'summary' else QuerySpec(
                'chart', difficulty=difficulty, display_name=str(ident), field=name)
            result = resolve_query(spec, repository)
            if result.status != 'success': continue
            song = next((row for row in result.songs if row.id == ident), None)
            if song is None and result.chart: song = result.chart[0]
            if song is None: continue
            if name == 'summary': values[name] = dict(id=ident, title=song.title, band=song.band)
            elif name == 'notes':
                values[name] = {chart.difficulty: chart.notes for chart in result.chart[1] if chart.notes is not None}
                if len(values[name]) != len(result.chart[1]):
                    incomplete.add(name)
            elif name == 'level':
                if repository.metadata.get('data_source') != 'haneoka':
                    continue
                levels = {c.difficulty: c.level for c in result.chart[1] if type(c.level) is int and 0 < c.level < 100}
                if levels:
                    values['level'] = values['play_level'] = levels
                if len(levels) != len(result.chart[1]):
                    incomplete.update(('level', 'play_level'))
            elif name == 'difficulties': values[name] = [chart.difficulty for chart in song.charts]
            elif song.traits: values[name] = getattr(song.traits, name)
    selected = {name: values[name] for name in fields if name in values}
    if 'skills' in selected:
        selected.update({name: values[name] for name in ('skills_complete', 'skill_levels') if name in values})
    missing = [name for name in fields if name not in selected or name in incomplete]
    result = dict(entity_ref=entity_ref(kind, ident), fields=selected, missing_fields=missing,
                  difficulty=difficulty,status='ok' if not missing else 'partial' if selected else 'not_available')
    if 'level' in selected and 'play_level' not in fields:
        result['play_level'] = values['level']
    return result
