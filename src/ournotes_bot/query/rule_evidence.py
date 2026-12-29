"""Select affirmative rule passages without trusting article IDs, headings or quoted questions.

The host keeps the full approved chunks for validation. Only complete source spans
are projected to the model. No text is created from a heading or from a search hit.
"""
from dataclasses import dataclass, replace
import json
import re
import unicodedata


# Keep the established search vocabulary independent of any edition or example card.
_FOCUS = {
    'just_window': '两个JUST扩窗怎么叠加',
    'just_minimum': '两个JUST扩窗怎么叠加',
    'just_score': '激奏区间怎样比较 JUST 数量 区间得分 PERFECT',
    'just_card': '判定窗扩大 幅度 固定持续 持续时间 技能等级',
}
RULE_ROUTES = frozenset(_FOCUS)
DRAW_GUARANTEE = re.compile(
    r'(\d+|[一二三四五六七八九十百千两]+|几|多少)\s*(?:连)?抽'
    r'(?:\s*(?:以后|之后|以内|就|能|会)){0,3}\s*(?:必[出得]|一定(?:能)?(?:出|抽到)|保证(?:出|获得))')
_CARD = re.compile(r'(?:留影|快照|支援卡|判定卡|判卡)\s*(?:ID\s*|编号\s*|#\s*)?'
                   r'(\d+(?:\s*(?:[/、]|与|和|及)\s*\d+)*)(?![\d星级])', re.I)
_LEVEL = re.compile(r'(?:(?<![a-z])lv\.?|技能等级)\s*(\d+)|(?<!\d)(\d+)\s*级', re.I)
_LEVELS = re.compile(r'(?:技能(?:等级)?|(?<![a-z])Lv\.?|(?<!\d)(?=\d+\s*级))\s*(\d+)\s*级?\s*'
                     r'(?:升到?|到|至|→|[-–~])\s*(?:Lv\.?\s*)?(\d+)(?!\d)', re.I)
_RETIRED = re.compile(r'撤回|撤销|作废|废止|失效|错误示例|旧版规则|有误|不再适用|已废弃|以.+为准.*更正')
_UNCERTAIN = re.compile(r'未经核实|未(?:公布|确认|核实|确定|说明|公开)|待(?:定|确认|核实)|'
                        r'尚无资料|后续会公布|猜测|假设|传言|据说|举例|例如|尚不清楚|不确定')
_QUESTION = re.compile(r'如何|怎么|多少|能否|是否|会不会|可不可以|有没有|[吗么]\s*[。.!！]?$')
_REJECTED = re.compile(r'并非|并不|(?:并)?不存在|没有|不能保证|不(?:是|满|到|会|支持|成立|正确|属实)|'
                       r'误传|错误|不实|谣言|例子|假如|算例|反例|而非')
_WINDOW = re.compile(r'扩窗|判定(?:时间)?(?:窗|范围)(?:扩大|扩张)|扩大判定(?:窗|范围)')
_COMBINE = re.compile(r'叠加|叠用|相加|相乘|累加|独立计算|同时生效|分别(?:计算|取整)|取(?:较大|最大)值')
_DURATION = re.compile(r'固定持续|持续(?:时间|时长|为|至|[:：]|\s*[0-9])|生效时长|判定(?:时间)?窗.*(?:毫秒|ms)', re.I)


def _normal(text):
    return unicodedata.normalize('NFKC', text).strip()


def _ids(text):
    return {str(int(i)) for group in _CARD.findall(text) for i in re.findall(r'\d+', group) if len(i) <= 12}


def card_detail(text):
    text = _normal(text)
    return _CARD.search(text) or _LEVEL.search(text)


def card_question(question, named):
    text = _normal(question)
    cards = _ids(text)
    cards.update(str(item['id']) for item in named.values() if item['kind'] == 'support_card')
    levels = tuple(dict.fromkeys(a or b for a, b in _LEVEL.findall(text)))
    pair = _LEVELS.search(text)
    if pair:
        levels = tuple(dict.fromkeys(pair.groups()))
    if any(level not in '12345' or len(level) != 1 for level in levels):
        levels = ()
    compare = bool(re.search(r'满破|突破|变宽|变久|变长|对比|升到', text))
    missing = []
    if len(cards) != 1:
        missing.append('哪张判定留影（卡名或 ID）')
    if not levels or len(levels) > 2 or compare and len(levels) != 2:
        missing.append('技能从几级到几级' if compare else '技能等级')
    return (next(iter(cards)) if len(cards) == 1 else '', levels, missing)


