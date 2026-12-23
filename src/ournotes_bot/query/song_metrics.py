# L3: Deterministic Meta grammar and selection over a captured source snapshot.
# Effects: Injected repository reads; no model, rendering, platform or direct HTTP.
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from ..domain.regions import CURRENT_REGION
from ..domain.meta_query import (MetaError, MetaFilter, MetaOrder, MetaQuerySpec, MetaResult,
                               MetaRow, MetaCoverage, DIFFICULTIES)
from .contracts.info import InfoAnswer
from .entity_lexicon import BANDS, band_aliases, band_name_variants, scoped_song_matches
from .song_conditions import DIFFICULTY_NAMES, INTEGER_LEVEL_HINT
from .song_analysis import execute_analysis
from .song_analysis_intent import SongAnalysis


NOTE = r'(?<![a-z0-9_])note(?![a-z0-9_])'
HIGHEST_LEVEL = r'(?:[难難]度\s*最高|最高\s*[难難]度|等[级級]\s*最高|最[难難])'
HIGHEST_LEVEL_RANKING = (rf'哪一?首.*{HIGHEST_LEVEL}'
                         rf'|{HIGHEST_LEVEL}\s*的?\s*(?:是\s*)?(?:哪一?首|歌|谱面|前\s*(?:\d+|[一二两三四五六七八九十]+)首)')
GAME_PREFIX = (r'^(?:我们\s*(?:的\s*)?)?(?:(?:bang\s+dream\s*!?\s*)?our\s*notes?|on)(?![a-z0-9_])'
               r'\s*(?:里面|里|中)?[\s,:]*')
_DETAIL = re.compile(r'(.+?)\s*(?:的\s*)?(谱面时长|时长|谱面指标|nps|密度|bpm)'
                     r'\s*(?:(?:是|有)?\s*多少(秒)?)?[?!。\s]*')
_DIFFICULTY = re.compile(r'(?<![a-z])(?:expert|normal|easy|hard|ex|ez|nm|hd)(?![a-z])|简单|普通|困难|专家')
_NEED_DIFFICULTY = '请指定难度：EASY / NORMAL / HARD / EXPERT（EZ / NM / HD / EX）。'


@dataclass(frozen=True, kw_only=True)
class _NamedMetric(MetaQuerySpec):
    """Local request awaiting the selected server's public snapshot."""
    subject: str
    chart_metric: bool


def _filter_value(field, raw):
    if field == 'level' and '.' in raw:
        raise MetaError('invalid_argument', INTEGER_LEVEL_HINT)
    value = float(raw)
    if field == 'level' and not 1 <= value <= 40:
        raise MetaError('invalid_argument', '谱面等级请填写 1 到 40 的整数。')
    return int(value) if value.is_integer() else value


_LEVEL_RANGE = re.compile(r'(?<![\d./-])(?:lv\.?\s*)?(\d{1,2})\s*级?\s*[~〜至到–—-]\s*(\d{1,2})(?![\d./-])\s*级?')
_OTHER_METRIC = re.compile(r'(?:bpm|nps|密度|时长|音符数?|note\s*数?)\s*$', re.I)


def _level_intervals(text, filters):
    # Interpret ranges before consuming labels or sort terms. "BPM 24~29"
    # cannot silently turn into a level filter after the BPM label disappears.
    def interval(match):
        suffix = match.string[match.end():].lstrip()
        if (_OTHER_METRIC.search(match.string[:match.start()])
                or '级' not in match[0] and re.match(r'秒|首|月|日|号|年|键|个|(?:bpm|nps)(?!最|至少|至多|不|[>=<])', suffix)):
            raise MetaError('invalid_argument', '请把谱面等级范围写成 24～29 级。')
        filters.extend((MetaFilter('level', 'gte', _filter_value('level', match[1])),
                        MetaFilter('level', 'lte', _filter_value('level', match[2]))))
        return ' '

    def strict(match):
        if _OTHER_METRIC.search(match.string[:match.start()]):
            return match[0]
        value = _filter_value('level', match[2])
        above = match[1] == '高于'
        filters.append(MetaFilter('level', 'gte' if above else 'lte', value + (1 if above else -1)))
        return ' '

    text, count = _LEVEL_RANGE.subn(interval, text)
    if count > 1:
        raise MetaError('invalid_argument', '一次只能指定一个谱面等级区间。')
    return re.sub(r'(?<!不)(高于|低于)\s*(\d{1,2})(?![\d.])\s*级?', strict, text)


