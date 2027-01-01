# L3: Manual read-only tools; host-only read identities extend grounding, never conditions.
# Closed model schemas and grounding failures use finite reason codes.
# Effects: Existing deterministic query/command paths only; no model or platform IO.
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import re
import unicodedata

from ..data import SongRepository, normalize
from ..domain.model_calls import ModelError, require
from ..domain.meta_query import MetaError, MetaQuerySpec
from ..domain.knowledge import KnowledgeScope
from ..domain.regions import CURRENT_REGION, REGION_ALIASES, REGION_TERMS, REGIONS, Region
from ..sources.json_validation import decode_json
from ..structured_query import QuerySpec, QueryResult, answer_for, resolve_query
from ..commands import PAGE_SIZE, page_slice, resolve_command, handle_command
from ..query.song_metrics import parse_meta_question, execute_many
from ..query.field_query import parse_field_question
from ..query.song_conditions import extract_song_conditions
from ..query.event_cutoff_query import parse_natural_cutoff
from .chat_catalog_arguments import CARD_FILTER_KEYS
from .chat_catalog_evidence import calendar_command
from .chat_tool_validation import (
    AMBIGUOUS_ENTITY, CAPABILITIES, UNKNOWN_ENTITY, EntityEvidence, OutcomeCode, validate_arguments,
    obj, enum, string, array, PARAMETERS, canonicalize_codes, check_schema,
)
from .replies import PreparedReply, regional_view
from .site_lookup import SKILL_VIEWS, check_catalog_edition


METRIC_FIELDS=('song_id','band_ids','duration_seconds','level','notes','nps','bpm_first','bpm_min','bpm_max')
META_SCHEMA=obj({
    'resource_server':enum(('jp','intl')),
    'difficulty':{'type':['string','null'],'enum':['easy','normal','hard','expert',None]},
    'band_ids':array({'type':'integer','minimum':1},5),
    'filters':array(obj({'field':enum(METRIC_FIELDS),'op':enum(('eq','in','gte','lte')),
                        'value':{'anyOf':[{'type':'number'},{'type':'string'},array({'type':['integer','string']},100)]}},('field','op','value')),8),
    'order_by':array(obj({'field':enum((*METRIC_FIELDS, 'max_level')),'direction':enum(('asc','desc'))},('field','direction')),3),
    'limit':{'type':'integer','minimum':1,'maximum':50},
})