_LIMIT = re.compile(r'仅限|限于|范围|除外|其他|其它|另[一有]|不可|不(?:会)?(?:跨|继承|适用|计入|累计)|例外|只(?:能|有|在|适用于)|必须|条件')
_DISAVOW = re.compile(r'^(?:以上|上述|该项|这项|此说法|该说法|该规则|这个结论|前述|这条|实际情况|目前|仍|尚|仅[作为])')
_NEGATED = re.compile(r'误传|错误|不实|谣言|不(?:成立|正确|属实)|说法(?:是|有)?误')
_SCORE_ORDER = re.compile(r'比较|先比|再比|依次|再看|先看|优先|相同|相等|排序|高于|取决于|→|>|＞')


def _body_blocks(text):
    """A question is not a fact. Keep adjacent qualifications and invalidate a retracted section."""
    for section in re.split(r'(?m)(?=^[ \t]*#{1,6}\s)', text):
        if _RETIRED.search(_normal(section)):
            continue
        body = '\n'.join(line for line in section.splitlines() if not line.lstrip().startswith('#'))
        for block in re.split(r'\n[ \t]*\n+', body):
            if _normal(block).endswith('...'):
                continue
            # Separate an inline FAQ prompt from its answer. Do not let text before
            # the question mark contribute a predicate to a later statement.
            statements = []
            for sentence in re.split(r'(?<=[。！？?!])|\n', block):
                part = _normal(sentence)
                if not part:
                    continue
                if part.endswith('?') or _QUESTION.search(part):
                    if statements:
                        yield tuple(statements)
                    statements = []
                    continue
                if _NEGATED.search(part) or (_UNCERTAIN.search(part) and not _LIMIT.search(part)):
                    if statements and (_DISAVOW.search(part) or _NEGATED.search(part)):
                        statements = []
                    continue
                statements.append(sentence.strip())
            if statements:
                yield tuple(statements)


def _card_support(row, card, levels):
    if not card or card not in _ids(row) or not _DURATION.search(row):
        return False
    if len(_CARD.findall(row)) != 1 or ('分别' in row and len(_ids(row)) > 1):
        return False
    actual = {a or b for a, b in _LEVEL.findall(row)}
    for start, end in _LEVELS.findall(row):
        if start not in ('1', '2', '3', '4', '5') or end not in ('1', '2', '3', '4', '5') or start > end:
            return False
        span = range(int(start), int(end) + 1)
        if '分别' in row and len(re.findall(r'\d+(?:\.\d+)?\s*(?:秒|毫秒|ms)', row, re.I)) < len(span):
            return False
        actual.update(str(i) for i in span)
    if any(n not in ('1', '2', '3', '4', '5') for n in actual):
        return False
    if not actual:
        # A qualitative description can answer what a skill changes, but a
        # level-free numeric row cannot substantiate a level-specific duration.
        return not re.search(r'lv|等级|\d\s*(?:毫秒|秒|ms|%)', row, re.I) or bool(re.search(r'各等级|所有等级', row))
    return not levels or set(levels) <= actual