def _check_level_bounds(filters):
    bounds = [f for f in filters if f.field == 'level']
    low = max([1] + [f.value for f in bounds if f.op in ('gte', 'eq')])
    high = min([40] + [f.value for f in bounds if f.op in ('lte', 'eq')])
    if low > high:
        raise MetaError('invalid_argument', '谱面等级范围冲突，请确认上下限。')


def meta_question_text(question):
    """Identify questions handled by the independent song metrics source."""
    text = unicodedata.normalize('NFKC', question).casefold().strip()
    # Card skill durations are not song timing; preserve their established route.
    if re.search(r'成员卡|角色卡|卡牌|留影卡|支援卡|号卡|技能|(?<![a-z])(?:cards?|snap|support)(?![a-z])', text):
        return None
    if not re.search(rf'最短|最长|{HIGHEST_LEVEL_RANKING}|时长|時間|秒|nps|bpm|密度|{NOTE}.*(?:最多|最少|至少|至多|[<>])|(?:最多|最少).*{NOTE}|按.*(?:等级|音符)|谱面指标', text):
        return None
    return text


def parse_meta_question(question, repository, *, named_songs=True):
    # A quoted title can itself contain a server, band, or difficulty.
    quoted = re.search(r'《[^《》]+》', question) if named_songs else None
    if quoted:
        question = question[:quoted.start()] + '《》' + question[quoted.end():]
    text = meta_question_text(question)
    if text is None:
        return None
    if re.search(r'音频|音源|结算|效率|得分|预测|配队|估计|定数', text):
        raise MetaError('unsupported_field', '这里支持谱面末判定时长、等级、Note 数、NPS 和 BPM；不支持该指标。')
    if re.search(r'台服|港服|韩服|美服|欧服|(?<![a-z])(?:hk|tw|kr|en)(?![a-z])', text):
        raise MetaError('invalid_argument', '歌曲指标按资源区服查询，请指定日服 jp 或国际服 intl。')
    # Scope and address words are accepted only as a question prefix.
    text = re.sub(r'^(?:(?:请问|请|帮我|查一下|查询|找出|找一下|看看|你说|taki(?![a-z0-9_])|立希)[\s,:]*)+', '', text)
    text, game_prefix = re.subn(GAME_PREFIX, '', text)
    text = re.sub(r'^当前\s*(?=日服|国际服|國際服|jp(?![a-z])|intl(?![a-z]))', '', text)
    servers = []
    for pattern, server in ((r'日服|(?<![a-z])jp(?![a-z])', 'jp'), (r'国际服|國際服|(?<![a-z])intl(?![a-z])', 'intl')):
        if re.search(pattern, text):
            servers.append(server)
            text = re.sub(pattern, ' ', text)
    if len(servers) > 1:
        raise MetaError('invalid_argument', '请一次查询一个资源区服。')
    if servers and not game_prefix:
        text = re.sub(GAME_PREFIX, '', text.lstrip())
    text = re.sub(r'^(?:请问|请|帮我|查一下|查询|找出|找一下|看看|\s)+', '', text)
    server = servers[0] if servers else CURRENT_REGION.get().catalog
    detail = _DETAIL.fullmatch(text) if named_songs else None
    if detail and detail[3] and not detail[2].endswith('时长'):
        detail = None
    if detail:
        text = text[:detail.end(2)]
    difficulty = None
    diffs = {DIFFICULTY_NAMES[d.upper()].lower() for d in _DIFFICULTY.findall(text)}
    if len(diffs) > 1:
        raise MetaError('invalid_argument', '请一次指定一个难度。')
    if diffs:
        difficulty = diffs.pop()
        text = _DIFFICULTY.sub(' ', text)
    names = {name.casefold(): key for key, name in BANDS.items()}
    names.update({'mygo':1, '夢限大みゅーたいぷ':3, 'mugendai myu-type':3, 'ikka dumb rock!':5})
    for name, target in band_aliases():
        for key, canonical in BANDS.items():
            if band_name_variants(target) & band_name_variants(canonical):
                names[name.casefold()] = key
    bands = []
    # Entity names must be at the start or a token boundary; never infer an unknown band from a title.
    for name in sorted(names, key=len, reverse=True):
        pattern = r'(?<![\w])' + re.escape(name) + r'(?![a-z])'
        match = re.search(pattern, text)
        if match:
            bands.append(names[name])
            text = text[:match.start()] + ' ' + text[match.end():]
    filters, order = [], []
    for match in list(re.finditer(r'(?:歌曲\s*)?id\s*[:=]?\s*([1-9][0-9]{0,15})|(?<!\d)([1-9][0-9]{5})(?!\d)', text)):
        filters.append(MetaFilter('song_id', 'eq', match[1] or match[2]))
    text = re.sub(r'(?:歌曲\s*)?id\s*[:=]?\s*[1-9][0-9]{0,15}|(?<!\d)[1-9][0-9]{5}(?!\d)', ' ', text)
    limits = re.findall(r'前\s*(\d+|[一二两三四五六七八九十]+)\s*(?:首|个|条)?', text)
    text = re.sub(r'前\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:首|个|条)?', ' ', text)
    def count(value):
        if value.isdigit(): return int(value)
        digits = dict(zip('一二两三四五六七八九', (1,2,2,3,4,5,6,7,8,9)))
        if '十' in value:
            a, b = value.split('十')
            return digits.get(a, 1)*10 + digits.get(b, 0)
        return digits.get(value, 0)
    if len(limits) > 1:
        raise MetaError('invalid_argument', '请只指定一个结果数量。')
    limit = count(limits[0]) if limits else None
    if difficulty:
        text = _level_intervals(text, filters)
    sort_patterns = ((r'最短', 'duration_seconds', 'asc'), (r'最长', 'duration_seconds', 'desc'),
        (HIGHEST_LEVEL, 'level' if difficulty else 'max_level', 'desc'),
        (rf'(?:{NOTE}\s*数?|音符数?)\s*(?:最多|最高)', 'notes', 'desc'),
        (rf'(?:{NOTE}\s*数?|音符数?)\s*(?:最少|最低)', 'notes', 'asc'),
        (r'(?:nps|密度)(?:最高|最大)', 'nps', 'desc'), (r'(?:nps|密度)(?:最低|最小)', 'nps', 'asc'),
        (r'bpm最高|最高bpm', 'bpm_max', 'desc'), (r'bpm最低|最低bpm', 'bpm_min', 'asc'))
    for pattern, field, direction in sort_patterns:
        pattern = '(?:' + pattern + r')(?!\s*(?:>=|<=|=|至少|至多|不低于|不高于|等于))'
        if re.search(pattern, text):
            order.append(MetaOrder(field, direction)); text = re.sub(pattern, ' ', text)
    labels = {
        '谱面时长':'duration_seconds', '时长':'duration_seconds', '等级':'level', 'lv':'level',
        NOTE + r'\s*数':'notes', NOTE:'notes', '音符数':'notes', 'nps':'nps', '密度':'nps',
        '首bpm':'bpm_first', '最低bpm':'bpm_min', '最高bpm':'bpm_max', 'bpm':'bpm_min',
    }
    for label_pattern, field in labels.items():
        pattern = r'按\s*' + label_pattern + r'\s*(升序|降序|从小到大|从大到小)'
        for match in re.finditer(pattern, text):
            order.append(MetaOrder(field, 'asc' if match[1] in ('升序','从小到大') else 'desc'))
        text = re.sub(pattern, ' ', text)
    operator = r'(>=|<=|=|至少|至多|不低于|不高于|等于)'
    for label_pattern, field in labels.items():
        pattern = label_pattern + r'\s*' + operator + r'\s*(\d+(?:\.\d+)?)\s*(?:秒|级)?'
        for match in re.finditer(pattern, text):
            op = {'>=':'gte','至少':'gte','不低于':'gte','<=':'lte','至多':'lte','不高于':'lte','=':'eq','等于':'eq'}[match[1]]
            filters.append(MetaFilter(field, op, _filter_value(field, match[2])))
        text = re.sub(pattern, ' ', text)
    # Natural suffix comparisons, including "EX 27 级以上" and "120 秒以内".
    pattern = r'(\d+(?:\.\d+)?)\s*(秒|级)\s*(以上|以下|以内)'
    for match in re.finditer(pattern, text):
        field = 'duration_seconds' if match[2] == '秒' else 'level'
        filters.append(MetaFilter(field, 'gte' if match[3] == '以上' else 'lte', _filter_value(field, match[1])))
    text = re.sub(pattern, ' ', text)
    if difficulty:
        pattern = r'(?<!\d)(\d+(?:\.\d+)?)\s*(以上|以下)'
        for match in re.finditer(pattern, text):
            filters.append(MetaFilter('level', 'gte' if match[2] == '以上' else 'lte', _filter_value('level', match[1])))
        text = re.sub(pattern, ' ', text)
    _check_level_bounds(filters)
    if len(filters) >= 2:
        text = text.replace('且', ' ')
    if limit is None:
        match = re.search(r'(?<!哪)(\d+|[一二两三四五六七八九十]+)\s*首', text)
        if match:
            limit = count(match[1]);text = text[:match.start()] + ' ' + text[match.end():]
    # A metric-only detail still requires an explicit difficulty for chart metrics.
    mentioned = {field for pattern, field in labels.items() if re.search(pattern, text)}
    if mentioned - {'duration_seconds'} and not difficulty:
        raise MetaError('invalid_argument', _NEED_DIFFICULTY)
    text = re.sub('|'.join(labels), ' ', text)
    text = re.sub(r'请问|帮我|查一下|查询|找出|显示|告诉我|有哪些|是哪一首|是哪首|哪一?首|哪些|歌曲|谱面指标|谱面|乐队|难度|排序|全部|所有|的|歌|是|多少|和|、|[,，?？。!！\s]', '', text)
    band_ids = tuple(sorted(set(bands)))
    if detail and (text or bands) and not filters and not order and limit is None:
        subject = detail[1].replace('《》', quoted[0], 1) if quoted else detail[1]
        return _NamedMetric(resource_server=server, subject=subject, difficulty=difficulty,
                            chart_metric=detail[2] in ('nps', '密度', 'bpm'), band_ids=() if text else band_ids)
    if text:
        raise MetaError('invalid_argument', f'尚不能确认条件“{text[:40]}”。例：家团 EX 27级以上最短的前3首。')
    return MetaQuerySpec(resource_server=server, band_ids=band_ids,
        difficulty=difficulty, filters=tuple(filters), order_by=tuple(order), limit=limit if limit is not None else (1 if order else 10))