def _wire_schema(node):
    """Leave validation limits in the host schema used by validate_call."""
    if isinstance(node, list):
        return [_wire_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    wire = {}
    for key, value in node.items():
        if key in ('additionalProperties', 'maxLength', 'maxItems', 'minItems', 'minimum', 'maximum'):
            continue
        if key == 'required' and value == []:
            continue
        if key == 'properties':
            wire[key] = {name: _wire_schema(prop) for name, prop in value.items()}
        else:
            wire[key] = _wire_schema(value)
    return wire


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict
    kind: str
    servers: tuple = ('jp',)

    def wire(self):
        return {'type':'function','function':{'name':self.name,'description':self.description,
                                             'parameters':_wire_schema(self.schema)}}


TOOLS={}
for capability in CAPABILITIES.values():
    name=capability.id.replace('.','_')
    TOOLS[name]=Tool(name,capability.description,obj(capability.parameters),capability.id,('jp','intl'))
TOOLS.update({
    'site_search':Tool('site_search',
        '查 Haneoka 目录（日服 jp，港澳台、韩、英服 intl），cards/support_cards 按 card_filters 先筛后翻页。gachas/events 支持“当前”“最近”。公告仅日服与国际服，默认正文，索引用 index。',
        obj({'resource':enum(('songs','cards','support_cards','characters','events','gachas','notices')),
             'server':enum(('jp','intl')),'query':string(80),'page':{'type':'integer','minimum':1,'maximum':10},
             'card_filters':obj({key:PARAMETERS[key] for key in CARD_FILTER_KEYS}),
             'notice_view':enum(('body','index'))},
            ('resource','server','query')),'site'),
    'site_read':Tool('site_read','读本轮 handle。卡牌 skill_view 选 text 各级说明、mechanics 触发条件、none 不读技能，默认 all。卡池含概率/点数/SP，长公告用 offset。',
        obj({'handle':string(20),'offset':{'type':'integer','minimum':0,'maximum':100000},
             'skill_view':enum(SKILL_VIEWS)},('handle',)),'site'),
    'song_metrics':Tool('song_metrics','全库乐曲指标筛选/排序。',
                       obj({'queries':{**array(META_SCHEMA,4),'minItems':1}},('queries',)),'meta',('jp','intl')),
    'field_query':Tool('field_query','查询原句明确要求的单个歌曲、卡或角色字段；字段由程序解析。',obj({}),'field'),
    'event_cutoff':Tool('event_cutoff','查询原句中的活动挑战歌曲榜线观测及历史；不预测、不宣称终榜。',obj({}),'cutoff',('jp','tw','kr','en')),
    'catalog_info':Tool('catalog_info','只读人物、活动、卡池、帮助或数据状态。query必须取自原句，活动/卡池可用当前、最近、历史、列表。',
        obj({'kind':enum(('character','event','gacha','help','status')),'query':string(80)},('kind','query')),'info'),
    'knowledge_search':Tool('knowledge_search','查已审核 ON 规则。query 留对象与赛季；未指定服 jp，跨服对照 common；追问可用 followup=true。',
        obj({'server':enum(('jp','intl','common')),'version':{'type':['string','null'],'maxLength':40},
             'date':{'type':['string','null'],'maxLength':10},'followup':{'type':'boolean'},
             'mode':enum(('intro','explain','compare','calculation')),'query':string(120)},('server','version','date')),'knowledge',('jp','intl')),
})


def validate_call(call,registry=None):
    tool=(TOOLS if registry is None else registry).get(call.name)
    require(tool is not None,'tool_unregistered')
    try:
        args=decode_json(call.arguments)
        if tool.kind in CAPABILITIES:
            canonicalize_codes(args)
        elif tool.name == 'site_search' and isinstance(args, dict):
            canonicalize_codes(args.get('card_filters'))
        check_schema(args,tool.schema)
    except (ValueError,UnicodeError,RecursionError):
        raise ModelError('tool_arguments_invalid') from None
    return tool,args


_SCOPE_DATE = re.compile(r'(?<!\d)\d{4}\s*(?:[-/]\s*\d+\s*[-/]\s*\d+|年\s*\d+\s*月\s*\d+\s*[日号號])')
# Use the command aliases for catalog scope. ASCII selectors may touch CJK
# characters, but an "en" within a song title such as "Encore" is not a selector.
_CATALOG_REGION = re.compile('|'.join(
    rf'(?<![a-z]){re.escape(alias)}(?![a-z])' if alias.isascii() else re.escape(alias)
    for alias in REGION_TERMS
), re.I)
_JP_SERVER = r'(?:日服|(?a:\bjp\b))'
_INTL_SERVER = r'(?:国际服|國際服|台服|臺服|(?a:\bintl\b))'
# 国服 selects the TW operating catalog, but does not authorize a notice or rule edition.
_OTHER_SERVER = r'(?:港服|[国國]服|(?a:\b(?:tw|hk|kr|en)\b)|' + '|'.join(
    re.escape(name) for name in REGION_TERMS
    if not name.isascii() and REGION_ALIASES.get(name) in ('kr', 'en', None)
) + ')'
_SERVER_TERM = rf'(?:{_JP_SERVER}|{_INTL_SERVER}|{_OTHER_SERVER})'
_ASK_TARGET = r'(?:(?:我|本人)?(?:(?:问|指|说)的是|(?:想|要)问)|(?:我|本人)问)'
_QUERY_TARGET = re.compile(rf'{_ASK_TARGET}\s*(?P<region>{_SERVER_TERM})', re.I)
# A bare copula can affirm a region only as the second half of a correction.
_DENIED_PAIR = re.compile(
    rf'(?<!是)(?:不是|并非)\s*{_SERVER_TERM}\s*[，,。；;：:]?\s*'
    rf'(?:而?是|{_ASK_TARGET})\s*(?P<region>{_SERVER_TERM})', re.I)
_BOTH = (r'(?:(?:[这這那]?[两兩][个個]?|各[个個]?)(?:服[务務]器|伺服器|[区區]服|服(?![务務装裝]))|'
         r'[双雙]服(?![务務装裝]))')
_DENIED_BOTH = re.compile(rf'(?:不(?:想|要|用|必)?|[别別])(?:再)?(?:[比对對][较較比]|查|算|看|[问問])?\s*{_BOTH}')
_COMPARE_PAIR = re.compile(
    rf'(?P<negated>(?:不(?:想|要|用|必)?|别)(?:再)?)?(?:比较|对比)\s*{_BOTH}|{_BOTH}(?:有(?:什么)?区别|一样吗)')


def _affirmed_scope(pair):
    # An explicit comparison in the next clause can refer back to the named pair.
    tail = pair.string[pair.end():].lstrip(' \t\r\n，,。；;：:')
    clause = re.split(r'[,，。;；!?！？\n]', tail, maxsplit=1)[0]
    comparison = _COMPARE_PAIR.search(clause)
    return pair[0] if comparison and not comparison['negated'] else pair['region']


def _supported_server(text):
    jp=bool(re.search(_JP_SERVER,text,re.I))
    intl=bool(re.search(_INTL_SERVER,text,re.I))
    return 'common' if jp and intl else 'intl' if intl else 'jp' if jp else None


def _separate_dates(question):
    return _SCOPE_DATE.sub(r' \g<0> ', question)


def _without_substitute(question):
    # A forbidden substitute is not a second requested region.
    return re.sub(rf'(?:不能|不要|不可|别)用\s*{_SERVER_TERM}\s*'
                  r'(?:资料|公告)?(?:代替|替代)', '', question, flags=re.I)


def requested_server(question):
    question = _DENIED_PAIR.sub(_affirmed_scope, _separate_dates(question))
    require(not re.search(_OTHER_SERVER,question,re.I),'knowledge_server_unsupported')
    region_question = _without_substitute(question)
    # A comparison may leave both region names implicit. A named choice
    # (including a correction) takes precedence over shorthand.
    target = _supported_server(region_question)
    if not target and re.search(_BOTH, _DENIED_BOTH.sub('', region_question)):
        return 'common'
    return target


_PLAY_SERVER = re.compile(
    r'(?P<speaker>(?:我(?:的)?|他(?:的)?|她(?:的)?)?(?:朋友|同学|室友)|我|本人|他|她)'
    r'(?P<when>平时|主要|一直|现在)?(?:玩的是|在玩|玩|在|是)\s*'
    rf'(?P<region>{_SERVER_TERM})'
    r'(?:的?玩家)?(?=\s*(?:[，,。；;！!？?、]|\n|$))', re.I)


def chat_query_question(question):
    """Separate the player's or a friend's background from the requested server."""
    return _PLAY_SERVER.sub('', question).strip()


def personal_play_server(question):
    statement = _PLAY_SERVER.fullmatch(question.strip(' \t\r\n，,。！!'))
    if statement and statement['speaker'] in ('我', '本人') and statement['when'] in (None,'现在'):
        return _supported_server(statement['region'])
    return None


def knowledge_server_correction(question):
    """A correction to the preceding lookup, with an optional dependent follow-up."""
    lead = re.match(r'^[\s啊哦噢诶哎，,。！!]*(?:(?:我|你)?(?:刚才|刚刚|前面)?'
                    r'(?:说错|弄错|搞错|记错|说反|搞反)(?:了|啦)?|不对|更正一下|纠正一下)'
                    r'[\s，,。；;：:！!]*(?:其实)?', question)
    clause = question[lead.end():] if lead else question.strip()
    declaration = _PLAY_SERVER.match(clause)
    if not (lead and declaration and declaration['speaker'] in ('我', '本人')):
        if declaration:
            clause = clause[declaration.end():].lstrip(' \t\r\n，,。；;！!')
        declaration = _DENIED_PAIR.match(clause) or _QUERY_TARGET.match(clause)
        if not declaration:
            return None
    tail = clause[declaration.end():].strip(' \t\r\n，,。；;：:！!？?')
    # Inherit a topic only when the entire follow-up can be read without a new subject.
    tail = re.sub(r'^(?:那(?:么)?|所以)?(?:我|本人)(?:还|也)?(?:想|要)问[\s，,：:]*', '', tail)
    if tail and not re.fullmatch(
            r'(?:那(?:么)?|所以)?(?:我|这样|这种情况|刚才那(?:个|条))?(?:也|还|仍然|同样)?'
            r'(?:算(?:不算|数)?|适用|一样|相同|可以|行|怎么算|怎么办)(?:吗|呢|么)?', tail):
        return None
    return _supported_server(declaration['region'])


def chat_background_only(question, scoped):
    """A personal background must not override any remaining server condition."""
    return (scoped != question and not re.search(
        rf'{_SERVER_TERM}|{_BOTH}',_separate_dates(scoped),re.I))


def scope_mentions(question):
    dates=[]
    for token in _SCOPE_DATE.findall(question):
        year,month,day=re.findall(r'\d+',token)
        if ('-' in token and '/' in token) or len(month)>2 or len(day)>2:
            dates.append(token)
        else:
            dates.append(f'{int(year):04d}-{int(month):02d}-{int(day):02d}')
    versions=[next(value for value in match if value) for match in re.findall(
        # CJK text and "v" are both word characters in a Unicode regex.
        # Keep a two-part version explicit without inventing a patch value.
        r'(?:版本\s*|(?<![a-z0-9_])v\s*)(\d+\.\d+(?:\.\d+)?)(?![\d.])|'
        r'(?<![\d.])(\d+\.\d+(?:\.\d+)?)(?=\s*(?:版|(?:[这這那]次)?更新))|'
        r'(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])',question,re.I)]
    return dates,versions


def scope_for(question,args,previous=None,*,reset_on_server_change=False,pending_server=None,
              default_version=None,allow_common=False):
    # Chat may restrict an unscoped lookup to evidence approved for both servers.
    # Never replace a requested or inherited region, or infer a common version.
    server=requested_server(question) or pending_server or (previous.server if previous else None)
    if not server:
        common = allow_common and args['server']=='common' and args['version'] is None and args['date'] is None
        server='common' if common else 'jp'
    return _checked_scope(question, args, server, previous, reset_on_server_change, default_version)


def _checked_scope(question, args, server, previous=None, reset_on_server_change=False, default_version=None):
    # Losing a previously earned score is a question about existing progress.
    # Keep every other historical qualifier, including a second one in the same turn.
    history_text = re.sub(r'以前(?=(?:打[出到]来?|拿到|取得)?的\s*(?:ap\+?|fc|全[连連]|成[绩績])'
                          r'(?![a-z])\s*(?:也|都|会|被|给|再)*(?:收回|[没沒]收|清空|清零|扣[掉回]|[删刪]掉|作[废廢]))',
                          '', question, flags=re.I)
    historical = re.search(r'历史|以前|旧版',history_text)
    require(args['server']==server,'query_server_mismatch')
    dates,versions=scope_mentions(question)
    reset=bool(dates or versions or re.search(r'当前|现在|現時|目前',question)
               or reset_on_server_change and previous and server!=previous.server)
    if (default_version is not None and args['version']==default_version and args['date'] is None
            and not dates and not versions
            and not (previous and not reset and (previous.version or previous.date))
            and not historical):
        # Echoing deployment context is not an explicit user version request.
        args={**args,'version':None}
    for key,explicit in (('version',versions),('date',dates)):
        inherited=getattr(previous,key) if previous and not reset else None
        cross_inherited=(getattr(previous,key) if previous and reset_on_server_change and server!=previous.server
                         and not dates and not versions and not re.search(r'当前|现在|現時|目前',question) else None)
        if args[key] is not None:
            require(args[key] in explicit or args[key]==inherited or args[key]==cross_inherited or
                    key=='version' and args[key] in question,'query_'+key+'_mismatch')
        if inherited is not None: require(args[key]==inherited,'query_'+key+'_mismatch')
    # An explicitly historical question must not quietly become a current one.
    require(not dates or len(set(dates))==1 and args['date']==dates[0],'query_date_mismatch')
    require(not versions or len(set(versions))==1 and args['version']==versions[0],'query_version_mismatch')
    require(not historical or args['version'] is not None or args['date'] is not None,'knowledge_scope_ambiguous')
    return KnowledgeScope(server=server,version=args['version'],date=args['date'])


def catalog_selection(question, default_region, *, edition=None, shared=False) -> tuple[Region | None, frozenset[str]]:
    """Select one view, retaining all editions required to cover a comparison."""
    text = _without_substitute(_DENIED_PAIR.sub(_affirmed_scope, unicodedata.normalize('NFKC', question)))
    selected, denied = set(), set()
    names = list(_CATALOG_REGION.finditer(text))
    for match in names:
        code = REGION_ALIASES.get(match[0].casefold())
        require(code is not None, 'query_server_unsupported')
        negative = re.search(r'(?:不是|并非|不(?:要|用|必|许|能)?|[别別])\s*(?:再)?(?:查|看|用|选|選|算|比较|对比)?\s*$', text[:match.start()])
        (denied if negative else selected).add(code)
    codes = selected - denied
    require(not names or codes, 'query_server_mismatch')
    both = re.search(_BOTH, _DENIED_BOTH.sub('', text))
    if len(codes) > 1:
        # Two mentions are not by themselves permission to compare editions.
        joined = any(re.fullmatch(r'\s*(?:和|与|與|跟|、|/|\+|vs\.?|对比|相比)\s*',
                                  text[a.end():b.start()], re.I) for a, b in zip(names, names[1:]))
        require(both or joined or re.search(r'比较|对比|分别|区别|差异', text), 'query_server_mismatch')
    elif not codes and both:
        codes = {'jp', 'tw'}
    regions = [REGIONS[code] for code in codes] or [default_region or CURRENT_REGION.get()]
    editions = frozenset(region.catalog for region in regions)
    if edition is not None:
        regions = [region for region in regions if region.catalog == edition]
        require(regions, 'query_server_mismatch')
        # Site queries cannot bind a historical version or date.
        _checked_scope(question, dict(server=edition, date=None, version=None), edition)
    require(len(regions) == 1, 'query_server_unsupported')
    # A shared-guide search without a selector does not assert a JP operating scope.
    return (None if shared and not codes else regions[0]), editions


def meta_questions(question):
    # Only split a complete reaction followed by an explicit new question.
    # Region, difficulty and filters on a ranking clause stay with that clause.
    question=re.sub(
        r'^(?:(?:taki(?![a-z0-9_])|立希)[\s，,：:]*)?'
        r'(?:(?:这张图|这条引用|这段话|这句话)?(?:你)?(?:怎么看|怎么想|怎么评价)|(?:这段话|这句话|这)?什么意思)'
        r'[呢啊呀嘛]?[？?！!。；;]\s*(?:另外|另问|还有个问题)[\s，,：:]*', '', question, flags=re.I)
    # One logical call may return two opposite rankings over identical explicit conditions.
    if '最短' in question and '最长' in question:
        return tuple(re.sub(r'和|以及|、',' ',question.replace(other,'')) for other in ('最长','最短'))
    return (question,)


class MetaGroundingError(ModelError):
    """Keep the existing wire code while distinguishing local rejection paths."""
    def __init__(self, reason, code='invalid_argument'):
        super().__init__(code)
        self.reason = reason


def grounded_meta(question, args, repository, default_region=None):
    """Return typed metric reads and whether their selection is the agent's own."""
    questions=meta_questions(question)
    try:
        expected=tuple(parse_meta_question(q,repository,named_songs=False) for q in questions)
    except MetaError as exc:
        raise MetaGroundingError('question_rejected', exc.status) from None
    try:
        specs=tuple(MetaQuerySpec.from_dict(value) for value in args['queries'])
    except MetaError as exc:
        raise MetaGroundingError('spec_rejected', exc.status) from None
    if any(expected):
        if len(specs) != len(expected):
            raise MetaGroundingError('query_count_mismatch')
        if specs != expected:
            raise MetaGroundingError('condition_mismatch')
        return specs, False
    difficulties = extract_song_conditions(question).difficulties
    for spec in specs:
        try:
            catalog_selection(question, default_region, edition=spec.resource_server)
        except ModelError as exc:
            raise MetaGroundingError(str(exc)) from None
        if difficulties and (spec.difficulty or '').upper() not in difficulties:
            raise MetaGroundingError('condition_mismatch')
    return specs, True


@dataclass(frozen=True)
class ToolOutput:
    texts: tuple[str,...]
    results: tuple
    status: str | None = None
    # A regional info sheet must render against the same edition it read.
    catalog: tuple[Region, SongRepository] | None = None
    exploratory: bool = False

    def evidence(self):
        payload = {'status': self.status or 'ok', 'data': list(self.texts)}
        if self.exploratory:
            payload['scope'] = 'exploration'
            payload['note'] = '只核对了本次筛选，其他条件未确认。不能据此认定用户要求、全库最优或各服实装进度。'
        if self.results and isinstance(self.results[0], QueryResult) and self.results[0].meta is not None:
            statuses = {result.meta.status for result in self.results}
            payload['status'] = next(iter(statuses)) if len(statuses) == 1 else 'partial'
            if statuses != {'ok'}:
                payload['note'] = payload.get('note', '') + '按每组结果的来源和覆盖作答。字段缺失为未知，部分覆盖不能确认全库极值。'
            return payload
        if not self.exploratory:
            return payload
        result, = self.results
        if result.chart is None and result.status in ('success', 'empty'):
            rows = result.cards or result.support_cards or result.songs
            page = result.spec.page
            visible = result.catalog.visible if result.catalog else page_slice(rows, page)
            payload['selection'] = dict(total=len(rows), page=page, shown=len(visible),
                                        more=page * PAGE_SIZE < len(rows), ids=[r.id for r in visible])
        return payload


@contextmanager
def catalog_scope(catalog, repository):
    if catalog is None:
        yield repository
        return
    region, view = catalog
    token = CURRENT_REGION.set(region)
    try:
        yield view
    finally:
        CURRENT_REGION.reset(token)


def can_illustrate(tool, args, question, output):
    """An unfiltered catalog read can inform the model without sending a whole index."""
    if output.exploratory or len(output.results) != 1:
        return False
    result = output.results[0]
    if result is None or result.status != 'success':
        return False
    if tool.kind == 'info':
        # Empty event/gacha modes already require a grounded calendar request.
        return args['kind'] in ('event', 'gacha') or (
            args['kind'] == 'character' and bool(normalize(args['query'])))
    if tool.kind == 'cutoff':
        return result.cutoff is not None and not result.cutoff.request.numeric_only
    if tool.kind not in CAPABILITIES:
        return False
    spec = result.spec
    if spec.card_request is not None:
        return spec.card_request.card_id is not None or any(spec.card_request.filters.conditions())
    if spec.level is not None:
        return extract_song_conditions(question).has_level
    return bool(spec.subject or spec.song_query or spec.rarity or spec.skill_kind or normalize(spec.skill_query))


def execute(tool,args,question,repository,*,default_region=None,entity_evidence:tuple[EntityEvidence,...]=()):
    question=re.sub(r'^(?:请|帮我)?(?:解释|分析)(?:一下)?[\s，,：:]*','',question).strip()
    question=re.sub(r'[，,\s]*(?:并|再|然后)(?:解释|分析)(?:一下)?[。！!]*$','',question).strip()
    calendar_kind = tool.kind == 'info' and args['kind'] in ('event','gacha')
    calendar=calendar_command(question,repository) if calendar_kind else None
    current_event=bool(calendar and calendar.startswith('/查活动 ') and calendar.split()[-1] in {'当前','日程','日程开始','下期'})
    region = None
    if calendar_kind and not current_event:
        region, _ = catalog_selection(question, default_region)
    elif tool.servers==('jp',) and not current_event:
        servers = {REGION_ALIASES.get(name.casefold())
                   for name in _CATALOG_REGION.findall(unicodedata.normalize('NFKC', question))}
        require(servers <= {'jp'}, 'query_server_unsupported')
    if tool.kind in CAPABILITIES:
        # Mechanics and numerical values are shared. A lookup does not establish
        # regional availability, and a different edition must not acquire a JP picture.
        regions = {REGION_ALIASES.get(m.casefold()) for m in _CATALOG_REGION.findall(
            unicodedata.normalize('NFKC', question))}
        require(None not in regions, 'query_server_unsupported')
        capability=CAPABILITIES[tool.kind]
        # A JP operating record cannot supply an unmentioned international identity.
        shared = bool(regions - {'jp'})
        validated=validate_arguments(args,capability,question,repository,
                                     entity_evidence=() if shared else entity_evidence)
        if shared and entity_evidence and validated.code == OutcomeCode.UNKNOWN_ENTITY:
            raise ModelError('query_server_unsupported')
        exploratory = validated.exploratory or shared
        if tool.kind == 'chart.get':
            # A comparison may inspect individual charts of the identified song.
            evidence = extract_song_conditions(question.replace(args['query'], ' '))
            chosen = args.get('difficulty', '')
            if evidence.difficulty_conflict:
                require(validated.spec is not None and chosen, 'query_difficulty_ambiguous')
            require(not evidence.difficulties or chosen in evidence.difficulties, 'query_difficulty_mismatch')
            exploratory |= chosen != evidence.difficulty
        if validated.spec is None or validated.code!=OutcomeCode.SUCCESS:
            if validated.code not in (OutcomeCode.UNKNOWN_ENTITY,OutcomeCode.AMBIGUOUS):
                raise ModelError('invalid_argument')
            message = UNKNOWN_ENTITY if validated.code == OutcomeCode.UNKNOWN_ENTITY else AMBIGUOUS_ENTITY
            return ToolOutput((message,),(None,),validated.code.value)
        if args.get('skill_kind') or args.get('skill_query', '').strip():
            require(repository.member_skill_index_ready(), 'source_unavailable')
        result=resolve_query(validated.spec,repository)
        text=(result.song_selection.text(tool_page=True) if exploratory and result.song_selection is not None
              else answer_for(validated.spec,repository,result=result))
        return ToolOutput((text,),(result,),
                          status=None if result.status=='success' else result.status,
                          exploratory=exploratory)
    if tool.kind=='meta':
        specs, exploratory = grounded_meta(question, args, repository, default_region)
        results=tuple(QueryResult(QuerySpec('song_meta',meta_request=s),meta=r) for s,r in zip(specs,execute_many(specs,repository)))
        return ToolOutput(tuple(answer_for(r.spec,repository,result=r) for r in results), results,
                          exploratory=exploratory)
    if tool.kind in ('field','cutoff'):
        spec=parse_field_question(question,repository) if tool.kind=='field' else parse_natural_cutoff(question, default_region=default_region)
        require(spec is not None and not isinstance(spec,str),'invalid_argument')
        if tool.kind=='cutoff': spec=QuerySpec('event_cutoff',cutoff_request=spec)
        result=resolve_query(spec,repository)
        status = result.cutoff.status if tool.kind == 'cutoff' else None
        return ToolOutput((answer_for(spec,repository,result=result),),(result,),
                          'ok' if status == 'success' else status)
    require(tool.kind=='info','tool_unregistered')
    kind,query=args['kind'],args['query'].strip()
    require(not re.search(r'[\r\n\\/;`]|https?:|<@',query,re.I),'tool_arguments_invalid')
    heads={'character':'/查角色','event':'/查活动','gacha':'/查卡池','help':'/帮助','status':'/状态'}
    # A word anywhere in the question must not authorize dropping
    # a historical date, named event, explicit region or another requested object.
    modes={'当前','最近','这期','本期','这次','现在','历史','列表','日程','日程开始','下期','下一期'}
    tokens=query.split()
    if kind in ('event','gacha') and (current_event or not tokens or tokens[-1] in modes):
        grounded=calendar
        require(bool(grounded) and grounded.split()[0]==heads[kind],'query_entity_mismatch')
        expected=grounded.split()[1:]
        expected_mode=expected[-1] if expected else ''
        mode=tokens[-1] if tokens else ''
        require(mode==expected_mode or expected_mode in ('当前','日程','日程开始') and mode in ('','当前','最近','这期','本期','这次','现在')
                or expected_mode=='下期' and mode=='下一期',
                'query_entity_mismatch')
        if current_event and len(expected)==1 and default_region is not None:
            expected.insert(0, default_region.code)
        if len(tokens)>1:
            expected_server = (region or CURRENT_REGION.get()).code
            if len(expected)>1:
                expected_server = REGION_ALIASES.get(expected[0].casefold())
            require(len(tokens)==2 and expected_server and REGION_ALIASES.get(tokens[0].casefold())==expected_server,
                    'query_entity_mismatch')
        query=' '.join(expected)  # Preserve the user's region even if the model omitted it.
    else:
        require(not query or query in question,'query_entity_mismatch')
    require(kind not in ('help','status') or not query,'tool_arguments_invalid')
    command=heads[kind]+' '+query
    catalog = None
    if region is not None:
        # Use only the original, permission-checked publication. Current activities
        # and schedules use their own operating-server sources, not this projection.
        view = regional_view(repository, region) if region.catalog != 'jp' else repository
        require(not isinstance(view, PreparedReply), 'source_unavailable')
        check_catalog_edition(repository.capture_catalog(), view.capture_catalog(), region.catalog)
        catalog = (region, view)
    with catalog_scope(catalog, repository) as view:
        result=resolve_command(command,view,calendar_lookup=bool(current_event))
        text=handle_command(command,view,resolved=result)
    require(bool(text),'invalid_argument')
    status = result.status if calendar_kind and result.status != 'success' else None
    return ToolOutput((text,), (result,), status, catalog)