@dataclass(frozen=True)
class RuleEvidence:
    route: str
    card: str = ''
    levels: tuple = ()

    @property
    def focus(self):
        return (f'留影{self.card} ' if self.card else '') + _FOCUS[self.route]

    def supports(self, statement):
        text = _normal(statement)
        if _UNCERTAIN.search(text) or _NEGATED.search(text):
            return False
        body = re.sub(r'\s+', '', text).upper()
        if self.route == 'just_score':
            return '区间JUST数量' in body and 'PERFECT数量' in body and bool(_SCORE_ORDER.search(body))
        if self.route == 'just_card':
            return _card_support(text, self.card, self.levels)
        return (self.route in ('just_window', 'just_minimum')
                and bool(_WINDOW.search(body) and _COMBINE.search(body)))

    def passages(self, text):
        for block in _body_blocks(text):
            if self.route == 'just_score':
                # A tie-break can occupy adjacent sentences in the same answer.
                if self.supports(''.join(part for part in block if not _UNCERTAIN.search(part))):
                    yield from block
                continue
            if not any(self.supports(sentence) for sentence in block):
                continue
            eligible = True
            for sentence in block:
                if self.route == 'just_card' and _CARD.search(_normal(sentence)):
                    # Scope also governs following conditions, up to the next card row.
                    eligible = self.supports(sentence)
                if eligible:
                    yield sentence

    def matches(self, chunk):
        return any(self.passages(chunk.text))

    def narrow(self, lease):
        return replace(lease, chunks=tuple(chunk for chunk in lease.chunks if self.matches(chunk)))

    def project(self, evidence):
        """Narrow only the prepared copy. Authority hashes always refer to the original chunk."""
        wire = isinstance(evidence, str)
        obj = json.loads(evidence) if wire else evidence
        passages = []
        for row in obj['passages']:
            original = row['text']
            selected = tuple(self.passages(original))
            if selected:
                # Retain original separators whenever the full passage is usable.
                clipped = ''.join(part for part in selected)
                if ''.join(original.split()) == ''.join(clipped.split()):
                    passages.append(row)
                else:
                    passages.append({**row, 'text': _source_spans(original, selected)})
        data = {**obj, 'passages': passages}
        return json.dumps(data, ensure_ascii=False, separators=(',', ':')) if wire else data


def _source_spans(source, parts):
    """Keep whitespace between consecutive sentences, never join separated claims as one."""
    end = 0
    result = []
    for part in parts:
        start = source.index(part, end)
        gap = source[end:start]
        if result:
            result.append('\n' if gap.strip() else gap)
        result.append(part)
        end = start + len(part)
    return ''.join(result)


_REWARD = re.compile(r'(指定|随机|当期|自选|限定)?\s*(?:的\s*)?(留影|成员)')
_DRAW_TERM = re.compile(r'保底|必[出得]|保证|(?:抽|次).*?(?:兑换|换取|交换|兑取|触发)')
_COUNT = re.compile(r'(?:\d+|[一二两三四五六七八九十百千万]+)\s*(?:连)?(?:抽|次)')


def _draw_match(sentence, requested):
    text = _normal(sentence)
    if _REJECTED.search(text) or _UNCERTAIN.search(text):
        return False
    if requested is None:
        return bool(_DRAW_TERM.search(text) and _COUNT.search(text))
    qualifier, kind = requested
    text = re.sub(r'抽满\s*([0-9]+)\s*次(?=\s*(?:必[出得]|一定|保证))', r'\1抽', text)
    for match in DRAW_GUARANTEE.finditer(text):
        if match[1] in ('几', '多少'):
            continue
        tail = re.sub(r'^\s*(?:[0-9一二两三]+[张名]\s*)?', '', text[match.end():])
        actual = _REWARD.match(tail)
        if kind is None or (actual and actual[2] == kind and (not qualifier or actual[1] == qualifier)):
            return True
    return False


def draw_passage(body, question):
    """Return a verified answer span, excluding quoted guesses, other rewards and stale rules."""
    question = _normal(question)
    requested = None
    if DRAW_GUARANTEE.search(question):
        asked = {(m[1], m[2]) for m in _REWARD.finditer(question)}
        if len(asked) > 1:
            return ''
        requested = next(iter(asked), (None, None))
    for block in _body_blocks(body):
        matched = [_draw_match(part, requested) for part in block]
        if not any(matched):
            continue
        selected = []
        in_scope = True
        for part, accepted in zip(block, matched):
            line = _normal(part)
            if _COUNT.search(line) and (_DRAW_TERM.search(line) or _REWARD.search(line)):
                in_scope = accepted
            if accepted or in_scope and _LIMIT.search(line):
                selected.append(part)
        return _source_spans(body, selected)
    return ''


def guarantee_supported(body, question):
    return bool(draw_passage(body, question))