@dataclass(frozen=True)
class LevelComparison:
    resource_server: str
    difficulty: str
    level: str
    hardest: bool


_WHICH = r'(?:哪一?首歌?|哪一?张谱面?)'
_LEVEL_GROUP = (rf"(?:(?P<difficulty>{'|'.join(DIFFICULTY_NAMES)})(?:难度)?)?"
                r'(?:lv\.?)?(?P<level>[1-9]\d?(?:\.\d+)?)(?:级|难度)?')
_JUDGEMENT = r'最(?:简单|容易(?:上手|过)?|好打|水|轻松|适合入门|(?P<hard>困难|难打|难))'
_CHART_TERM = r'(?:歌曲?|谱面)'
_IN_GROUP = rf'的?{_CHART_TERM}?(?:里(?:面)?|中)?,?'
_WHICH_END = rf'(?:的?{_CHART_TERM}?是?{_WHICH}|的谱面?是哪一?张)'
_COMPARISONS = (
    rf'{_WHICH}{_LEVEL_GROUP}(?:的{_CHART_TERM})?{_JUDGEMENT}',
    rf'{_LEVEL_GROUP}{_IN_GROUP}{_WHICH}{_JUDGEMENT}',
    rf'{_LEVEL_GROUP}{_IN_GROUP}{_JUDGEMENT}{_WHICH_END}',
    rf'{_JUDGEMENT}的?{_LEVEL_GROUP}{_WHICH_END}',
)


def _level_comparison(text):
    """Accept a whole comparison only. Extra conditions and other games stay with the chat agent."""
    if '最' not in text or '哪' not in text or re.search(r'\d\s+\d', text):
        return None
    text = re.sub(r'^(?:@?(?:taki|立希))?[\s,:]*(?:请问|请|帮我|你)?'
                  r'(?:评估|分析|觉得|认为|看看|说)?(?:一下|下)?[\s,:]*', '', text)
    game = GAME_PREFIX + r'(?:的\s*)?'
    text, game_prefix = re.subn(game, '', text)
    server = CURRENT_REGION.get().catalog
    region = re.match(r'日服|jp|国际服|國際服|intl', text)
    if region:
        server = 'jp' if region[0] in ('日服', 'jp') else 'intl'
        text = text[region.end():].lstrip(' ,:')
        if not game_prefix:
            text = re.sub(game, '', text)
    text = re.sub(r'\s+', '', text).rstrip('?!。~啊呀呢')
    for pattern in _COMPARISONS:
        match = re.fullmatch(pattern, text, re.I)
        if match and float(match['level']) <= 40:
            difficulty = DIFFICULTY_NAMES[match['difficulty'].upper()] if match['difficulty'] else ''
            return LevelComparison(server, difficulty, match['level'], bool(match['hard']))
    return None


def parse_chat_ranking_question(question):
    """Recognize complete rankings that fit one ordinary chat reply."""
    text = unicodedata.normalize('NFKC', question).casefold().strip()
    comparison = _level_comparison(text)
    if comparison:
        return comparison
    if re.search(r'nps|密度', text) and re.search(r'\d', text):
        # Explicit bounded requests need no speculative tool arguments. Treat
        # extra constraints, titles and larger pages as regular chat as before.
        try:
            metric = parse_meta_question(text, None, named_songs=False)
        except MetaError:
            metric = None
        if (metric and metric.limit <= 10 and len(metric.order_by) == 2
                and metric.order_by[0].field == 'nps' and len(metric.filters) == 2
                and {f.op for f in metric.filters if f.field == 'level'} == {'gte', 'lte'}):
            return metric
    if not re.search(rf'最短|最长|{HIGHEST_LEVEL}', text) or not re.search(r'歌|谱面|时长|哪一?首', text):
        return None
    # A joined address is valid only when the remainder forms a complete band ranking.
    text = re.sub(r'^taki(?=[a-z0-9_])', '', text)
    try:
        spec = parse_meta_question(text, None)
    except MetaError:
        return None
    if (spec is not None and len(spec.band_ids) == 1 and spec.limit == 1
            and len(spec.order_by) == 2 and spec.order_by[0].field in ('duration_seconds', 'level', 'max_level')):
        return spec
    return None


def _resolve_metric(spec, snapshot):
    def lookup(term):
        quoted = re.fullmatch(r'《([^《》]+)》', term)
        ids = scoped_song_matches(quoted[1] if quoted else term, snapshot.songs)
        if ids or quoted:
            return ids
        # Keep literal titles intact before interpreting a surrounding noun.
        name = re.sub(r'^歌曲\s*|\s*(?:的\s*)?歌曲$', '', term)
        if not name or name == term:
            return ()
        quoted = re.fullmatch(r'《([^《》]+)》', name)
        return scoped_song_matches(quoted[1] if quoted else name, snapshot.songs)

    ids = lookup(spec.subject)
    difficulty = None
    if not ids and spec.difficulty:
        for match in _DIFFICULTY.finditer(spec.subject):
            if spec.subject[match.end():].strip() in ('', '难度'):
                ids = lookup(spec.subject[:match.start()].rstrip().removesuffix('的').rstrip())
            elif match.start() == 0:
                ids = lookup(spec.subject[match.end():].lstrip())
            if ids:
                difficulty = spec.difficulty
                break
    if not ids:
        if spec.band_ids:
            return MetaQuerySpec(resource_server=spec.resource_server, difficulty=spec.difficulty, band_ids=spec.band_ids)
        return MetaResult(spec, 'empty', warnings=('当前区服的公开曲库里没查到这首歌，请给出歌名或歌曲 ID。',))
    if len(ids) > 50:
        return MetaResult(spec, 'invalid_argument', warnings=('匹配到超过 50 首歌曲，请用完整歌名或歌曲 ID 查询。',))
    if spec.chart_metric and not difficulty:
        return MetaResult(spec, 'invalid_argument', warnings=(_NEED_DIFFICULTY,))
    return MetaQuerySpec(resource_server=spec.resource_server, difficulty=difficulty,
                         filters=(MetaFilter('song_id', 'in', ids),), limit=len(ids))


def select_meta(spec, snapshot):
    if isinstance(spec, _NamedMetric):
        spec = _resolve_metric(spec, snapshot)
        if isinstance(spec, MetaResult):
            return spec
    candidates, missing = [], Counter()
    eligible = complete = unknown = 0
    ranked_fields = {order.field for order in spec.order_by if order.field != 'song_id'}
    required = ranked_fields
    if not ranked_fields.intersection(('level', 'max_level')):
        required = ranked_fields | set(MetaResult(spec, 'ok').fields)
    for song in snapshot.songs:
        values = {'song_id':song.song_id, 'band_ids':song.band_ids, 'duration_seconds':song.duration_seconds,
                  'max_level':song.max_level}
        if spec.difficulty:
            values.update(song.charts[DIFFICULTIES.index(spec.difficulty)])
        pending = set()
        excluded = bool(spec.band_ids and song.band_ids is not None and not set(spec.band_ids).intersection(song.band_ids))
        if spec.band_ids and song.band_ids is None:
            pending.add('band_ids')
        for condition in spec.filters:
            value = values.get(condition.field)
            if value is None:
                pending.add(condition.field);continue
            expected = condition.value
            matches = (bool(set(value).intersection(expected)) if condition.field == 'band_ids' else value in expected) if condition.op == 'in' else (
                value == expected if condition.op == 'eq' else value >= expected if condition.op == 'gte' else value <= expected)
            if not matches:
                excluded = True
        if excluded:
            continue
        if pending:
            unknown += 1;missing.update(pending);continue
        eligible += 1
        absent = {f for f in required if values.get(f) is None}
        if absent:
            unknown += 1;missing.update(absent)
        else:
            complete += 1
        candidates.append(MetaRow(song, tuple(values.items())))
    # Stable multi-key sort, unknown always last independently of direction.
    for order in reversed(spec.order_by):
        known = [r for r in candidates if r.value(order.field) is not None]
        absent = [r for r in candidates if r.value(order.field) is None]
        known.sort(key=lambda r: int(r.value(order.field)) if order.field=='song_id' else r.value(order.field),
                   reverse=order.direction=='desc')
        candidates = known + absent
    # No winner if every candidate lacks the ranked metric.
    ranked = tuple(o.field for o in spec.order_by if o.field!='song_id')
    if ranked and not any(all(r.value(f) is not None for f in ranked) for r in candidates):
        candidates = []
    status = 'partial' if unknown else 'ok' if candidates else 'empty'
    return MetaResult(spec, status, snapshot.source, tuple(candidates[:spec.limit]),
                      MetaCoverage(eligible, complete, unknown, tuple(sorted(missing.items()))),
                      source_missing_fields=tuple(sorted(missing)))


def execute_meta(spec, repository):
    try:
        return select_meta(spec, repository.song_metrics.current(spec.resource_server))
    except MetaError as exc:
        return MetaResult(spec, exc.status, warnings=(str(exc),))


def analysis_request(request):
    if isinstance(request, LevelComparison):
        return SongAnalysis(request.resource_server, request.difficulty, request.level,
                            focus='hard' if request.hardest else 'easy')
    return request if isinstance(request, SongAnalysis) else None


def execute_chat_ranking(request, repository):
    analysis = analysis_request(request)
    if analysis:
        return execute_analysis(analysis, repository)
    result = execute_meta(request, repository)
    return InfoAnswer(result.text(), result.status)


def execute_many(specs, repository):
    if not isinstance(specs, (tuple, list)) or not 1 <= len(specs) <= 4 or any(not isinstance(s, MetaQuerySpec) for s in specs):
        raise MetaError('invalid_argument', '一次逻辑查询支持 1–4 个规范查询。')
    snapshots={}
    for server in dict.fromkeys(spec.resource_server for spec in specs):
        try: snapshots[server]=repository.song_metrics.current(server)
        except MetaError as exc: snapshots[server]=exc
    results=[]
    for spec in specs:
        snapshot=snapshots[spec.resource_server]
        results.append(MetaResult(spec,snapshot.status,warnings=(str(snapshot),)) if isinstance(snapshot,MetaError)
                       else select_meta(spec,snapshot))
    return tuple(results)
