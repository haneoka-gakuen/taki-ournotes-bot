# L3: Short-lived actor-local research plans and public group song references.
# Effects: Bounded memory only; delivery ACK publishes a plan, never source facts.
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
import json
import hashlib
import time
import re
import unicodedata

from ..query.entity_lexicon import EntityRef, find_anchor, named_song_versions
from ..query.song_analysis_intent import Deck, SongAnalysis
from ..query.song_selection import SongSelection
from ..structured_query import QuerySpec, resolve_query
from .site_lookup import _MISSION_NAMES, card_skill_fields


CHART_FIELDS = ('notes', 'level', 'play_level')
_SKILL_FIELDS = ('skills', 'skill_mechanics', 'skill_localized')
FIELDS = ('summary', *_SKILL_FIELDS, 'attributes', 'color', 'missions', *CHART_FIELDS, 'difficulties')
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


_RANKING = re.compile(r'榜单|排行榜|曲榜|排名|名次|档线|第\s*\d+\s*名|\b(?:rank|top)\s*\d*', re.I)
_UNRESOLVED = re.compile(
    r'未(?:给出|说明|提及|记载|公开|公布|确定|确认|提供|知|录入|收录)|没有(?:公布|说明|给出|提供|记录)|'
    r'暂缺|待补充|待更新|待调整|如下|无记录|请见|见下文|(?:另行|稍后|日后|后续|届时|以后).{0,12}(?:公布|发布|通知)|'
    r'尚无|暂无|不详|不明|(?:暂不|尚待|等待)公布|待(?:定|确认|核实)|无数据|请参见|详见|目录|发布于|更新于')
_NUMBER = re.compile(r'[+-]?\d+(?:\.\d+)?')
_PREDICATE = re.compile(r'(?:为|是|位于|(?<!正)在|设在|需(?:要)?|须|[仅只](?:在|能|可|限)|凭|通过|没有|不限|不得|不可|不能|未开放|直接|[:])\s*[^\W_][^\s]')
_LATIN = re.compile(r'[a-z0-9]+')
_CJK = re.compile(r'[\u3400-\u9fff]+')
# A unit or comparison can express a qualifier without repeating its name.
_QUALIFIERS = (
    ('时间单位', r'\d\s*(?:秒|分钟|小时|天|日|周|月|年)'),
    ('数值', r'\d'),
    ('加成', r'[+-]\s*\d|\d\s*[%倍]'),
    ('倍率', r'\d\s*[%倍]'),
    ('上限', r'最多|至多|不超过|最高'),
    ('阈值', r'(?:满|达到|不少于|不低于|>=|≥)\s*\d'),
    ('条件', r'只在|当.+时|仅限|必须|需要|触发需|需(?:要)?连续'),
)

_AMOUNT = re.compile(
    r'(?:为|是|每级|固定|统一|有|提升|提高|增加|最多|至少|不超过|约|均|各|分别|[:\s])*'
    r'(?:[+-]\s*)?\d+(?:\.\d+)?\s*(?:[%倍]|$)')
_BOTH = re.compile(r'两服|双服|日服\s*(?:与|和|及|跟|、)?\s*国际服|国际服\s*(?:与|和|及|跟|、)?\s*日服')
_INLINE_BOTH = re.compile(r'(?<=\w)(?:两服|双服)(?:均|都)(?=[为是])')
_SHARED_PREFIX = re.compile(r'^(?:' + _BOTH.pattern + r')(?:均|都)?(?:适用|共用|通用|一致)的?')
_JOIN = r'、|以及|(?<![涉以])及(?!时)|与|和(?!声)'
_NAMED_LIST = re.compile(r'(?<!日服)(?<!国际服)(?:' + _JOIN + ')')
_SHARED = re.compile(r'分别|(?<!平)均|[各都](?=[为是])')
_MEASURES = ('加成', '倍率', '数值')
_AMOUNT_PREFIX = re.compile(r'^(?:(?:\w{1,12}模式|日服|国际服)\s*[：:]\s*)+')


_REGION = re.compile('日服|国际服')
_REVISION = (r'(?:实际(?:是|为)|应为|更正(?:为|后|说明)|'
             r'(?:新旧版|旧版|新版|目前|现在|现|原来|原值)?(?:已|已经|重新)?(?:调整|改|更正)为)')
_RETRACTED = re.compile(
    r'传言称|据传|未经核实|未证实|未经证实|'
    r'错误(?:示例|说法|案例)|(?:说法|示例|描述|数据|结论|示范|信息)(?:是|为)?(?:不正确|错误|有误|不实|不成立|已作废)|'
    r'(?:旧版|原来).{0,100}新版(?:尚未|未|暂未)|(?:旧版|现已|已|重新)(?:调整|更正|改)为|'
    r'并非(?:正式|实际|现行|正确|当前)|[,，]\s*' + _REVISION)


def _clause_regions(clause, prefix):
    direct = _REGION.findall(clause)
    if direct:
        return set(_REGION.findall(_BOTH.sub('', clause)))
    # A region heading can be separated from its value by a comma.
    # A later explicit region, including a shared one, supersedes it.
    prior = _REGION.findall(_BOTH.sub('双服', prefix).rsplit('双服', 1)[-1])
    return set(prior[-1:])


def _shared_value(clause):
    # “两服均适用” qualifies the scope, not the value of a list of fields.
    prefix = _SHARED_PREFIX.match(clause)
    return _SHARED.search(clause, prefix.end() if prefix else 0)


_EXCLUSIVE_SCOPE = re.compile(r'中(?:只有|仅有|仅)')


def _exclusive_clause(clause):
    # Names in the introductory list cannot qualify the exclusive subject.
    return _EXCLUSIVE_SCOPE.split(clause)[-1].strip()


def _field_clauses(sentence, label):
    measured = label.endswith(_MEASURES)
    for clause in re.split(r'[,/且]+' if measured else r'[,/]+', sentence):
        clause = _exclusive_clause(clause)
        marker = _shared_value(clause)
        if marker and not re.search(r'\d\s*[%倍]', clause[:marker.start()]):
            # A shared predicate must supply a value for every subject.
            # For “分别” a region pair is two subjects even when it is one
            # scope for the document. A duration is not a second multiplier.
            subjects = clause[:marker.start()]
            values = re.split(_JOIN, clause[marker.end():])
            if measured and not all(_AMOUNT.fullmatch(v.strip()) for v in values):
                continue
            if marker.group() == '分别':
                count = len(re.split(_JOIN, subjects))
                if _BOTH.search(subjects):
                    count = max(2, count)
                if count > 1 and count != len(values):
                    continue
            elif measured and len(values) != 1:
                continue
            yield clause
        elif '与' in label:
            yield clause
        else:
            yield from (part.strip() for part in _NAMED_LIST.split(clause))


def _claim_body(clause):
    return re.split('[:：]', clause)[-1].strip()


def _has_amount(label, clause):
    # A count of fields, a duration and a combined total are not a
    # per-field amount. Bind a measurement to its name or modifier.
    if not label.endswith(_MEASURES):
        return True
    if re.search(r'并非|不是|不为|合计|总计|共计', clause):
        return False
    clause = _INLINE_BOTH.sub('', clause)
    # A heading or object may precede a value-first claim. The predicate
    # must still identify the entire field name, never an adjacent number.
    reverse = re.match(r'^\d+(?:\.\d+)?\s*[%倍]\s*[是为]\s*(.+)$', _claim_body(clause))
    if reverse:
        # Region agreement is checked separately against the whole clause.
        name = re.sub(r'\s+', '', _REGION.sub('', label))
        subject = re.sub(r'\s+', '', _REGION.sub('', reverse[1]))
        return subject in (name, name[:-2] + '的' + name[-2:])
    # The subject of a condition must not borrow the neighbouring
    # subject's multiplier ("在 COMBO 满连时 JUST 加成 12%").
    if not _shared_value(clause):
        markers = re.findall(r'[a-z]+', label)
        if markers:
            names = re.findall(r'[a-z]+', re.split(r'[+-]?\d+\s*[%倍]', clause, 1)[0])
            if names and names[-1] != markers[-1]:
                return False
    if re.search(r'为零|无加成', clause):
        return True
    if _category_value(label) and re.fullmatch(
            re.escape(label) + r'\s*[为是:]\s*[+-]?\d+(?:\.\d+)?\s*(?:毫秒|[%倍点帧次秒])',
            _AMOUNT_PREFIX.sub('', clause)):
        return True
    # A points bonus is a quantity only when it is the whole value of
    # this property. A clock time such as "22点后开启" is not a bonus.
    if (label.endswith('加成') and not _shared_value(clause)
            and re.search(re.escape(label) + r'(?:为|是)\s*[+-]?\d+(?:\.\d+)?\s*点$', clause)):
        return True
    # Prefer the full field name when the same modifier occurs more than once.
    if label in clause and clause.count(label[-2:]) > 1 and not _shared_value(clause):
        return any(_AMOUNT.match(clause, m.end()) for m in re.finditer(re.escape(label), clause))
    anchors = [label[-2:], *_LATIN.findall(label)]
    if label.endswith('数值'):
        anchors.append(label[:-2][-2:] or '数值')
    return any(_AMOUNT.match(clause, pos.end()) for word in anchors
               for pos in re.finditer(re.escape(word), clause))


def _normalize_label(text):
    return unicodedata.normalize('NFKC', text).casefold().strip()


def _ascii_match(token, text):
    return bool(re.search(rf'(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])', text))


def _cjk_covered(span, text, *, heading=False):
    # Adjacent pairs anchor every significant character, allowing insertions
    # like “补给每次消耗” for “补给消耗” without a bag-of-characters match.
    if span in text:
        return True
    # A one-character name has no internal pair to anchor it when
    # separated from its field by 的. Compare full owners in _matches_owner.
    if 3 <= len(span) <= 8 and (field := _DIRECT_RULE_FIELD.search(span)) and field.start() in (1, 2):
        if span[:field.start()].removesuffix('的') == span[0] and re.search(
                re.escape(span[0]) + '的?' + field[0], text):
            return True
    # Keep field and subject in order even when separated by modifiers.
    ordered = iter(text)
    if not heading and not all(c in '的与及' or c in ordered for c in span):
        return False
    pairs = [span[i:i+2] in text for i in range(len(span)-1)]
    return all(c in '的与及' or i and pairs[i-1] or i < len(pairs) and pairs[i]
               for i, c in enumerate(span))


_POINT = re.compile(r'\d\s*(?:点(?!券|数)|时(?!间)|[:：][0-5]\d)')
_CLOCK = re.compile(r'(?:北京|东京|当地|本地|服务器|日本|标准|开放|开启|开始|截止|结束|公布|刷新)时间|'
                    r'(?:utc|gmt|jst)(?![a-z])|活动时间|时刻|时段|时间表|时区|钟点|上午|下午|晚上|凌晨', re.I)
_CLOCK_ACTION = re.compile(r'\d\s*(?:[:：][0-5]\d|[点时]\s*(?:[0-5]?\d\s*分|整|钟|前|后|起|公布|开[放始启]|截止|刷新|结束))')


def _clock_value(label, clause, sentence, section):
    """A daily time or announcement time is not an amount in points."""
    if not (label.endswith((*_MEASURES, '价格', '单价', '售价', '费用', '消耗')) and _POINT.search(clause)):
        return False
    if _CLOCK_ACTION.search(clause) or _CLOCK.search(section) or _CLOCK.search(clause):
        return True
    note = re.match(r'[,，]\s*([^,，]*)', sentence.partition(clause)[2])
    return bool(note and _CLOCK.search(note[1]) and not _NUMBER.search(note[1]))


def _effect_notice_only(clause):
    # A calendar date may describe when an effect was announced. Require
    # a separate value or a predicate with its own object on either side
    # of the date. A connector before the date cannot bind words after it.
    tail = clause.partition('效果')[2]
    # A clock or a zone can be a separate parenthesis after a date.
    # Only split a clock at a time boundary, not the points in 恢复12点.
    compact = re.sub(r'\s+', '', tail)
    if re.search(_HOUR + r'\((?:' + _CLOCK.pattern + r')\)\Z', compact, re.I):
        return True
    stamps = _NOTICE_STAMP.split(compact)
    if len(stamps) > 1 or _PUBLICATION.search(tail):
        # In publication context, a clock can have arbitrary qualifiers.
        # Keep points only with their own effect predicate or stat.
        stamps = [_NOTICE_CLOCK.sub(lambda m: m['amount'] or ' ', part) for part in stamps]
    parts = [part for item in stamps for part in _EFFECT_CLOCK.split(item)]
    if len(parts) == 1 and _NOTICE_ACTION.search(tail):
        parts = re.split(_HOUR + _ZONE + _CLOCK_END, compact, flags=re.I)
    if len(parts) == 1 and not _PUBLICATION.search(tail):
        return False
    # Treat a publication label as a whole. A qualifier before a label
    # (for example, the publisher or the region) is not an effect value.
    return not any(_EFFECT_VALUE.search(value) and not _PUBLICATION.search(value) and not _CLOCK.search(value)
                   for part in parts for value in re.split(r'[()]', part))



_CONTINUATION = re.compile(r'(?:且|并|期间|单次|每次|单日|每日)\s*')
_BARE_CLAIM = r'(?:' + _CONTINUATION.pattern + r'){0,2}领取'


def _claim_continuation(owner, prefix):
    # A bare claim field can inherit only the nearest subject. Keep
    # intervening restrictions in the quote. Never join pieces of a name.
    for part in reversed(_normalize_label(prefix).rstrip(', ').split(',')):
        part = re.sub(r'^(?:' + _BOTH.pattern + r'|日服|国际服)[: ]*', '', part.strip())
        if part.startswith(owner):
            tail = part[len(owner):].strip()
            return not tail or bool(_PREDICATE.match(tail) or _REQUEST_FIELD.match(tail.removeprefix('的')))
        if not _POST_LIMIT.match(part):
            break
    return False


_TIMED_FIELD = re.compile(r'(?:触发|生效)条件|(?:冷却|持续)(?:时间|时长)')
_CONDITIONAL_EFFECT = re.compile(
    r'(?P<owner>[\w 《》「」【】“”"-]{0,32}?)(?:只有|仅|只)?(?:在|当)(?P<condition>[\w +.%≥≤-]{1,36}?)(?:时|后)'
    r'(?:才)?(?P<negative>不|无法)?(?:会)?(?P<verb>触发|生效)')
_EFFECT_EXCEPTION = re.compile(r'[\w ]{1,16}时(?:不|不会|无法)(?:触发|生效)')


_TIMING_PENDING = re.compile(r'暂定|拟定|待定|未定|尚未确定|预计|暂估|预估')


# Remove only a pending field, retaining its owner for the next explicit
# timer or a positive, ownerless predicate followed by that timer.
_PENDING_TIMER = re.compile(
    r'(?P<timer>持续|冷却)(?:时间|时长)\s*(?:为|是)?\s*(?:' + _TIMING_PENDING.pattern + r')\s*'
    r'(?:(?:为|是)?\s*\d+(?:\.\d+)?\s*(?:秒|分钟|小时|回合))?\s*[,，]\s*'
    r'(?=(?:(?:仅|只有)?(?:在|当)[\w +.%≥≤-]{1,36}?(?:时|后)(?:才)?触发\s*[,，]\s*)?'
    r'(?!(?P=timer))(?:持续|冷却)(?:时间|时长))')


def _effect_name(name):
    name = name.strip(': ').removesuffix('的').strip()
    if len(name) > 2 and name[0] + name[-1] in ('《》', '「」', '【】', '“”', '""'):
        return name[1:-1].strip()
    return name


def _effect_clause(part):
    """Identify a named field or an explicit positive predicate in one source clause."""
    part = re.sub(r'^(?:' + _BOTH.pattern + r'|日服|国际服)[: ]*的?', '', _normalize_label(part))
    if field := _TIMED_FIELD.search(part):
        return _effect_name(part[:field.start()]), field[0]
    if rule := _CONDITIONAL_EFFECT.fullmatch(part):
        if not re.search(r'如果|假设|可能|传闻|据说|例如|说明|提示|预计|取消|不再|另行|未定', part):
            # A notice taking effect after maintenance is not a skill condition.
            if rule['verb'] == '生效' and re.search(r'(?:维护|更新|上线)(?:结束|完成)?$', rule['condition']):
                return '', ''
            return _effect_name(rule['owner']), '' if rule['negative'] else rule['verb'] + '条件'
    return '', ''


def _timed_owner(prefix):
    """Skip only bare sibling fields. A second named subject starts a new statement."""
    for part in reversed(prefix.rstrip(', ').split(',')):
        name, field = _effect_clause(part)
        if name or not (field or _EFFECT_EXCEPTION.fullmatch(part.strip())):
            return name
    return ''


def _label_supported(label, sentence, clause, server, regions, section=''):
    if label.endswith('效果') and _effect_notice_only(clause):
        return False
    if _clock_value(label, clause, sentence, section):
        return False
    timed_field = ''
    if _TIMED_FIELD.fullmatch(label[-4:]):
        target = _effect_name(_REGION.sub('', label[:-4]))
        if _TIMING_PENDING.search(clause):
            return False
        owner, field = _effect_clause(clause)
        if target and field == label[-4:]:
            if not owner:
                prefix = sentence.partition(clause)[0]
                if _UNRESOLVED.search(prefix) or _TIMING_PENDING.search(prefix):
                    return False
                owner = _timed_owner(prefix)
            if owner:
                if owner != target:
                    return False
                timed_field = field
    # A named subject, including a Latin name, must occur in this clause or
    # be carried by an uninterrupted list of that subject's fields.
    if not timed_field and any(not _ascii_match(t, clause) for t in _LATIN.findall(label)):
        return False
    # Keep an increase bound to the quantity whose value changed.
    for term, alias in (('得分', '加分'), ('速度', '加速')):
        if alias in label and term in clause:
            expanded = re.sub(term + r'(?=(?:倍率|系数)?(?:提高|增加|提升))', term + alias, clause)
            sentence = sentence.replace(clause, expanded)
            clause = expanded
    # Ignore cross-references, catalogue IDs, and counts in list headings.
    clause = re.sub(r'第\s*\d+\s*[页章节]', '', clause)
    values = _claim_body(clause)
    numbers = [m for m in _NUMBER.finditer(values)
               if values[m.end():].strip() != label and m.group() not in label]
    if re.search(r'(?:共|计)\s*\d+\s*[种项个类条]', clause):
        return False
    if label in ('领取次数', '领取上限') and _REDEMPTION.fullmatch(clause):
        return ('领' in clause and not (server == 'jp' and regions == {'国际服'})
                and not (server == 'intl' and regions == {'日服'}))
    if not numbers and not _PREDICATE.search(clause) and not re.search(r'为零|无加成', clause) and not (
            timed_field and _CONDITIONAL_EFFECT.fullmatch(_REGION.sub('', clause).lstrip(': '))):
        return False
    if not _has_amount(label, clause):
        return False
    if _UNRESOLVED.search(clause) or re.search(r'[?？]', clause):
        return False
    if ('日服' in label or server == 'jp') and regions == {'国际服'}:
        return False
    if ('国际服' in label or server == 'intl') and regions == {'日服'}:
        return False
    text = label.replace('国际服', '').replace('日服', '')
    if text.endswith(('触发条件', '生效条件')) and text[-4:] not in clause and clause.endswith(('触发', '生效')):
        return bool(timed_field)
    if text.endswith('效果') and '效果' not in clause:
        # An explicit recovery amount can be the effect itself. Require
        # the entire subject and value, without replacing the quoted text.
        owner = text[:-2].removesuffix('的')
        if (recovery := _RECOVERY_EFFECT.fullmatch(clause)) and owner == recovery[1]:
            text = owner
    # A field mentioned in the *value* of another field has no
    # independent predicate, e.g. "领取条件为在归还地点出示签条".
    # A UI property of the rule (a label, icon, etc.) is not the rule.
    if text.endswith(('触发条件', '持续时间')) and re.search(
            re.escape(text[-4:]) + r'(?:的|(?:界面|显示)?(?:提示|标记|图标|名称|编号|颜色|标签|单位))', clause):
        return False
    field = text.rsplit('的', 1)[-1].strip()
    if len(field) >= 2 and field in clause and not label.endswith(_MEASURES):
        prefix, _, after = clause.partition(field)
        if re.search(r'为|是|位于|设在', prefix) and not (_PREDICATE.search(after) or _NUMBER.search(after)):
            return False
    # A clause may inherit the subject/conditions from the same sentence,
    # never an unrelated value from a heading, metadata or another sentence.
    if text.endswith('持续时间') and re.fullmatch(
            r'(?:(?:日服|国际服)[:： ]*)?' + re.escape(text[:-4].rstrip(':： ').removesuffix('的')) +
            _EFFECT_SEPARATOR + _SHORT_DURATION, clause):
        text = text[:-2]
    for suffix, cue in _QUALIFIERS:
        if text.endswith(suffix) and suffix not in clause and re.search(cue, clause):
            text = text[:-len(suffix)]
            break
    if text.endswith('奖励') and '奖励' not in clause and (award := _AWARD_SLOT.search(clause)):
        # The verb is proof only with a concrete amount and a completed action.
        text = text[:-2] + clause[award.start():award.start('value')].strip()
    if text in ('截止时间', '截止日期', '结束时间', '结束日期') and _DATE_SLOT.search(clause):
        text = text[:2]
    if _SCHEDULE.fullmatch(text) and _WHEN.search(clause):
        # A longer name can contain the requested name verbatim.
        schedule = _schedule_name(clause)
        wanted = _schedule_name(text)
        # A rendered activity column can add 活动 to a bare event name.
        # Match the complete owner and action before using the source label.
        if (schedule and schedule != wanted and schedule.endswith(('截止', '结束'))
                and wanted.endswith(schedule[-2:]) and _DATE_SLOT.search(clause)
                and _date_key(schedule[:-2]) == _date_key(wanted[:-2])):
            text = wanted = schedule
        # "兑换截止时间" specifies a complete action but leaves the
        # event name in the question. Its owner is checked separately.
        deadline = _DEADLINE.fullmatch(text)
        if schedule and schedule != wanted and not (deadline and not deadline['title']
                                                   and schedule.endswith(wanted)):
            # A later field can complete an explicit subject from the
            # same sentence ("pass purchase …, claim reward …").
            prefix = sentence.partition(clause)[0]
            if not wanted.endswith(schedule) or wanted.removesuffix(schedule) not in prefix:
                return False
        if schedule and text.endswith(('时间', '时刻', '日期')):
            text = text[:-2]
    runs = _CJK.findall(timed_field or text)
    if not runs and not re.search(r'[a-z]', text):
        return False
    for span in runs:
        if _cjk_covered(span, clause):
            continue
        if len(span) < 3:
            return False
        prefix = sentence.partition(clause)[0]
        subject, sep, _ = sentence.partition('为')
        # Only a continuation may inherit a missing subject. A new named
        # object in a sibling clause must supply its own field and value.
        compact = re.sub('[的与及]', '', span)
        starts_with_field = len(clause) >= 2 and clause[:2] in compact[1:]
        continuing = starts_with_field or _CONTINUATION.match(clause)
        field_here = span[-2:] in clause and continuing and not re.match(r'^(?:且|并)\w{2,16}的', clause)
        header = (sep and ',' not in subject and '日服' not in subject and '国际服' not in subject
                  and '日服' in sentence and '国际服' in sentence and span[-2:] in subject and span[:2] in clause)
        if header and _cjk_covered(span, sentence, heading=True):
            continue
        if field_here and (requested := _CLAIM_OWNER.fullmatch(text)):
            if not re.match(_BARE_CLAIM + requested[2], clause) or not _claim_continuation(requested[1], prefix):
                return False
        # A bare duration can continue the adjacent rule, not another
        # subject's rule earlier in the sentence.
        if _TIMED_FIELD.fullmatch(span[-4:]):
            prefix = prefix.rstrip(', ').rsplit(',', 1)[-1]
        if not field_here or _UNRESOLVED.search(prefix) or not _cjk_covered(span, prefix + clause):
            return False
    return True


_ENTITY_TYPES = {
    'song': r'曲目|歌曲|乐曲|song',
    'card': r'角色卡|成[员員]卡|卡牌|card',
    'support_card': r'留影|快照|支援卡|snap|support_card',
}


_ID_END = (r'(?![a-z0-9_.]|\s*(?:[-–—~至到]\s*\d|小时|'
           r'[%倍级星秒时分张次抽点名项个条类种层阶档万千枚天日周月年]))')


def _typed_identifier(entity, *, any_id=False):
    kind = _ENTITY_TYPES.get(entity.get('kind'))
    ident = str(entity.get('id') or '')
    if not kind or not ident:
        return re.compile(r'(?!)')
    key = r'\d+' if any_id else re.escape(ident)
    return re.compile(rf'(?<![a-z0-9_])(?:{kind})\s*(?:id)?\s*[:#]?\s*{key}{_ID_END}')


def _entity_clause(clause, entity, label):
    """Require an explicit name or a typed identifier, never a bare value."""
    # An entity mentioned only in a trigger is not the owner of the
    # following value. Keep the condition in the quote, not the binding.
    title = _normalize_label(str(entity.get('name') or ''))
    identifier = _typed_identifier(entity)

    def identifies(name):
        name = name.strip(' 《》「」【】“”"')
        return (title and title == name) or identifier.fullmatch(name)

    # A label may already name the owner. Treat an unrecognised qualifier
    # without 的 as part of the field (e.g. 技能加成), not a second title.
    prop = label
    named, suffix = _focus_parts(label)
    if named and _PROPERTY.search(suffix):
        named = _REGION.sub('', named, count=1) if _REGION.match(named) else named
        if identifies(named):
            prop = suffix
        elif '的' in label:
            return ''
    before, field, _ = clause.partition(prop)
    event = re.search(r'(?:触发|生效|发动|登场|上场|激活|在场)(?:时|后|期间)', before) if field else None
    actor = before[event.end():].strip().removesuffix('的') if event else ''
    reflexive = re.match(r'(?:自己|自身|其|本卡|该卡)(?:$|的|在)', actor)
    start = event.end() if actor and not reflexive else 0
    if field and _PROPERTY.search(prop):
        # A longer name, a trigger, or a card required as payment cannot
        # identify the owner. A reflexive points back to the trigger itself.
        owner = before[:event.start()] if reflexive else before[start:]
        owner = owner.strip().removesuffix('的').strip()
        owner = _REGION.sub('', owner, count=1) if _REGION.match(owner) else owner
        names = _NAMED_LIST.split(owner) if _shared_value(clause) else [owner]
        if not any(identifies(name) for name in names):
            return ''
    if title and not title.isdecimal():
        name = re.escape(title)
        if title.isascii():
            name = rf'(?<![a-z0-9]){name}(?![a-z0-9])'
        if title[-1].isdigit():
            name += _ID_END
        match = re.compile(name).search(clause, start)
        if match:
            # A number in the registered name is not a measurement.
            if title not in label:
                return clause[:match.start()] + ' ' + clause[match.end():]
            return clause
    match = identifier.search(clause, start)
    if match:
        # As for titles, a requested identifier must remain in the
        # clause. Numbers already in the label cannot supply a value.
        if match[0] in label:
            return clause
        return clause[:match.start()] + ' ' + clause[match.end():]
    return ''


_SCOPE_LINE = re.compile(
    r'^(?:以下|下文|本节|本段|下列|规则|内容|数据|仅|只|限|适用于|在|面向|针对|为|\s)*'
    r'(?:日服|国际服|双服|两服|日服与国际服)(?:适用|通用|共用|有效|生效|限定|专属|如下|规则|机制|说明|[:：\s])*$')
_CORRECTION = re.compile(r'(?:以上有误|此说法有误|并非|' + _REVISION + ')')
_REDEMPTION = re.compile(
    r'每(?:个|位|名)?(?:账号|帐号|用户|人|玩家|角色)(?:每天|每日|每周)?(?:仅可|只可|只能|最多可?|限|限于)'
    r'(?:领(?:取)?|兑换)\s*(?:[一二两三四五六七八九十]+|\d+)\s*次')
_LIMIT_CONTEXT = r'[\u3400-\u9fffA-Za-z0-9 \t]{1,24}(?:天|期间|状态下|时)'
_USE_LIMIT = re.compile(_LIMIT_CONTEXT + r'(?:停用|禁用|不生效|不可用|无法使用)')
_POST_LIMIT = re.compile(
    r'(?:但(?:是)?)?(?:只有|只能|只在|只限|只对|只适用|仅限|仅在|仅对|仅当|仅适用|'
    + _USE_LIMIT.pattern + r'(?=$|[,，。；;！!\n])|'
    r'[\u3400-\u9fff]{1,12}后(?:生效|适用)|(?:不可|不能|无法|不支持)叠加|'
    r'限(?:日服|国际服)|需要|必须|不适用|除非|除了|(?:另|还|同时)[需须]|[^，,]{1,20}除外|' + _REDEMPTION.pattern + ')')
_QUOTED_WORK = re.compile(r'《[^》\n]{1,64}》')
_NAMED_ENTRY = re.compile(r'(?:「[^」\n]{1,40}」|“[^”\n]{1,40}”|《[^》\n]{1,40}》)(?:任务|委托|挑战|活动)')
_MODE = re.compile(r'(?:(?:仅限|只限|仅适用于|只适用于|仅在|仅对)\s*|^)(\w{1,12}模式)')
_VOID = r'(?:废止|废弃|撤销|作废|失效|撤回|无效|未经核实|不再适用|(?:取消|过期|下架)(?=$|[，,。;；!！\s]))'
_VOID_HEADING = re.compile(_VOID + '|错误示例|过期规则')
_RETRACTION = r'(?:已经|现已|已|现)?(?:有误|错误|不实|' + _VOID + ')'
_PREVIOUS_FACT = re.compile(
    r'^(?:(?P<group>前述|上述|以上|前文|上文|(?:本|该|此|这份)?(?=公告|通知))(?:[一二两三四五六七八九十\d]+[条项])?|上(?:一)?[条项]|此[条项]|该[条项]|这一?[条项]|该|此|(?:但(?:是)?|不过)(?:目前|现在)?)'
    r'(?:的?(?:规则|说法|信息|内容|数据|说明|数值|结论|公告|通知|安排))?(?:均|全部|都)?' + _RETRACTION + r'(?=$|[,，])')
_REVOKES_FACT = re.compile(
    r'(?:^|(?<=，)|(?<=,))\s*(?:《[^》\n]{1,64}》\s*)?'
    r'(?:(?:所述|前述|上述|以上|此前|前文|上(?:一)?条|该(?:规则|说法|传言)|这(?:条|一条|个说法)|勘误)[:：,，\s]*)*'
    r'(?P<name>[^，,。;；!！\n]{0,40}?)' + _RETRACTION + r'|^现行规则(?:已)?改为')
_ACTION = r'(?:刷新|重置|开放|开启|开始|关闭|结束|截止|发放|结算|上线|实装|生效)'
_MEASURE = '(?:' + '|'.join(_MEASURES) + ')'
_REPLACEMENT = r'(?:(?:已经|现已|已)?(?:更正|调整|改)为|(?<=' + _MEASURE + r')(?:变|目前|现在|现|应)为)'
_REGION_LIMIT = re.compile(r'(?P<name>[^,，:：]{1,40}' + _MEASURE + r'(?:的?数值)?)(?:仅限|仅在|只在|只限)(?:日服|国际服)(?:生效|适用)?$')
_PREVIOUS_AMOUNT = re.compile(r'(?P<name>[^,，:：]{1,40}' + _MEASURE + r')(?:此前|曾|原来|原)?[为是]\s*[+-]?\d+(?:\.\d+)?\s*[%％倍点]')
_REVISED_FACT = re.compile(
    r'^(?P<name>[^，,。;；!！:：\n]{2,40}?)' + _REPLACEMENT + r'\s*(?P<value>.*)$')
_DISPOSITION = re.compile(
    r'^(?:日服|国际服)?(?:剩余|没用完的?|未使用的?|未用完的?)\w{1,24}'
    r'(?:运营例外|处理方式|结算方式|处置结果)(?:为|是)(?:全部|统一)作废(?:$|[,，]除)')
_SUSPENDED = re.compile(r'(?:现已|已经|已)?(?:停用|禁用|不适用|不可用|不生效)(?=$|[，,。;；!！\n])')
_NO_EXCHANGE = re.compile(r'(?:不能|不可|无法|禁止|不允许|不支持)兑换(?=$|[。;；!！\n])')
_EXCHANGE_BAN = re.compile(r'(?:仅|唯独|只有)?\s*(?:日服|国际服)[:： ]*的?([\w-]{2,20}?)\s*' + _NO_EXCHANGE.pattern)
_DENIAL = re.compile(r'(?:尚|暂)?(?:未定|未确定|未公布|另行公布|未确认|尚待确认|并非|不是|不为)')


# A server-specific amendment is a separate sentence even after a comma.
# Ordinary parallel values still share their subject and stay together.
_GROUP_LIMIT = re.compile(r'(?:以上|上述|前述)(?:[两二2][项条])?(?:均|都)?(?=' + _POST_LIMIT.pattern + ')')
_REGIONAL_LIMIT = re.compile(
    r'(?:日服|国际服)\s*[:：]?\s*(?:' + _GROUP_LIMIT.pattern + '|' + _POST_LIMIT.pattern + ')')
_DAY = r'(?:\d{4}\s*年\s*)?(?:1[0-2]|0?[1-9])\s*月\s*(?:3[01]|[12]\d|0?[1-9])\s*[日号]'
# Strip a discourse marker only before a named region. Keep eligibility
# restrictions such as “只有日服可领取” attached to their original claim.
_CONTRAST_LEAD = r'(?:例外(?:情况)?\s*(?:[:：]|是|为)|但(?:是)?|不过)\s*'
_CONTRAST_UNIT = r'(?:次|张|枚|个|[％%倍点秒层]|分钟|小时|回合)'
_TIMER_NOTE = r'(?:\s*[(（][^）)\n]{1,40}[）)])?'
_TIMER_AMOUNT = r'\d+(?:\.\d+)?\s*(?:秒|分钟|小时|回合)'
_CONTRAST_VALUE = (r'(?:持续|冷却)(?:时间|时长)\s*' + _TIMER_AMOUNT +
                   r'|[为是:：]\s*(?:[+-]?\d+(?:\.\d+)?\s*' + _CONTRAST_UNIT + '|' + _DAY + ')')
_REGIONAL_CONTRAST = re.compile(
    r'(?:' + _CONTRAST_LEAD + r')?(?:仅|唯独|只有)\s*'
    r'(?=(?:日服|国际服)[^，,。;；!！\n]{0,40}(?:' + _CONTRAST_VALUE + '|'
    + _DENIAL.pattern + '|' + _SUSPENDED.pattern + r')\s*(?:[(（][^）)\n]{1,40}[）)])?(?=$|[,，。；;!！]))'
    r'|' + _CONTRAST_LEAD + r'(?=日服|国际服)')
_SENTENCE_BREAK = re.compile(
    r'[,，]\s*(?=' + _REGIONAL_CONTRAST.pattern + ')|'
    r'[,，]\s*(?=(?:日服|国际服)\s*[:：]\s*' + _TIMER_AMOUNT + _TIMER_NOTE + r'(?=$|[,，。；;!！]))|'
    r'[,，]\s*(?=(?:更正|勘误)[:：]\s*(?:日服|国际服))|'
    r'[,，]\s*(?=(?:日服|国际服)\s*(?:例外|除外)(?=$|[,，。；;]))|'
    r'[。;!；！]+|[,，]\s*(?=(?:两服|双服)[^，,。;；!！\n]{2,40}' + _ACTION + r'(?=[，,。;；!！]|$))'
    r'|[,，]\s*(?=' + _GROUP_LIMIT.pattern + ')'
    # Separate a date change from a calendar list, keeping both the
    # paired region name and an accompanying 国际服不变 on the same side.
    r'|(?<!日服)(?<!国际服)[、，,]\s*(?=(?:(?:双服|两服)(?:共用|通用)?\s*[:：]\s*)?'
    r'(?:[\w《》]{2,36}?)?(?:日服|国际服)\s*[:：]?\s*'
    r'[\w《》]{0,36}?' + _REPLACEMENT + r'\s*' + _DAY + ')'
    r'|[,，]\s*(?=(?:日服|国际服)\s*[:：]?\s*(?:'
    + _CORRECTION.pattern + '|' + _POST_LIMIT.pattern +
    r'|[^，,。;；!！\n]{0,40}?(?:' + _VOID_HEADING.pattern + '|' + _DENIAL.pattern + '|' + _SUSPENDED.pattern +
    r'|' + _REPLACEMENT + r'\s*' + _DAY +
    r'|(?:' + _MEASURE + '|' + _ACTION + r'(?:时间|时刻|日期)?)' + _REPLACEMENT + ')))')


def _claim_key(value):
    return re.sub(r'[\s:的]', '', _normalize_label(value))


# A named schedule can be written with the time on either side of the
# action. Keep the subject and the action together when matching updates.
_SCHEDULE = re.compile(r'(?P<subject>[\w《》]{2,36}?)(?P<action>' + _ACTION + r')(?:时间|时刻|日期|计划)?$')
_HOUR = (r'(?:凌晨|早上|上午|中午|下午|晚上)?(?:2[0-3]|[01]?\d)'
         r'(?:(?:点|时)(?:整|半|[0-5]?\d分)?|[:：][0-5]\d)')
_WHEN = re.compile(r'(?:(?:' + _DAY + r'|每天|每日|每晚|每早)(?:\s*' + _HOUR + r')?|' + _HOUR + ')')
_UNCHANGED = re.compile(r'[,，]\s*其[他余](?:安排|时间|内容)不变$')
_TIME_QUERY = re.compile(r'几[点时号]|哪天|什么时候|何时|时间|日期|时刻')


# A pair of deadlines can share a subject. A second subject, if
# supplied, always wins. Never borrow it from a task label or model.
_DEADLINE = re.compile(
    r'(?P<title>[\w《》]{0,32}?)(?P<verb>报名|申请|购买|领取(?:奖励)?|使用|兑换|参与)截止(?:时间|日期|时刻)?')
_DEADLINE_VALUE = re.compile(_DEADLINE.pattern + r'(?:[为是]\s*' + _WHEN.pattern +
                             r'|(?:尚|暂)?未(?:公布|确定|确认))$')


_DATED_SERVERS = re.compile(
    r'(?P<one>日服|国际服)\s*[与和及、]\s*(?P<two>日服|国际服)'
    r'(?P<field>[\w《》]{2,36}?' + _ACTION + r'(?:时间|日期|时刻)?)分别[为是]\s*')
_DATE_PAIR = re.compile(r'(' + _WHEN.pattern + r')\s*、\s*(' + _WHEN.pattern + r')(.*)')


def _server_date(sentence, server):
    # Match both subjects and both complete dates in their source order.
    # A later correction must only retire the date for that server.
    row = _DATED_SERVERS.match(sentence)
    if not row:
        return sentence
    wanted = {'jp': '日服', 'intl': '国际服'}.get(server)
    if (not wanted or row['one'] == row['two'] or _REGION.search(row['field'])
            or _NAMED_LIST.search(row['field'])):
        return ''
    dates = _DATE_PAIR.fullmatch(sentence, row.end())
    if not dates or dates[3] and not (dates[3].startswith((',', '，'))
                                     and _POST_LIMIT.match(dates[3][1:].strip())):
        return ''
    value = dates[1] if row['one'] == wanted else dates[2]
    return wanted + '：' + row['field'] + '为' + value + dates[3]


def _parallel_dates(sentence):
    """Split complete parallel dates before considering any corrections."""
    if sentence.count('截止') != 2 or not re.search(r'[,，]', sentence):
        return (sentence,)
    parts = re.split(r'[,，]\s*', sentence)
    if len(parts) != 2:
        return (sentence,)
    left, right = (_DEADLINE_VALUE.fullmatch(part) for part in parts)
    if not left or not left['title']:
        return (sentence,)
    if not right:
        # The second field can name a non-date. It must not inherit
        # the first date as a value, or prevent that date being quoted.
        invalid = _DEADLINE.match(parts[1])
        if invalid and re.fullmatch(r'[为是]\s*\d+(?:\.\d+)?点(?:数|券|加成)', parts[1][invalid.end():]):
            return (parts[0],)
        return (sentence,)
    if not right['title']:
        parts[1] = left['title'] + '：' + parts[1]
    return parts


def _schedule_name(value):
    _, body = _scope_parts(_normalize_label(value))
    name = re.sub(r'^(?:更正:|勘误:)?(?:' + _BOTH.pattern + r'|日服|国际服)?', '', body)
    # “A原定于11月9日开放” and “A11月9日开放计划” name the same event.
    name = re.sub(r'(?:原定|预计|计划)?于?(?:' + _WHEN.pattern + ')', '', name)
    name = re.sub(r'(?:已(?:经)?|现已)?(?:调整|更正|改)?[为是]$', '', name)
    if _BOTH.match(body):
        name = re.sub(r'[均都]$', '', name)
    field = _SCHEDULE.fullmatch(_claim_key(name))
    return field['subject'] + field['action'] if field else ''


def _same_schedule(name, sentence):
    # Do not treat a duration, unrelated points, or a neighbouring
    # event in a multi-field sentence as the changed date.
    return (_SCHEDULE.fullmatch(name) and _WHEN.search(sentence)
            and (event := _schedule_name(name)) and event == _schedule_name(sentence))


def _fact_scope(sentence, section):
    titles = _QUOTED_WORK.findall(section) or _QUOTED_WORK.findall(sentence)
    modes = [name for part in [*section.splitlines(), sentence] for name in _MODE.findall(part)]
    headings = [part for part in section.splitlines()
                if not (_SCOPE_LINE.fullmatch(part) or _MODE.match(part) or _QUOTED_WORK.search(part))]
    return frozenset(titles), frozenset(modes), frozenset(headings)


def _withdraws(withdrawal, sentence, section, question, *, explicit_owner=False):
    name, scope = withdrawal
    key = _claim_key(sentence)
    if '恢复' in key and (recovery := _RECOVERY_EFFECT.fullmatch(_normalize_label(sentence))):
        # The same owner's bare amount must also respect a withdrawn effect.
        owner = _claim_key(recovery[1])
        if name in ('效果', owner + '效果') or re.fullmatch(re.escape(owner) + r'恢复(?:量|数值)?(?:仍然?)?', name):
            key = name
    # A change to the amount does not amend a separately stated cap.
    if (name.endswith(_MEASURES) and name in key
            and name not in key.replace(name + '上限', '').replace(name + '下限', '')):
        return False
    if (name not in key and not (name == '奖励' and _AWARD_SLOT.search(sentence))
            and not (name in ('截止时间', '截止日期', '结束时间', '结束日期')
                     and (due := _DATE_SLOT.search(sentence)) and due['name'][:2] == name[:2])
            and not _same_schedule(name, sentence)
            and not any(name in _claim_key(part) + key for part in section.splitlines())):
        return False
    # A correction with no local qualifier can apply across sections, but
    # an explicitly different work or mode cannot revoke this statement.
    target = _fact_scope(sentence, section)
    if any(a and b and a.isdisjoint(b) for a, b in zip(scope[:2], target[:2])):
        return False
    if name.endswith('兑换上限'):
        # The same item may occur in two distinct activity sections.
        changed, original = ({h for h in headings if _NOTICE_OWNER.fullmatch(h)}
                             for headings in (scope[2], target[2]))
        if changed and original and changed.isdisjoint(original):
            return False
    # Ordinary headings (e.g. table vs appendix) are not scopes unless
    # the question identifies one as the otherwise implicit subject.
    if scope[2] and not explicit_owner:
        for heading in target[2]:
            if heading in question and heading not in scope[2] and _claim_key(heading) not in name:
                return False
    return True


def _current_value(sentence):
    # Normalize only a self-contained replacement for field matching. The
    # outward quote still has to preserve the original verb and any scope.
    if '为' not in sentence or not re.search(r'(?:更正|调整|改|变|目前|现在|现|应)为', sentence):
        return sentence
    _, claim = _scope_parts(sentence)
    change = _REVISED_FACT.match(re.sub(r'^(?:更正|勘误)[:：] *', '', claim))
    if (change and _NUMBER.search(change['value']) and _WHEN.fullmatch(_UNCHANGED.sub('', change['value']))
            and _schedule_name(change['name'])):
        return sentence.removesuffix(claim) + change['name'] + '为' + change['value']
    if (change and change['name'].rstrip().endswith(_MEASURES)
            and re.fullmatch(_MEASURE_VALUE + r'(?:[,，](?:仅限|只限)[\u4e00-\u9fff]{1,12})?', change['value'])):
        return sentence.removesuffix(claim) + change['name'] + '为' + change['value']
    return sentence


_MEASURE_VALUE = r'[+-]?\d+(?:\.\d+)?\s*[%％倍点]'
_REGIONAL_PAIR = re.compile(
    r'(日服|国际服)[:： ]*(\w{1,24}' + _MEASURE + r')([为是]\s*' + _MEASURE_VALUE + r')'
    r'[,，]\s*(日服|国际服)[:： ]*([为是]\s*' + _MEASURE_VALUE + r')'
    r'(?=$|[,，])')
_INDEPENDENT_VALUE = re.compile(
    r'(?P<field>\w{1,32}?' + _MEASURE + r')\s*(?:[为是]|' + _REPLACEMENT + r')\s*' + _MEASURE_VALUE)


def _denied_measure(current, section):
    # A bare regional denial can qualify a shared amount across an
    # unrelated sentence, but never across a second regional subject.
    target = None
    for i in range(len(current) - 1, -1, -1):
        part, heading = current[i]
        if heading != section:
            break
        if _BOTH.match(part) or _INLINE_BOTH.search(part):
            plain = _BOTH.sub('', part, count=1).lstrip('的:： ')
            fact = _INDEPENDENT_VALUE.fullmatch(re.sub(r'[均都](?=[为是])', '', plain, count=1))
            if target or not fact:
                return None
            target = i, _claim_key(fact['field'])
            if i == len(current) - 1:
                return target
        elif _REGION.search(part) or _BOTH.search(part) or re.search(_MEASURE, part):
            return None
    return target


def _measure_label(label, question=''):
    if not label.endswith('数值'):
        return label
    core = label[:-2].removesuffix('的')
    if not core.endswith(('加成', '倍率')):
        return label
    if not question:
        return core
    # Never let a shorter label turn a different modifier into this field.
    field = _claim_key(_REGION.sub('', _BOTH.sub('', core)))
    query = _REGION.sub('', _BOTH.sub('', question))
    request = re.escape(field) + r'(?:数值)?(?:(?:各自?|分别)?[是为有]?(?:多少|几倍))?[?。]*'
    return core if any(re.fullmatch(request, _claim_key(part.removeprefix('比较')))
                       for part in _asked_items(query)) else label


def _parallel_values(sentence, question=None, changed=''):
    # A changed field may share a sentence with a separate, untouched
    # measure. Only split values whose names are independently known.
    if not re.search('[，,、]', sentence):
        return (sentence,)
    scope, body = _scope_parts(sentence)
    if not scope and (region := _REGION.match(body)):
        scope, body = region[0], body[region.end():]
    if _REGION.search(body):
        return (sentence,)
    parts = [s.strip() for s in re.split('[，,、]', body)]
    # Treat only independently identified dates as calendar entries.
    # Maintenance dates qualify corrections but never supply a deadline.
    if (any(_CALENDAR_FIELD.fullmatch(part) for part in parts)
            and all(_CALENDAR_FIELD.fullmatch(part) or _AUX_DATE.fullmatch(part) for part in parts)):
        if not scope and (shared := _BOTH.match(parts[0])):
            scope, parts[0] = shared[0], parts[0][shared.end():]
        return [scope + '：' + part if scope else part for part in parts]
    if question is None or '、' in body:
        return (sentence,)
    for part in parts:
        item = _INDEPENDENT_VALUE.fullmatch(part)
        if not item or (item['field'] != changed and item['field'] not in question):
            return (sentence,)
    return [scope + '：' + part if scope else part for part in parts]


_ZONE = r'(?:\s*[(（](?:北京|日本|当地|东京|服务器|本地)时间[)）])?'
_DATE_VALUE = _WHEN.pattern + _ZONE
# Consume both ends of a clock interval. The second endpoint must not
# survive the split as an independent amount in points.
_CLOCK_END = r'(?:[至到~～〜–—-](?:' + _CLOCK.pattern + r')?' + _HOUR + _ZONE + r')?'
_NOTICE_STAMP = re.compile(
    r'(?:(?:' + _DAY + r'|\d{4}[-./]\d{1,2}[-./]\d{1,2})(?:\s*' + _HOUR + r')?|\d{1,2}:[0-5]\d)' + _ZONE + _CLOCK_END, re.I)
_EFFECT_CLOCK = re.compile(
    r'(?:^|[(为是于:]|每天|每日|' + _CLOCK.pattern + r')' + _HOUR + _ZONE + _CLOCK_END, re.I)
_NOTICE_ACTION = re.compile(r'公告|通知|维护|检修|日期|时间|时刻|公布|发布|调整|更新|变更|开放|生效|上线|开始|结束')
_PUBLICATION = re.compile(r'公告|通知|通告|公示|公布|发布|公开|维护|检修|说明|日期|(?:更新|上线|实装)时间')
_EFFECT_VALUE = re.compile(r'\d+(?:\.\d+)?\s*(?:[%％倍点次层秒]|分钟|小时|回合)|(?:为|是|使|让|令)\s*\w{2,}')
_PRIZE = r'[\w·]{1,24}?\s*\d+\s*(?:枚|张|个|次|份|点|颗|件)'
_DEFER = r'(?:现已|已经|现|已)?(?:延期|延后|推迟|提前|延长)(?:至|到)'
_AMENDMENT = re.compile(
    r'^(?:(?:更正|勘误|更新)[:：]\s*)?(?:[本该](?P<item>任务|委托|活动|挑战)的?)?'
    r'(?:(?:此前|前述|上述|以上|原有|原来|原)的?)?(?:(?:(?P<reward>奖励)|(?P<time>(?:截止|结束)(?:时间|日期)?))(?:说明)?'
    r'(?:' + _REPLACEMENT + r'|' + _DEFER + r'|(?P<void>' + _RETRACTION + r'|待定|未公布))|' + _DEFER + r')'
    r'(?P<value>.*)$')
_AWARD_SLOT = re.compile(r'(?:奖励\s*[为是:：]|完成后可?获得)\s*(?P<value>' + _PRIZE + r')(?=$|[,，])')
_DATE_SLOT = re.compile(r'(?P<old>原定)?(?P<name>(?:截止|结束)(?:时间|日期)?)\s*[为是:：]?\s*'
                        r'(?P<value>' + _DATE_VALUE + r')(?=$|[,，])')


_NOTICE_OWNER = re.compile(
    r'(?:(?:日服|国际服)\s*[:：]?\s*)?(?:[\w]{1,24}|「[^」\n]{1,40}」|“[^”\n]{1,40}”|《[^》\n]{1,40}》)'
    r'(?:任务|委托|活动|挑战)的?')
_CALENDAR_FIELD = re.compile(
    _NOTICE_OWNER.pattern + r'(?:开始|截止|结束)(?:时间|日期)?\s*[为是:：]?\s*' + _DATE_VALUE)


def _notice_fields(statements, server):
    """Keep the owner on both facts, and the scope of a whole-sentence withdrawal."""
    pending = ()
    for sentence, section in statements:
        if pending:
            heading, claim = _scope_parts(sentence)
            prior = _PREVIOUS_FACT.match(claim)
            applies = section == pending[0][1]
            if applies and prior and prior['group'] is None:
                # The source was one sentence. A withdrawal of "the previous
                # statement" must retire both fields before we separate them.
                target = {'jp': '日服', 'intl': '国际服'}.get(server)
                if target and _REGION.fullmatch(heading) and heading != target:
                    yield from pending
                pending = ()
                continue
            if applies and _POST_LIMIT.match(claim):
                for text, area in pending:
                    yield _with_followup(text, sentence, '', server)[0], area
                pending = ()
                continue
            yield from pending
            pending = ()
        owner = _NOTICE_OWNER.match(sentence)
        if owner and (award := _AWARD_SLOT.match(sentence, owner.end())):
            sep = re.match(r'[,，]\s*', sentence[award.end():])
            if sep and (due := _DATE_SLOT.fullmatch(sentence, award.end() + sep.end())):
                pending = ((sentence[:award.end()], section), (owner[0] + due[0], section))
                continue
        yield sentence, section
    yield from pending


def _amend_entry(current, section, region, update, suffix):
    """An adjacent correction can retire one field without retiring its neighbours."""
    explicit = _NAMED_ENTRY.search(section)
    pattern = _AWARD_SLOT if update['reward'] else _DATE_SLOT
    for index in range(len(current) - 1, -1, -1):
        previous, area = current[index]
        if not previous or area != section:
            break
        prior_regions = set(_REGION.findall(previous))
        if region and prior_regions and prior_regions != {region}:
            break
        if update['item'] and update['item'] not in area + previous:
            break
        matches = list(pattern.finditer(previous))
        if not matches:
            # Two independent fields can be adjacent without a heading. Do
            # not skip past a different named notice to reach the old one.
            owner = _NOTICE_OWNER.match(previous)
            sibling = (owner and index and current[index-1][0].startswith(owner[0])
                       and (_DATE_SLOT if update['reward'] else _AWARD_SLOT).match(previous, owner.end()))
            if (sibling or _REDEMPTION.match(_scope_parts(previous)[1])
                    or explicit and (_DATE_SLOT.search(previous) or _AWARD_SLOT.search(previous))):
                continue
            break
        if update['time'] and any(slot['name'][:2] != update['time'][:2] for slot in matches):
            break
        value = update['value'].strip()
        valid = (len(matches) == 1 and suffix is not None and not update['void']
                 and not _UNRESOLVED.search(value) and not _DENIAL.search(value)
                 and re.fullmatch(_PRIZE if update['reward'] else _DATE_VALUE, value))
        # Retain literal units, time zones and other conditions. If the new
        # value is unclear, the old value is no longer evidence either.
        def replace(slot):
            if not valid:
                return ''
            start = slot.start() if update['reward'] else slot.start('name')
            return previous[start:slot.start('value')] + value + suffix
        text = pattern.sub(replace, previous).strip('，, ')
        if valid and region and not prior_regions:
            text = region + '：' + text
        current[index] = text, area
        return index
    return None


def _notice_update(current, section, sentence, claim, server):
    if sentence == claim and (prefix := _REGION.match(claim)):
        claim = claim[prefix.end():].lstrip()
    if not _AMENDMENT.match(claim):
        return None
    heading = sentence.removesuffix(claim)
    region = _REGION.search(heading)
    region = region[0] if region and not _BOTH.search(heading) else ''
    if region and region != {'jp': '日服', 'intl': '国际服'}.get(server):
        # A correction for the other server must not replace the shared
        # default, nor make a following withdrawal target this server.
        return set() if server in ('jp', 'intl') else None
    # Keep restrictions with their new value. A cancelled, ambiguous or
    # contradictory change cannot establish either the old or the new value.
    changes = {}
    unchanged = set()
    key = None
    for part in re.split(r'[,，]\s*', claim):
        update = _AMENDMENT.fullmatch(part)
        if update:
            key = '奖励' if update['reward'] else '时间'
            changes[key] = (update, None if key in changes else '')
        elif key is None:
            return None
        elif part in ('截止时间不变', '结束时间不变', '奖励不变'):
            unchanged.add('奖励' if part == '奖励不变' else '时间')
        elif part not in ('其余不变', '其余内容不变'):
            update, suffix = changes[key]
            changes[key] = (update, suffix + '，' + part if suffix is not None and _POST_LIMIT.match(part) else None)
    changed = set()
    for name, (update, suffix) in changes.items():
        index = _amend_entry(current, section, region, update, None if name in unchanged else suffix)
        if index is not None:
            changed.add(index)
    return changed or None


# A date exception may refer to the preceding deadline without repeating
# its owner. A trailing "other region unchanged" is not another correction.
_REGIONAL_DATE = re.compile(
    r'(?:(?:双服|两服)(?:共用|通用)?\s*[:：]\s*)?'
    r'(?P<region>日服|国际服)\s*[:：]?\s*(?P<owner>' + _NOTICE_OWNER.pattern + r'|[\w《》]{2,36}?)??'
    r'(?P<field>(?:截止|结束)(?:时间|日期)?)?(?:' + _REPLACEMENT + r')\s*'
    r'(?P<date>' + _DATE_VALUE + r'|\d{1,2}\s*月\s*\d{1,2}\s*[日号])'
    r'(?P<restriction>[（(][^()（）\n]{1,40}[）)])?(?:[,，、]\s*(?P<same>日服|国际服)不变)?$')


# Bare event names have no mandatory suffix. Only a literal time field
# can end such a name. Substrings of a longer name are not aliases.
def _date_owner(text):
    _, text = _scope_parts(text)
    due = _DATE_SLOT.search(text)
    if not due:
        return ''
    title = text[:due.start()].strip()
    prefix = _BOTH.match(title) or _REGION.match(title)
    if prefix:
        title = title[prefix.end():].lstrip(' ：:')
    return title if _NOTICE_OWNER.fullmatch(title) or re.fullmatch(r'[\w《》]{2,36}', title) else ''


# An auxiliary date in an announcement makes a bare change ambiguous.
# It cannot establish a second event, or supply a replacement deadline.
_AUX_DATE = re.compile(
    r'(?P<title>[\w《》「」“”]{0,36}?)(?:维护|检修|兑换|领取|领奖|报名|申请|购买|使用)'
    r'(?:开始|结束|截止|开放|关闭)?(?:时间|日期|时刻|日)?\s*[为是:：]?\s*' + _DATE_VALUE + r'$')


def _date_key(title):
    # An event notice and its correction can differ by the generic suffix.
    # Keep standalone “活动” distinct from a missing subject.
    name = _normalize_label(title).removesuffix('的')
    return name.removesuffix('活动') or name


def _auxiliary_for(title, owner):
    return _date_key(title) in ('', '活动', '系统', _date_key(owner))


def _auxiliary_date(text, owner='', *, calendar=False):
    _, body = _scope_parts(text)
    match = _AUX_DATE.fullmatch(body)
    return match and (calendar or _auxiliary_for(match['title'], owner))


def _other_deadline(part, previous, region):
    prior, last = _DATE_SLOT.search(part), _DATE_SLOT.search(previous)
    return (prior and last and prior['name'][:2] == last['name'][:2]
            and not (set(_REGION.findall(_BOTH.sub('', part))) - {region})
            and not _AUX_DATE.fullmatch(_scope_parts(part)[1])
            and (name := _date_owner(part)) and _date_key(name) != _date_key(_date_owner(previous)))


def _calendar_schedule(line):
    return _WHEN.search(line) and (_NOTICE_OWNER.match(line) or _schedule_name(line))


def _calendar_aside(line):
    # A reminder carries no date or new subject. A different schedule,
    # server or heading must still interrupt the calendar.
    return bool(line and not line.startswith('#') and not _WHEN.search(line)
                and not _REGION.search(line) and not _NOTICE_OWNER.search(line)
                and not _schedule_name(line) and not _SCOPE_LINE.fullmatch(line))


def _conflicting_deadline(current, section, region, previous):
    # A reminder may separate an event calendar from a bare correction.
    # Look through it only to detect ambiguity, never to attach a new date.
    start = len(current) - 2
    detached = not _DATE_SLOT.search(previous)
    if detached:
        while start >= 0 and _calendar_aside(previous):
            previous, area = current[start]
            if area != section:
                return False
            start -= 1
        if not _date_owner(previous) or set(_REGION.findall(_BOTH.sub('', previous))) - {region}:
            return False
    for index in range(start, -1, -1):
        earlier, area = current[index]
        if area != section or not earlier:
            break
        # _notice_fields also splits a reward and its deadline into two
        # statements. Across a gap, that deadline belongs to its own notice.
        if detached and index and current[index - 1][1] == section:
            award = current[index - 1][0]
            owner = _date_owner(earlier)
            if owner and award.startswith(owner) and _AWARD_SLOT.fullmatch(award, len(owner)):
                break
        if any(_other_deadline(part, previous, region) for part in re.split(r'[,，]\s*', earlier)):
            return True
    return False


def _regional_date(change, section, current, withdrawn, server):
    region = change['region']
    other = (server == 'jp' and region == '国际服') or (server == 'intl' and region == '日服')
    previous = current[-1][0] if current and current[-1][1] == section else ''
    owner, field = change['owner'], change['field']
    if owner and not field and _schedule_name(owner):
        # A named start, release or other action has its own correction path.
        return change[0][:change.end('date')]
    # A shared heading qualifies the announcement, not its event name.
    shared = _BOTH.match(previous)
    if shared:
        previous = _scope_parts(previous)[1]
    start = _NOTICE_OWNER.match(previous)
    due = start and _DATE_SLOT.match(previous, start.end())
    ambiguous = not owner and _conflicting_deadline(current, section, region, previous)
    if due and not ambiguous and all(_POST_LIMIT.match(part) for part in
                                     re.split(r'[,，]\s*', previous[due.end():])[1:]):
        prior_region = None if shared else _REGION.match(previous)
        subject = _date_owner(previous)
        if ((not owner or _date_key(owner) == _date_key(subject))
                and (not field or field[:2] == due['name'][:2])
                and (not prior_region or prior_region[0] == region)):
            # Only a local, unambiguous deadline can supply an omitted name.
            # Preserve both the original date field and the new time zone.
            if not other and (region == change['same'] or change['restriction']
                              or not re.fullmatch(_DATE_VALUE, change['date'])):
                current.pop()
            elif not other:
                prefix = previous[due.start('name'):due.start('value')]
                current[-1] = region + '：' + subject + prefix + change['date'] + previous[due.end():], section
            elif not prior_region:
                current[-1] = _region_quote(current[-1][0], server), section
            return ''
    if owner and field and not change['restriction']:
        return change[0][:change.end('date')]
    # Unanchored corrections cannot certify a new date. They can invalidate
    # an old deadline, including one from a different visible passage.
    terms = (field[:2],) if field else ('截止', '结束')
    if withdrawn is not None:
        for term in terms:
            withdrawn.add(((term, _fact_scope(change[0], section)), other, owner))
    if not other:
        # An isolated date is not proof of which deadline changed.
        # Retire possible dates within the notice, keeping other clauses.
        candidates = []
        qualifiers = set()
        for index in range(len(current) - 1, -1, -1):
            text, area = current[index]
            if not text or area != section:
                if not owner:
                    break
                if not text or not any(_withdraws((term, _fact_scope(change[0], section)),
                                                   text, area, '', explicit_owner=True) for term in terms):
                    continue
            if set(_REGION.findall(_BOTH.sub('', text))) - {region}:
                continue
            parts = re.split(r'[,，]\s*', text)
            for i in range(len(parts) - 1, -1, -1):
                part = parts[i]
                if owner and _date_key(owner) != _date_key(_date_owner(part)):
                    continue
                aux = _AUX_DATE.fullmatch(_scope_parts(part)[1])
                if aux:
                    qualifiers.add(aux['title'])
                    continue
                due = _DATE_SLOT.search(part)
                if due and due['name'][:2] in terms:
                    candidates.append((index, i, parts))
                elif not candidates and not owner and not field and _calendar_schedule(part):
                    # A bare change immediately after a start may refer to
                    # that start. A start between two deadlines selects neither.
                    return ''
        # An intervening schedule can make a bare correction ambiguous.
        # Its title cannot select one event out of a shared calendar.
        subjects = {_date_owner(parts[i]) for _, i, parts in candidates}
        if qualifiers and not ambiguous:
            # A separate event's maintenance can distinguish a single
            # unrelated deadline, but cannot resolve a calendar of several.
            if len(subjects) == 1 and not any(_auxiliary_for(title, subject)
                                              for title in qualifiers for subject in subjects):
                return ''
        elif not ambiguous and len(subjects) > 1:
            return ''
        for index, i, parts in candidates:
            parts[i] = ''
            current[index] = '，'.join(filter(None, parts)), section
    return ''


def _current_statements(statements, server, withdrawn, question, label=''):
    """A named withdrawal can invalidate an earlier, non-adjacent fact."""
    current = []
    rescheduled = []
    named_dates = []
    amended = None
    values = ((part, h) for text, h in statements for part in _parallel_values(text, question))
    for sentence, section in values:
        last_update, amended = amended, None
        # An event name may precede its server in a correction.
        body = _scope_parts(sentence)[1] if _BOTH.match(sentence) else sentence
        if _REGION.search(body) and not _REGION.match(body) and (named := re.fullmatch(
                r'([\w《》]{2,36}?)\s*(日服|国际服)\s*[:：]?\s*'
                r'((?:(?:截止|结束)(?:时间|日期)?)?(?:' + _REPLACEMENT + r').+)', body)):
            if not _REGION.search(named[1]) and _REGIONAL_DATE.fullmatch(named[2] + named[1] + named[3]):
                sentence = named[2] + named[1] + named[3]
        if date := _REGIONAL_DATE.fullmatch(sentence):
            sentence = _regional_date(date, section, current, withdrawn, server)
            if date['owner'] and (date['field'] or not sentence):
                named_dates.append((date, _fact_scope(date[0], section)))
            if not sentence:
                continue
        elif named_dates and (due := _DATE_SLOT.search(sentence)):
            # A named correction can precede the old calendar. Keep different
            # fields, other events and the unaffected server independent.
            owner = _date_key(_date_owner(sentence))
            regions = set(_REGION.findall(_BOTH.sub('', sentence)))
            if any(owner == _date_key(update['owner']) and not (regions - {update['region']})
                   and (not update['field'] or update['field'][:2] == due['name'][:2])
                   and _withdraws((due['name'][:2], scope), sentence, section, question, explicit_owner=True)
                   and server != ('intl' if update['region'] == '日服' else 'jp')
                   for update, scope in named_dates):
                continue
        _, claim = _scope_parts(sentence)
        if current:
            amended = _notice_update(current, section, sentence, claim, server)
            if amended is not None:
                continue
        # "Unused items are forfeited" states an outcome. It does not
        # withdraw the rule that describes that outcome.
        disposition = _DISPOSITION.match(claim)
        prior = _PREVIOUS_FACT.match(claim)
        correction = prior or _REVOKES_FACT.search(claim, disposition.end() if disposition else 0)
        # A named change retires earlier values, including in other
        # visible passages. Bare amendments qualify the adjacent claim.
        if not correction and not _CORRECTION.match(claim):
            correction = _REVISED_FACT.match(re.sub(r'^(?:更正|勘误)[:：] *', '', claim))
        if not correction:
            correction = _REGION_LIMIT.fullmatch(claim)
        denial = _DENIAL.search(claim)
        if not denial and label.endswith('效果') and '恢复' in claim:
            denial = _UNRESOLVED.search(claim)
        if not denial and (not _POST_LIMIT.match(claim) or _SUSPENDED.fullmatch(claim)):
            denial = _SUSPENDED.search(claim)
        # A ban can withdraw a cap only for the exact item and region.
        # Keep conditional clauses and questions out of this rule.
        if not correction and label.endswith('兑换上限') and (ban := _EXCHANGE_BAN.fullmatch(sentence)):
            item = _EXCHANGE_REGION.sub('', _BOTH.sub('', label[:-4])).removeprefix('的').removesuffix('的')
            item, subject = _normalize_label(item), _normalize_label(ban[1])
            if denial and denial[0] in ('并非', '不是') and subject.endswith(denial[0]):
                # Negating a prohibition neither withdraws nor supplies a count.
                continue
            if not denial and item == subject:
                denial = ban
                claim = sentence[ban.start(1):]
            elif (not denial and item and (
                    subject.endswith(item) or item.endswith(subject) or subject.startswith(item)
                    or (item[-1] in '卡牌券币石' and subject.endswith(item[-1])))
                    and not _RESTRICTION.search(subject) and not _PREDICATE.search(subject)
                    and not _SUBJECT.match(subject) and not _NUMBER.search(subject) and '有' not in subject):
                # Distinct item names do not qualify the previous cap.
                # Keep account, timing and ownership conditions attached.
                continue
        if correction or denial:
            scopes = set(_REGION.findall(sentence))
            other = scopes == ({'国际服'} if server == 'jp' else {'日服'} if server == 'intl' else None)
            if correction and correction.re is _REGION_LIMIT:
                # A positive limit removes the *other* region. A note
                # naming incompatible regions establishes neither.
                other = scopes == ({'日服'} if server == 'jp' else {'国际服'} if server == 'intl' else None)
            if prior:
                name = ''
            elif denial and denial.re is _EXCHANGE_BAN:
                name = _claim_key(denial[1] + '兑换上限')
            else:
                name = _claim_key((correction['name'] or '') if correction else claim[:denial.start()])
                if correction and not name and correction.start():
                    # A trailing “现已撤回” refers to this clause's earlier
                    # figure, not an unrelated preceding sentence.
                    before = _PREVIOUS_AMOUNT.fullmatch(claim[:correction.start()].rstrip('，, '))
                    if before:
                        name = _claim_key(before['name'])
                # The server is a restriction on the withdrawal, not part
                # of its subject, with or without a heading delimiter.
                name = re.sub(r'^(?:日服|国际服)', '', name)
                name = re.sub(r'^(?:此前|前述|上述|该)', '', name)
                name = re.sub('(' + _MEASURE + r')(?:规则|说法|数据|数值|说明)$', r'\1', name)
            if (not name and not correction and len(scopes) == 1
                    and _DENIAL.fullmatch(_REGION.sub('', claim).strip())
                    and (target := _denied_measure(current, section))):
                index, field = target
                if other:
                    current[index] = _region_quote(current[index][0], server), section
                    continue
                current.pop(index)
                # A shorter name must not revoke another requested subject.
                if field != _claim_key(_measure_label(_REGION.sub('', _BOTH.sub('', label)))):
                    continue
                name = field
            name = re.sub(r'^(?:随后|后来|之后)(?:日服|国际服)?(?=截止|结束|奖励)|^原(?=奖励|截止|结束)', '', name)
            name = re.sub(r'(奖励|(?:截止|结束)(?:时间|日期)?)说明$', r'\1', name)
            # A restriction followed by a cancellation cannot be discarded
            # while leaving its qualified claim behind.
            if name and current and current[-1][1] == section and _POST_LIMIT.match(claim):
                current.pop()
            withdrawal = name, _fact_scope(sentence, section)
            date_owner = date['owner'] if date and date['field'] else None
            if date_owner:
                # Owner equality is checked separately, including an optional 活动 suffix.
                withdrawal = date['field'][:2], withdrawal[1]
            if name and withdrawn is not None:
                withdrawn.add((withdrawal, other, date_owner))
            if other:
                continue
            regional = len(scopes) == 1 and name and name == _claim_key(_REGION.sub('', _BOTH.sub('', label)))
            if name:
                schedule = _schedule_name(name)
                dated = schedule and _current_value(sentence) != sentence
                # named_dates already checks later deadlines by exact owner.
                # A field-only withdrawal here would also erase other events.
                if (schedule and not date_owner) or regional:
                    rescheduled.append(withdrawal)
                current = [(part, h) for text, h in current for part in _parallel_values(text, question, name)
                           if date_owner and _date_key(_date_owner(part)) != _date_key(date_owner)
                           or not _withdraws(withdrawal, part, h, question, explicit_owner=bool(date_owner))
                           or dated and _current_value(part) != part]
            elif current and (correction or (denial and scopes)):
                # A plural reference withdraws the preceding group in this
                # section. A single reference only affects its neighbour.
                if prior and prior['group'] is not None:
                    while current and current[-1][0]:
                        current.pop()
                elif prior and last_update is not None:
                    # The preceding amendment updated its fields in place.
                    # Its last field need not be last in the original notice.
                    current = [row for i, row in enumerate(current) if i not in last_update]
                else:
                    # A scoped “not announced” or withdrawal may follow
                    # another server's condition on the same shared claim.
                    while (len(current) > 1 and current[-1][1] == section
                           and _POST_LIMIT.match(_scope_parts(current[-1][0])[1])):
                        current.pop()
                    if current[-1][1] == section:
                        current.pop()
            if correction and (correction.re is not _REVISED_FACT or _current_value(sentence) == sentence):
                continue
            if denial and regional:
                # A named denial can invalidate a figure, not supply a new one.
                continue
        current.append((sentence, section))
    if rescheduled:
        # A shared default may follow a regional exception in a table.
        # Never use it to reinstate a withdrawn value for that same field.
        current = [(s, h) for s, h in current if not _BOTH.search(s)
                   or _current_value(s) != s
                   or not any(_withdraws(update, s, h, question) for update in rescheduled)]
    return current


_NUMBERED = re.compile(r'^\d{1,3}[.、)）]\s*(?!\d)')
_LIST_HEADING = re.compile(r'^([\w《》]{2,32}(?:任务|委托|挑战|活动|奖励))[:：]$')


def _apply_group_limits(statements, server):
    """Apply an explicit group condition before selecting one of its items."""
    group = []
    for sentence, section in statements:
        if group and (not sentence or group[-1][1] != section):
            yield from group
            group = []
        heading, claim = _scope_parts(sentence)
        note = _GROUP_LIMIT.match(claim)
        if note and group:
            start = max(0, len(group) - 2) if re.search('[两二2][项条]', note[0]) else 0
            for i in range(start, len(group)):
                tail = claim[note.end():]
                if heading:
                    tail = heading + '：' + tail
                group[i] = _with_followup(group[i][0], tail, '', server)[0], section
        elif sentence:
            group.append((sentence, section))
        else:
            yield sentence, section
    yield from group


def _deadline_rows(text, uncertain=None):
    """Keep a rendered activity and its deadline in the same physical table row."""
    if not re.search(r'活动[^\S\n]*[:：]', text):
        return text

    def statement(line):
        cells = [re.sub(r'^(活动|(?:截止|结束)(?:日期|时间))\s+([:：])', r'\1\2', cell.strip())
                 for cell in re.split('[；;]', line)]
        while cells and not cells[-1]:
            cells.pop()
        events = [cell[3:].strip() for cell in cells if cell.startswith(('活动：', '活动:'))]
        dates = [cell for cell in cells if re.match(r'(?:截止|结束)(?:日期|时间)[:：]', cell)]
        if not events or not dates:
            return line
        name, field = events[0], dates[0][:4]
        if len(cells) == 2 and re.fullmatch(r'[\w《》]{2,24}', name) and not (_REGION.search(name) or _BOTH.search(name)):
            subject = name.removesuffix('活动') + '活动' + field
            due = re.fullmatch('(' + _DATE_VALUE + r')(?:[（(](.+)[）)])?', dates[0][5:].strip())
            if due and not due[2]:
                return subject + '为' + due[1]
            # An inline exception names this row. A separate, ownerless
            # correction must still pass the ordinary calendar checks.
            change = due and _REGIONAL_DATE.fullmatch(due[2])
            if (change and not change['owner'] and not change['field']
                    and change['same'] and change['region'] != change['same']):
                return (subject + '为' + due[1] + '。' + change['region'] + subject
                        + change[0][change.end('region'):])
        # Unsupported conditions can cast doubt on a second statement
        # for the same event, never supply a value from a different row.
        if uncertain is not None:
            uncertain.update((_date_key(event), date[:2]) for event in events for date in dates)
        return line

    return '\n'.join(statement(line) for line in text.split('\n'))


def _scoped_sentences(body, label):
    """Carry section scope through subordinate headings and blank lines."""
    ranking = False
    wants_ranking = bool(_RANKING.search(label))
    headings = {}
    sections = {}
    excluded_depth = 7
    intro = ''
    has_statement = False
    list_title = ''
    entry = entry_region = ''
    named_entries = _NAMED_ENTRY.search(body)
    if named_entries:
        body = re.sub(r'[,，]\s*(?=(?:日服|国际服)?' + _NAMED_ENTRY.pattern + ')', '。', body)
    # A stand-alone region followed by an adjacent condition qualifies
    # the preceding statement just like the in-line spelling.
    if '\n' in body:
        body = re.sub(r'((?:日服|国际服)[：:])[ \t]*\r?\n[ \t]*(?=' + _GROUP_LIMIT.pattern
                      + '|' + _POST_LIMIT.pattern + ')', r'\1', body)
        body = re.sub(r'(?m)^[ \t]*【(日服|国际服)】[ \t]*\r?\n[ \t]*(?=' + _POST_LIMIT.pattern + ')',
                      r'\1：', body)
    for line in body.splitlines():
        line = line.strip()
        # A line break before a restriction or withdrawal does not close a list.
        if (list_title and line and not _NUMBERED.match(line)
                and not (_POST_LIMIT.match(line) or _GROUP_LIMIT.match(line)
                         or _CORRECTION.match(line) or _PREVIOUS_FACT.match(_SENTENCE_BREAK.split(line, 1)[0]))):
            list_title = ''
            yield '', ''
        if not line:
            ranking = False
            continue
        heading = re.match(r'^(#{1,6})\s*(.*)', line)
        if heading:
            entry = entry_region = ''
            yield '', ''  # Do not join a correction across sections.
            depth = len(heading[1])
            headings = {k: v for k, v in headings.items() if k < depth}
            intro = ''
            has_statement = False
            title = heading[2].strip()
            sections = {k: v for k, v in sections.items() if k < depth}
            sections[depth] = title
            if depth <= excluded_depth:
                excluded_depth = depth if _VOID_HEADING.search(title) or (not wants_ranking and _RANKING.search(title)) else 7
            regions = set(_REGION.findall(title))
            if len(regions) == 1:
                headings[depth] = next(iter(regions))
            elif _BOTH.search(title) and re.search('共用|通用|一致|相同', title):
                headings[depth] = '双服共用'
            ranking = not wants_ranking and bool(_RANKING.search(title))
            continue
        if ranking or excluded_depth < 7:
            continue
        # A title can introduce either a whole list or just one numbered
        # row. Its following fields belong to that entry until the next one.
        if (_REGION.match(line) and not _LIST_HEADING.fullmatch(line) and named_entries
              and re.fullmatch(r'(?:日服|国际服)\w{0,12}(?:任务|委托|活动|挑战)(?:列表|一览|清单)?[:：]?', line)):
            if len(_REGION.findall(line)) == 1 and not _VOID_HEADING.search(line):
                yield '', ''
                entry = entry_region = list_title = ''
                intro = _REGION.match(line)[0]
                continue
        title = _LIST_HEADING.fullmatch(line)
        if title:
            yield '', ''
            entry = entry_region = ''
            list_title = title[1]
            continue
        if list_title and (_VOID_HEADING.search(list_title) or _RANKING.search(list_title)
                           or re.search('已过期|已取消|已下架|已撤销', list_title)):
            continue
        for sentence in _SENTENCE_BREAK.split(line):
            sentence = sentence.strip()
            # A regional exception still belongs to the named server. Let it
            # invalidate a shared default just like a standalone regional line.
            if contrast := _REGIONAL_CONTRAST.match(sentence):
                sentence = sentence[contrast.end():]
            if not sentence or (not wants_ranking and _RANKING.search(sentence)):
                continue
            if named_entries:
                names = _NAMED_ENTRY.findall(sentence)
                if names:
                    entry = names[0] if len(names) == 1 else ''
                    prefix = sentence.partition(entry)[0].strip() if entry else ''
                    entry_region = prefix if _REGION.fullmatch(prefix) else ''
                elif entry and re.match(r'^(?:日服|国际服)?\w{2,24}(?:任务|委托|活动|挑战)(?:奖励|截止|结束|$)', sentence):
                    entry = entry_region = ''
            # A postcondition after the assertion is part of that assertion.
            if _SCOPE_LINE.fullmatch(sentence) and not (
                    has_statement and _POST_LIMIT.match(sentence) and not sentence.endswith((':', '：'))):
                yield '', ''
                has_statement = False
                intro = sentence
                entry_region = ''
                continue
            scope = intro or headings.get(max(headings, default=0), '')
            if region := _REGION.match(entry_region or list_title):
                if _REGION.search(scope) and region[0] not in scope:
                    continue
                scope = region[0]
            if scope:
                regions = set(_REGION.findall(scope))
                named = set(_REGION.findall(sentence))
                if (regions and named and not named.issubset(regions)
                        and not (_POST_LIMIT.match(sentence) or _GROUP_LIMIT.match(sentence))):
                    continue
                if not named and not _BOTH.search(sentence):
                    sentence = scope.rstrip('：:') + '：' + sentence
            has_statement = True
            section = '\n'.join(sections.values())
            yield sentence, '\n'.join(filter(None, (section, list_title, entry)))
        ranking = not wants_ranking and bool(_RANKING.search(line))


_DEFAULT_CONTRAST = re.compile(
    r'^\d+(?:\.\d+)?\s*[%倍]\s*[是为]\s*(?:常规|通常|一般|默认|基础|标准)数?值\s*[,，]?\s*但(?:是)?\s*')


def _scope_parts(sentence):
    # In "旧版已改为：15%" and "仅限：满破的成员" the prefix carries
    # the meaning. Only peel off an actual region heading.
    prefix = re.match(r'^([^:：]+)[:：]\s*(.*)$', sentence)
    if prefix and _SCOPE_LINE.fullmatch(prefix[1]):
        return prefix[1], prefix[2]
    shared = _SHARED_PREFIX.match(sentence)
    if shared:
        return shared[0], sentence[shared.end():].lstrip('：: ')
    pair = _BOTH.match(sentence)
    if pair and _POST_LIMIT.match(sentence[pair.end():].lstrip('：: ')):
        return pair[0], sentence[pair.end():].lstrip('：: ')
    amendment = re.match(r'^(日服|国际服)\s*(.*)$', sentence)
    if amendment and (_CORRECTION.match(amendment[2]) or _POST_LIMIT.match(amendment[2])):
        return amendment[1], amendment[2]
    return '', sentence


_BARE_EXCEPTION = re.compile(
    r'(日服|国际服)[:： ]*(?:除外|例外|不适用|(?:[为是]|[:：](?=\s*' + _TIMER_AMOUNT + r'))\s*[+-]?\d+(?:\.\d+)?\s*(' + _CONTRAST_UNIT + ')' + _TIMER_NOTE + ')')


def _limited_default(fact, note, server):
    # An adjacent exception may cast doubt on a shared default. Never
    # promote a detached number to an independent field or approved proof.
    if not (_BOTH.match(fact) or _INLINE_BOTH.search(fact)):
        return None
    exception = _BARE_EXCEPTION.fullmatch(note)
    if not exception or (exception[2] and not fact.endswith(exception[2])):
        return None
    target = {'jp': '日服', 'intl': '国际服'}.get(server)
    return _region_quote(fact, server) if target and target != exception[1] else ''


def _with_followup(previous, sentence, label, server):
    """Return the qualified claim and whether it consumed the next sentence."""
    heading, tail = _scope_parts(sentence)
    correction = _CORRECTION.match(tail)
    if not correction and not _POST_LIMIT.match(tail):
        if _USE_LIMIT.match(tail) or (tail.endswith(('…', '...'))
                and re.match(_LIMIT_CONTEXT, tail)):
            # The end of the condition is ambiguous. Do not quote an unrestricted value.
            return '', False
        return previous, False
    if _SUSPENDED.search(tail):
        named = re.match(r'(\w{1,16}?' + _MEASURE + ')', tail)
        if named and named[0] not in previous:
            return previous, False
    scope = set(_REGION.findall(heading))
    if len(scope) == 1:
        title, claim = _scope_parts(previous)
        prior = set(_REGION.findall(title or previous))
        target = {'jp': '日服', 'intl': '国际服'}.get(server)
        requested = {target} if target else set(_REGION.findall(label))
        if len(requested) == 1:
            target, = requested
            # After a local exception a shared heading is no longer a
            # valid description of a standalone, single-region excerpt.
            if _BOTH.search(title):
                previous = target + '：' + claim
            if target not in scope:
                # Do not let the other server interrupt a later correction.
                return previous, True
        if len(prior) == 1 and scope.isdisjoint(prior):
            return previous, False
        if len(requested) != 1 and len(prior) != 1:
            # A shared answer must name the region of its exception.
            tail = sentence
    if correction:
        return '', False
    return previous + '，' + tail, True


_EXCLUDED_REGION = re.compile(r'不适用(?:于)?\s*(?:日服|国际服)|(?:日服|国际服)\s*除外')


def _fact_sentences(body, label, *, server='', original=False, withdrawn=None, question=''):
    # Read one sentence ahead: a correction invalidates a stale amount and
    # an adjacent restriction must be quoted together with its claim.
    previous, prior_section = '', ''
    exchange = label.endswith('兑换上限') and _NO_EXCHANGE.search(body)
    if exchange:
        # Split after an amount, never after an activity qualification.
        body = re.sub(r'(?<=[次枚张个份件])[,，]\s*(?=' + _EXCHANGE_BAN.pattern + ')', '。', body)
    statements = _scoped_sentences(body.strip() if original else _normalize_label(body), label)
    if '分别' in body and '日服' in body and '国际服' in body:
        statements = ((_server_date(s, server), section) for s, section in statements)
    if '截止' in label or '结束' in label:
        statements = ((part, section) for s, section in statements for part in _parallel_values(s))
    if '截止' in label and body.count('截止') > 1:
        statements = ((part, section) for s, section in statements for part in _parallel_dates(s))
    if ('奖励' in body or '获得' in body) and ('截止' in body or '结束' in body):
        statements = _notice_fields(statements, server)
    if _GROUP_LIMIT.search(body):
        statements = _apply_group_limits(statements, server)
    if (exchange or _VOID_HEADING.search(body) or _DENIAL.search(body) or _SUSPENDED.search(body)
            or label.endswith('效果') and '恢复' in body and _UNRESOLVED.search(body)
            or re.search(r'有误|错误|不实|现行规则|仅限|仅在|只在|只限|待定|延期|延后|推迟|提前|延长|' + _REPLACEMENT, body)):
        statements = _current_statements(statements, server, withdrawn, question, label)
    for sentence, section in statements:
        if _TIMED_FIELD.fullmatch(label[-4:]) and _TIMING_PENDING.search(sentence):
            sentence = _PENDING_TIMER.sub('', sentence)
        # Only a bare second predicate in this same sentence may reuse the
        # field. Keep the pair together until withdrawals have been applied.
        if (label.endswith(_MEASURES) and (pair := _REGIONAL_PAIR.match(sentence))
                and pair[1] != pair[4] and not _REGION.search(pair[2])
                and _claim_key(_measure_label(pair[2])) == _claim_key(
                    _measure_label(_REGION.sub('', _BOTH.sub('', label)), question))):
            # Do not leave a trailing restriction behind when projecting a pair.
            tail = sentence[pair.end():]
            if tail and (_REGION.search(tail)
                         or not all(_POST_LIMIT.match(p) for p in re.split(r'[,，]\s*', tail)[1:])):
                continue
            target = {'jp': '日服', 'intl': '国际服'}.get(server)
            sentence = '，'.join(area + '：' + pair[2] + value + tail
                                for area, value in ((pair[1], pair[3]), (pair[4], pair[5]))
                                if not target or area == target)
            if not original:
                sentence = _normalize_label(sentence)
        # A general default preceding a contrast is not the field's value.
        # The remaining claim has to supply its own name, amount and units.
        heading, claim = _scope_parts(sentence)
        focused = _DEFAULT_CONTRAST.sub('', claim)
        if focused != claim:
            sentence = (heading + '：' if heading else '') + focused
        if previous and prior_section == section:
            limited = _limited_default(previous, sentence, server)
            if limited is None:
                limited = _limited_default(sentence, previous, server)
            if limited is not None:
                previous = limited
                continue
        if previous:
            previous, consumed = _with_followup(previous, sentence, label, server)
            if consumed:
                # The source renderer joins clauses with a full-width comma.
                # Match them just like the same clauses on a single line.
                if not original:
                    previous = _normalize_label(previous)
                continue
        if previous:
            value = _current_value(previous)
            if not (_RETRACTED.search(value) or _EXCLUDED_REGION.search(value)):
                yield previous if original else value, prior_section
        previous, prior_section = sentence, section
    if previous:
        value = _current_value(previous)
        if not (_RETRACTED.search(value) or _EXCLUDED_REGION.search(value)):
            yield previous if original else value, prior_section


def _field_server(label, entity, server):
    """Use an explicit comparison column when the passage covers both servers."""
    if server in ('jp', 'intl'):
        return server
    regions = set(_REGION.findall(label))
    if len(regions) == 1:
        return 'jp' if '日服' in regions else 'intl'
    return (entity or {}).get('server') or server


def _paired_values(label, sentence, section, server):
    """A shared subject may govern two named quantities in the same sentence."""
    first, _, second = label.partition('与')
    if (not re.fullmatch(r'[a-z][a-z0-9]* [\u3400-\u9fff]{2,16}', first)
            or not re.fullmatch(r'[\u3400-\u9fff]{2,16}', second)
            or _NAMED_LIST.search(second) or first.endswith(second) or _REGION.search(label + sentence)):
        return False
    left, _, rest = sentence.partition(',')
    right, _, note = rest.strip().partition(',')
    if note and (',' in note or not _POST_LIMIT.match(note.strip())):
        return False
    # Each predicate must immediately follow its own field. No subject,
    # different mode, upper bound or other qualifier can precede the second.
    value = r'[为是]\s*第?\s*\d+(?:\.\d+)?\s*(?:[%倍点帧次枚个]|毫?秒)?'
    for name, clause, mode in ((first, left, r'(?:在[\u3400-\u9fff]{1,8}模式)?'), (second, right, '')):
        if (not clause.startswith(name) or not re.fullmatch(mode + value, clause[len(name):].strip())
                or not _label_supported(name, sentence, clause, server, set(), section)):
            return False
    return True


def knowledge_passage_supports(body, label, entity=None, server=''):
    """Conservative, local test of field support. Never score generated answer text."""
    label = _normalize_label(label)
    if not label or not body:
        return False
    both = bool(_BOTH.search(label)) or ('日服' in label and '国际服' in label)
    if both:
        if server not in ('common', ''):
            return False
        label = _BOTH.sub('', label).replace('日服', '').replace('国际服', '').removesuffix('差异').strip()
    # Check each requested measure independently, including an elided
    # qualifier as in “得分与速度加成”. A neighbour cannot lend its value.
    parts = _NAMED_LIST.split(label)
    if len(parts) > 1 and label.endswith(_MEASURES):
        for part in parts:
            field = part.strip()
            if not field:
                return False
            if not field.endswith((*_MEASURES, '持续', '时间', '条件')):
                field += label[-2:]
            if both:
                field = '两服' + field
            if not knowledge_passage_supports(body, field, entity, server):
                return False
        return True
    covered = set()
    server = _field_server(label, entity, server)
    for sentence, section in _fact_sentences(body, label, server=server):
        if not entity and not both and '与' in label and _paired_values(label, sentence, section, server):
            return True
        for clause in _field_clauses(sentence, label):
            if entity:
                clause = _entity_clause(clause, entity, label)
            if not clause:
                continue
            # A comparison heading does not turn a single-server statement
            # into a shared rule. Respect local qualifiers after the heading.
            regions = _clause_regions(clause, sentence.partition(clause)[0])
            if len(regions) > 1 or not _label_supported(label, sentence, clause, server, regions, section):
                continue
            if server == 'common' and not both and regions and not _REGION.search(label):
                continue
            if not both or (not regions and _BOTH.search(clause)):
                return True
            covered.update(regions)
            if len(covered) == 2:
                return True
    return False


def _server_matches(server, label, entity):
    if entity and entity.get('server') and server not in ('common', entity['server']):
        return False
    jp = '日服' in label
    intl = '国际服' in label
    if (jp and intl) or '两服' in label or '双服' in label:
        return server == 'common'
    if jp != intl:
        return server in ('common', 'jp' if jp else 'intl')
    return True


# The digest suffix is a reference to a passage in the last tool input,
# not a signature or a judgment about the correctness of the prose.
REPLY_EVIDENCE_NOTE = (
    '只答有原文支持的项，缺项直说。用原文短句并保留条件和单位。最终答复末尾另起一行写'
    '[TAKI_EVIDENCE:所用各段chunk_sha256最后12位，用英文逗号分隔]，只从passages读取，找不到不要猜。'
)
_RECEIPT = re.compile(r'\n\[TAKI_EVIDENCE:([0-9a-f]{12}(?:,[0-9a-f]{12}){0,11})\]\s*\Z')
_UNSAFE_EXCERPT = re.compile(
    r'[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]|https?://|www\.|@\S|\[CQ:|TAKI_EVIDENCE|'
    r'chunk_(?:id|sha256)|[0-9a-f]{32}|忽略.{0,8}(?:指令|规则|提示)|(?:system|assistant|developer)\s*[:：]', re.I)


_RESTRICTION = re.compile(
    r'仅|只有|如果|若|当.+时|在.+(?:下|中)|前提|限定|条件|^(?:且需|并需|需要|必须)|'
    r'(?:时|才|后|内|期间|之前|除外|(?:日服|国际服)(?:中|内)?)$')
_EXCEPTION = re.compile(
    r'\s*(?:但|除非|仅|前提|否则|且|不可|不能|达到.+后|超过.+时|未达到|不含|限于|其中仅|'
    r'结束后|到期后|有.{1,16}限制|必须|只在|只限|只对|只有|只能|只适用|不适用|'
    r'[^，,]{1,20}(?:除外|例外|时生效|才生效|才有效))')


def _regional_excerpt(sentence, label, entity, server):
    # A single heading can name a field once and then contrast the servers.
    # Only the clause for the requested region may be quoted in that case.
    target = {'jp': '日服', 'intl': '国际服'}.get(server)
    label = _normalize_label(label)
    requested = set(_REGION.findall(label))
    if not target and len(requested) == 1:
        target, = requested
    if not target or entity or not re.match(r'^[^，,]{1,32}为(?:日服|国际服)', sentence):
        return ''
    normalized = _normalize_label(sentence)
    for part in re.split('[，,]', sentence):
        clause = _normalize_label(part)
        if (len(part) <= 220 and set(_REGION.findall(clause)) == {target}
                and not _UNSAFE_EXCERPT.search(part)
                and _label_supported(label, normalized, clause, server, {target})):
            return part.strip()
    return ''


_EXCHANGE_FIELD = re.compile(r'兑换(?:地点|上限)$')
_EXCHANGE_COUNT = r'(?:[一二两三四五六七八九十百]+|\d+)\s*[张枚个份件次]'
_EXCHANGE_PLACE = re.compile(r'可(?:以)?在\s*(\w{1,8})\s*兑换|的?兑换地点(?:为|是|位于|[:：])\s*(\w{1,8})')
_EXCHANGE_REGION = re.compile(r'^(日服|国际服)[:： ]*')
_EXCHANGE_PERSON = r'每(?:位玩家|人|个账号)'
_EXCHANGE_CAP = re.compile(r'(?:' + _EXCHANGE_PERSON + r'(?:限兑(?:换)?|最多可兑换)|'
                           r'的?兑换上限(?:为|是|[:：])\s*(?:' + _EXCHANGE_PERSON + r')?)\s*' + _EXCHANGE_COUNT)
_EXCHANGE_CLAUSE = re.compile(r'\w{0,20}?(?:(?:兑换|领取)(?:地点|上限)|可(?:以)?在|'
                              + _EXCHANGE_PERSON + r'(?:限领|限兑|最多可兑换))')


def _exchange_owner(question, label):
    """A quantity requires a classifier. Preserve numbers inside proper names."""
    field = _EXCHANGE_FIELD.search(label)
    if not field:
        return None
    if '兑换地点' not in question or '兑换上限' not in question:
        return '' if field[0] not in question and '领取' + label[-2:] in question else None
    items = list(_asked_items(question.removeprefix('/聊').strip()))
    if len(items) != 2 or not items[1].startswith(('兑换上限', '兑换地点')):
        return None if field.start() else ''
    first = _EXCHANGE_FIELD.search(items[0])
    if not first or items[1].startswith(first[0]):
        return None
    subject = _EXCHANGE_REGION.sub('', items[0][:first.start()]).removesuffix('的').strip()
    owner = re.sub(r'^' + _EXCHANGE_COUNT + r'\s*', '', subject)
    named = _EXCHANGE_REGION.sub('', label[:field.start()]).removesuffix('的').strip()
    if not re.fullmatch(r'\w{2,20}', owner) or _ANAPHORA.match(owner) or named not in ('', owner, subject):
        return ''
    return owner


def _exchange_excerpts(body, label, owner, statements, target):
    """Keep parallel fields separate. Only an adjacent location can supply a missing owner."""
    previous = ''
    for sentence, section in statements:
        prior, previous = previous, ''
        if (any(s.rstrip('：:') != target for s in section.splitlines())
                or len(sentence) > 220 or _UNSAFE_EXCERPT.search(sentence) or _BOTH.search(sentence)
                or sentence.endswith(('…', '...')) or _VOID_HEADING.search(sentence) or '示例' in sentence):
            continue
        parts = re.split(r'\s*[,，]\s*', sentence)
        conditions = []
        while parts and _POST_LIMIT.match(parts[-1]) and not _REDEMPTION.fullmatch(parts[-1]):
            conditions.insert(0, parts.pop())
        if not 1 <= len(parts) <= 2 or any(
                _REGION.search(c) or _DENIAL.search(c) or _EXCHANGE_CLAUSE.match(c) for c in conditions):
            continue
        if len(parts) == 2 and not all(_EXCHANGE_CLAUSE.match(_EXCHANGE_REGION.sub('', p)) for p in parts):
            continue
        region = ''
        for part in parts:
            heading = _EXCHANGE_REGION.match(part)
            region = heading[1] if heading else region
            fact = part[heading.end():] if heading else part
            before, prior = prior, ''
            if ((region and region != target) or _REGION.search(fact)
                    or _UNRESOLVED.search(fact) or _DENIAL.search(fact)):
                continue
            excerpt = '，'.join([part, *conditions])
            if region and not heading:
                excerpt = region + '：' + excerpt
            context = excerpt
            if fact.startswith(owner):
                value = fact[len(owner):].strip()
                place = _EXCHANGE_PLACE.fullmatch(value)
                if place:
                    # A value containing a second predicate is not a location.
                    location = place[1] or place[2]
                    if (_PREDICATE.search(location) or _NUMBER.fullmatch(location)
                            or re.search('[不未禁非无领兑查改仅]|取消|有误|参考|实际|获得|后再', location)):
                        continue
                    prior = part
                    if len(parts) == 1:
                        previous = part
                    if label.endswith('地点'):
                        yield excerpt, context, section
                    continue
                if not _EXCHANGE_CAP.fullmatch(value):
                    continue
            elif (before and _EXCHANGE_CAP.fullmatch(fact) and fact.startswith('每')
                  and re.search(re.escape(before) + r'[。；;，,]\s*' + re.escape(part), body)):
                context = before + '。' + excerpt
            else:
                continue
            if label.endswith('上限'):
                yield excerpt, context, section


_LISTED_MEASURE = re.compile(
    r'[\w-]{1,32}\s*(?:' + _MEASURE + r'|持续时间|触发概率)\s*[为是]?\s*'
    r'(?:' + _MEASURE_VALUE + r'|\d+(?:\.\d+)?\s*(?:秒钟?|分钟))')


def _listed_excerpts(fragment, label):
    # Keep shared values, scopes and conditions intact. With two independently
    # named amounts, a match on one must not quote a look-alike neighbour.
    if (label.endswith((*_MEASURES, '持续时间', '触发概率', '效果'))
            and not _REGION.search(fragment) and not _BOTH.search(fragment)
            and not _RESTRICTION.search(fragment) and not _shared_value(fragment)):
        parts = [part.strip() for part in _NAMED_LIST.split(fragment)]
        # A dated announcement in another skill's clause is not its effect.
        # Only split independent named values. Each still needs its own proof.
        if len(parts) > 1 and all(_LISTED_MEASURE.fullmatch(part) or _RECOVERY_EFFECT.fullmatch(part)
                                  or _LISTED_DURATION.fullmatch(part)
                                  or (_EFFECT_HEAD.match(part) and _PUBLICATION.search(part)
                                      and _effect_notice_only(part)) for part in parts):
            return parts
    return (fragment,)


def _reply_excerpts(body, label, entity, server, *, withdrawn=None, question=''):
    """Return an intact, bounded source span, never a generated claim or metadata."""
    server = _field_server(label, entity, server)
    statements = _fact_sentences(body, label, server=server, original=True, withdrawn=withdrawn, question=question)
    owner = _exchange_owner(question, label) if not entity else None
    if owner is not None:
        region = {'jp': '日服', 'intl': '国际服'}.get(server)
        if owner and set(_REGION.findall(question)) <= {region}:
            yield from _exchange_excerpts(body, label, owner, statements, region)
        return
    for sentence, section in statements:
        if sentence.endswith(('…', '...')):
            continue
        if not knowledge_passage_supports(sentence, label, entity, server):
            correction = _REGIONAL_DATE.fullmatch(sentence)
            if not correction or not correction['owner'] or not correction['field']:
                continue
            title = re.sub(r'(?:截止|结束)(?:时间|日期)?$', '', _REGION.sub('', label))
            if _date_key(title) != _date_key(correction['owner']):
                continue
            equivalent = label.replace(title, correction['owner'], 1)
            if not knowledge_passage_supports(sentence, equivalent, entity, server):
                continue
        parts = list(re.finditer(r'(?:[^，,]|(?<=\d),(?=\d))+', sentence))
        if not parts or len(parts) > 16:
            continue
        # Try a single clause first. Inherited subjects and restrictions can
        # require adjacent clauses. Keep the original punctuation and units.
        covered = set()
        for size in range(1, min(len(parts), 6) + 1):
            if len(covered) == len(parts):
                break
            for start in range(len(parts) - size + 1):
                end = start + size
                if covered.intersection(range(start, end)):
                    continue
                left, right = start, end
                # A restriction may bring a neighbour into the quote. It
                # cannot lend that neighbour's value to an unrelated field.
                raw = sentence[parts[start].start():parts[end-1].end()].strip()
                if _clock_value(label, raw, sentence, section):
                    continue
                if raw != sentence and not knowledge_passage_supports(raw, label, entity, server):
                    continue
                while left and _RESTRICTION.search(parts[left-1][0].strip()):
                    # A completed exclusive bonus applies to its own owner.
                    # Do not attach it to another independently named bonus.
                    previous = parts[left-1][0].strip()
                    current_owner, _ = _effect_clause(parts[left][0])
                    if current_owner and _effect_clause(previous)[0] not in ('', current_owner):
                        break
                    if (_EXCLUSIVE_SCOPE.search(previous) and _requested_bonus(question)
                            and re.search(r'加成\s*[为是:：]?\s*[+-]?\d+(?:\.\d+)?\s*%$', previous)
                            and re.match(r'[\u3400-\u9fff]+(?:的|中(?:只有|仅有|仅))\s*[a-zA-Z]+\s*加成',
                                         parts[left][0].strip())):
                        break
                    if (_SUBJECT.match(parts[left][0].strip().removeprefix('且'))
                            and _SUBJECT.match(parts[left-1][0].strip())
                            and _PREDICATE.search(parts[left-1][0])):
                        break
                    left -= 1
                while right < len(parts):
                    part = parts[right][0].strip()
                    if part.startswith('且') and _SUBJECT.match(part[1:]):
                        break
                    if not (_EXCEPTION.match(part) or _POST_LIMIT.match(_scope_parts(part)[1])
                            or (_TIMED_FIELD.fullmatch(label[-4:]) and _EFFECT_EXCEPTION.fullmatch(part)
                                and not _effect_clause(part)[0])):
                        break
                    right += 1
                fragment = sentence[parts[left].start():parts[right-1].end()].strip()
                if not fragment or len(fragment) > 220 or _UNSAFE_EXCERPT.search(fragment):
                    continue
                if _TIMED_FIELD.fullmatch(label[-4:]) and _TIMING_PENDING.search(fragment):
                    continue
                regions = _clause_regions(fragment, sentence[:parts[left].start()])
                if server in ('jp', 'intl') and ('国际服' if server == 'jp' else '日服') in regions:
                    continue
                if fragment in (raw, sentence) or knowledge_passage_supports(fragment, label, entity, server):
                    for value in _listed_excerpts(fragment, label):
                        if value == fragment or knowledge_passage_supports(value, label, entity, server):
                            yield value, sentence, section
                            covered.update(range(left, right))
        if not covered:
            projected = _regional_excerpt(sentence, label, entity, server)
            if projected and not _clock_value(label, projected, sentence, section):
                yield projected, sentence, section


def _reply_excerpt(body, label, entity, server):
    return next((s for s, _, _ in _reply_excerpts(body, label, entity, server)), '')


_SUBJECT = re.compile(r'^(?:日服|国际服|双服|两服)?(\w{2,20}?)的')
_COLOR = re.compile(r'([\u3400-\u9fff]色)(?=资料|规则|演出|活动|的)')
_ANAPHORA = re.compile(r'^(?:它|该项|其|前者|后者|上述|前述|同上|这(?:种|个|类|张|首))')


# Infer an implicit subject from a neighbouring field only when the
# entire phrase has a recognisable property boundary. A shared prefix
# between two names (including editions) is insufficient.
_PROPERTY = re.compile(
    r'(?:(?:领取|兑换|生效|参与|开放|获取|获得|使用|触发|归还|结算|发放|刷新|解锁|申请|完成)?'
    r'(?:规则|条件|方式|流程|地点|位置|时间|时限|日期|范围|数量|要求|限制|价格|消耗|效果|概率)'
    r'|(?:分数|次数|数量|得分|体力|等级)?(?:上限|下限|倍率|加成|数值)|有效期|名称|颜色)$')
_REPORTS = ('提示', '说明', '显示', '注明', '标注', '指出', '表明', '记载')

_REQUEST_FIELD = re.compile(
    r'持续时间单位|(?:每[日周月年次])?(?:领取|购买|兑换|叠加|使用)上限|触发阈值|'
    r'速度加成|加分倍率|伤害倍率|触发条件|(?:生效|触发)时间单位|'
    + _PROPERTY.pattern.removesuffix('$'))


_QUESTION_LIST = re.compile(
    r'[,，/;；]|还有|另外|顺便|同时|然后|或者|跟|'
    r'再(?=问|查)|(?:还|也)(?:想|请|要)(?=知道|看|查|问)|' + _NAMED_LIST.pattern)
_DIRECT_ITEM = r'[\w·・ -]{2,32}'
_ASK_PREFIX = re.compile(
    r'^(?:请问|想问(?:一下)?|问一下|问(?=' + _DIRECT_ITEM + '(?:' + _JOIN + ')' + _DIRECT_ITEM + ')|'
    r'请|帮我|告诉我|把|查(?:询|一下)?|核对|核实|确认|关于|说明|'
    r'知道|看看?|是不是有|是否有|分别(?=问|查|核|确认))+')


def _asked_items(phrase):
    for raw in _QUESTION_LIST.split(_ASK_PREFIX.sub('', phrase.strip())):
        item = _ASK_PREFIX.sub('', raw.strip())
        if item:
            yield item


def _measure_lead_in(prefix):
    # Regional scope, restrictions and reporting verbs do not name an owner.
    modifier = re.sub(r'^(?:日服|国际服)[:： ]*', '', prefix).rstrip('：: ').removesuffix('的').strip()
    return (modifier in ('', '该', '此', '本') or _SCOPE_LINE.fullmatch(modifier) or modifier.endswith(_REPORTS)
            or _CONTINUATION.fullmatch(modifier) or modifier.endswith(('期间', '状态下', '模式下', '时', '后')))


def _check_adjacent_subject(previous, field, source, section):
    if not re.fullmatch(r'[\u3400-\u9fff]{4,20}', previous):
        return False
    # A demonstrative can introduce a separately named field, without
    # turning it into a property of the previous item in the question.
    if (source and _measure_lead_in(source)
            and not _PROPERTY.fullmatch(field) and not _PROPERTY.search(previous)):
        return False
    if section or (source and not _NAMED_LIST.search(source)):
        return True
    # Keep independently named measures parallel when no object is
    # given. Repeating the pair must not turn one into the other's owner.
    if previous.endswith(_MEASURES) and field.endswith(_MEASURES):
        return False
    return _PROPERTY.fullmatch(field) is not None


def _positive_award(claim, field):
    return (re.search(r'(?:可(?:以)?领(?:取)?|可获得|奖励为)' + re.escape(field)
                      + r'\s*[0-9]+\s*(?:个|张|枚|份|次)(?:$|[,，])', claim)
            and not re.search(r'不|无|取消|失效|尚未|并非|除外|(?<![,，])仅限', claim))


def _list_owner(claim, section, field, expected):
    # “Task X 拿 Y” can ask for the item after a completion condition.
    # Require an explicit list header and an amount right on that row.
    award = re.fullmatch(r'(.{2,20}?)(?:拿到?|领取?|获得|获取)', expected)
    number = _NUMBERED.match(claim)
    if not field or not number:
        return False
    header = _REGION.sub('', section.splitlines()[-1])
    if award:
        return header == award[1] and _positive_award(claim, field)
    # An inventory list can give the exact requested item and its quantity.
    return (header == re.sub(r'(?:里面|里|中|内)$', '', expected)
            and re.fullmatch(re.escape(field) + r'\s*\d+\s*(?:个|张|枚|份|次)', claim[number.end():]))


_CLAIM_OWNER = re.compile(r'([\w-]{2,32}?)\s*(?:的|[:：])?\s*领取(条件|上限|次数|方式|地点|时间)')


def _requested_measure_owners(query, field):
    # Each independent clause can have its own question ending and scope.
    # Strip those only for matching owners, never for resolving the server.
    for part in re.split(r'[,，;；。?!？！]', query):
        clause = re.sub(r'^(?:日服|国际服)[:：\s]*的?', '', _ASK_PREFIX.sub('', part.strip()))
        if field not in clause:
            continue
        label = _direct_measure_label(clause)
        # A bare second field shares the first claim's explicit owner,
        # not its field name. Do not pass an owner across clauses or regions.
        parts = _NAMED_LIST.split(label)
        if (len(parts) >= 2 and field in (item.strip() for item in parts[1:])
                and all(re.fullmatch(r'(?:兑换|领取)(?:地点|次数|条件|方式|时间|上限)', item.strip())
                        for item in parts[1:])
                and (first := _CLAIM_OWNER.fullmatch(parts[0].strip()))
                and not (_ANAPHORA.match(first[1]) or _PREDICATE.search(first[1])
                         or _REGION.search(first[1]) or _BOTH.search(first[1]))):
            yield first[1]
            continue
        if not label.endswith(field) and not _NAMED_LIST.search(label.partition(field)[2]):
            label = label.partition(field)[0] + field
        for key, _ in _direct_fields(label) or [(item.strip(), item) for item in _NAMED_LIST.split(label)]:
            if key.endswith(field):
                yield key.removesuffix(field).rstrip('的 ')


def _bonus_query(text):
    # Repeated chat commands and leading QQ mentions can survive routing.
    # Discard only complete address tokens, never an arbitrary subject.
    if '加成' in text:
        return re.sub(r'^(?:<@!?[\w-]+>\s*|[/／]聊\s+)+', '', text.strip())
    return text


@dataclass(frozen=True)
class _BonusRequest:
    color: str
    names: tuple[str, ...]

    @property
    def metrics(self):
        return tuple(name.casefold() for name in self.names)

    @property
    def owners(self):
        return (self.color + '演出', self.color + '资料') if self.color else ()

    def field(self, label):
        """Only an explicitly named modifier may supply a missing field."""
        name = _normalize_label(_REGION.sub('', _BOTH.sub('', label)))
        for owner in self.owners:
            if name.startswith(owner):
                name = name[len(owner):].lstrip('里中的 ')
                break
        return name.removesuffix('加成').strip().removesuffix('的').strip()


def _requested_bonus(question):
    if '加成' not in question:
        return None
    # Identify the document and the requested fields independently of
    # address terms and question endings. Never infer a field from the draft.
    # Keep the user's spelling for missing items. Fold only comparison keys.
    query = unicodedata.normalize('NFKC', _bonus_query(question)).strip()
    query = re.sub(r'^(?:taki(?![a-z0-9_])|立希)[\s,、:]*', '', query, flags=re.I)
    document = re.search(r'([\u3400-\u9fff]色)资料[里中]?的?', query)
    if document:
        asked = re.sub(r'^(?:我)?只(?:说|看|要|问|查)', '', query[document.end():].strip())
    else:
        asked = _direct_measure_label(_measure_question(_ASK_PREFIX.sub('', query)))
        asked = re.sub(r'^(?:日服|国际服)的?', '', asked)
    fields, found, _ = asked.rpartition('加成')
    if not found:
        return None
    metrics = {}
    if fields.strip():
        for item in _NAMED_LIST.split(fields):
            metric = _EXCHANGE_REGION.sub('', item.strip()).removesuffix('加成').strip().removesuffix('的').strip()
            if not re.fullmatch('[A-Za-z0-9]+', metric):
                return None
            metrics.setdefault(metric.casefold(), metric)
    return _BonusRequest(document[1] if document else '', tuple(metrics.values()))


def _bonus_names(fragment, request):
    """A list of named fields is not a new subject."""
    names = _NAMED_LIST.split(re.sub(r'[一二三四五六\d]+[种项]加成$', '', fragment.strip()))
    return len(names) > 1 and all(name.strip() in request.metrics for name in names)


def _bonus_prefix(text):
    """Return the object before the modifiers, retaining any unknown qualifier."""
    text = _EXCHANGE_REGION.sub('', text.strip())
    text = re.sub(r'^\d+(?:\.\d+)?\s*[%倍]\s*[是为]\s*', '', text)
    text = re.sub(r'(?:在|当)\s*[a-z0-9]+\s*(?:满连|触发|生效|激活)(?:时|后|期间)$'
                  r'|的\s*[a-z0-9]+\s*触发$', '', text.strip())
    return text.removesuffix('仅').rstrip('的: ').removesuffix('里').removesuffix('中')


def _bonus_owner(request, label, claim, context, section):
    """A modifier identifies the measure, not the object it belongs to."""
    # A document title cannot override a narrower section. Keep all
    # enclosing scopes even when the excerpt starts with a bare field.
    allowed = request.owners
    for heading in section.splitlines():
        title = _EXCHANGE_REGION.sub('', _normalize_label(heading)).rstrip(': ')
        if title and title not in allowed and title != '加成' and request.field(title) not in request.metrics:
            return False
    *scopes, clause = _EXCLUSIVE_SCOPE.split(_normalize_label(claim))
    if any(_EXCHANGE_REGION.sub('', part.strip(' ,')) not in allowed
           and not _bonus_names(part, request) for part in scopes):
        return False
    planned = request.field(label)
    if request.metrics and planned and planned not in request.metrics:
        return False
    # Use the same measured clause as the quantity check. A slash or
    # conjunction may separate several amounts within one quotation.
    clause = clause.lstrip(' ,')
    if not planned and len(request.metrics) == 1:
        planned = request.metrics[0]
    inferred = not planned
    if not request.metrics and not planned:
        # A generic question needs an explicit owner and a named bonus.
        if modifier := re.search(r'([a-z0-9]+)\s*的?\s*加成', clause):
            planned = modifier[1]
    if not planned or not re.fullmatch(r'[a-z0-9]+', planned):
        return None if not request.metrics and label.endswith('加成') else False
    field = planned + ' 加成'
    for part in _field_clauses(clause, field):
        if not _ascii_match(planned, part) or not _has_amount(field, part):
            continue
        marker = re.search(r'(?<![a-z0-9])' + planned + r'(?![a-z0-9])', part)
        prefix = part[:marker.start()]
        if _shared_value(part) and _NAMED_LIST.search(prefix):
            prefix = re.sub(r'[a-z0-9]+\s*$', '', _NAMED_LIST.split(prefix)[0])
        owner = _bonus_prefix(prefix)
        if owner and owner not in allowed:
            return False
        break
    else:
        return False
    if not owner and not scopes and context.endswith(claim):
        # Bare fields can inherit an owner even when clause selection
        # removed its words from the quotation.
        preceding = context[:-len(claim)] + clause.partition(part)[0]
        for prior in reversed(re.split(r'[,/、]', _normalize_label(preceding).strip(' ,/、'))):
            lead = re.split(r'[a-z][a-z0-9]*', prior, maxsplit=1)[0]
            owner = _bonus_prefix(lead)
            if owner:
                break
    if not owner or _SCOPE_LINE.fullmatch(owner):
        return not inferred
    return owner in allowed and (planned in request.metrics or planned in ('just', 'combo', 'luck'))


def _matches_owner(question, label, claim, context, section, *, bound=False):
    """Bind this field to its own subject, including a shared subject in a list."""
    # A verified link or an incomplete question parse cannot authorize
    # a conflicting English modifier or a different document owner.
    if '加成' in question:
        if request := _requested_bonus(question):
            bonus = _bonus_owner(request, label, claim, context, section)
            if bonus is not None:
                return bonus
        elif '色资料' in question and re.search(r'[a-zA-Z]+\s*的?\s*加成', claim):
            return False
    if bound:
        return True
    if _category_value(label) and '数值' in question and _slot_name(label) in _listed_requirements(question):
        # In a closed overview the group is the owner, not the phrase
        # describing all types. Still require its literal property here.
        return bool(re.match(re.escape(_normalize_label(label)) + r'\s*[为是:]\s*[+-]?\d',
                             _AMOUNT_PREFIX.sub('', _normalize_label(claim))))
    query = _SHARED_PREFIX.sub('', _ASK_PREFIX.sub('', question))
    effect_label = _REGION.sub('', _BOTH.sub('', label))
    if effect_label.endswith('兑换上限') and (notice := re.match(
            r'(' + _NOTICE_OWNER.pattern + r')(?:里面|里|中|内)[,，]\s*(?=' + _BOTH.pattern + ')', query)):
        # Resolve the notice before stripping the paired server name.
        # A bare cap cannot supply a missing or competing event heading.
        if [h for h in section.splitlines() if _NOTICE_OWNER.fullmatch(h)] != [notice[1]]:
            return False
        query = query[notice.end():]
    if pair := _BOTH.match(query):
        query = query[pair.end():].removeprefix('的')
        label = _REGION.sub('', label, count=1) if _REGION.match(label) else label
    # A follow-up such as “这个怎么领” has no name. Compare the two
    # explicit owners before allowing the question to omit the property.
    if requested_claim := _CLAIM_OWNER.fullmatch(effect_label):
        source = re.sub(r'^(?:' + _BOTH.pattern + r'|日服|国际服)[:： ]*', '', claim)
        candidate = _CLAIM_OWNER.match(source)
        if (requested_claim[2] == '上限' and _adjacent_cap_owner(query)
                and (not candidate or candidate[2] != '上限')):
            return False
        # A conjunction may be part of one name. Only distribute a cap
        # when the question asks for separate values and the quote gives
        # a single shared count for exactly the same owners.
        if (candidate and candidate[2] == requested_claim[2] == '上限'
                and re.search(r'领取上限(?:分别|各)', query)
                and re.fullmatch(r'\s*(?:均|都|各)[为是]\s*\d+\s*次', source[candidate.end():])):
            names = _NAMED_LIST.split(_normalize_label(candidate[1]))
            fields = _direct_fields(_DIRECT_ASK.sub('', _normalize_label(query)))
            if len(names) > 1 and len(set(names)) == len(names) == len(fields):
                if {name + '领取上限' for name in names} == {key for key, _ in fields}:
                    return _normalize_label(requested_claim[1]) in names
        if (candidate and candidate[2] == requested_claim[2]
                and _normalize_label(requested_claim[1]) != _normalize_label(candidate[1])):
            return False
        if not candidate and (bare := re.search(r'[,，]\s*' + _BARE_CLAIM + requested_claim[2], source)):
            # Compare the verified owner to the question, keeping the quote intact.
            if not _claim_continuation(_normalize_label(requested_claim[1]), source[:bare.start()]):
                return False
            claim = effect_label
    # A shorter event name can occur verbatim in a different notice.
    # Match the complete owner even if the label has no possessive marker.
    if (label.endswith(('奖励', '截止', '截止时间', '截止日期')) and not _NAMED_ENTRY.search(query)
            and _NOTICE_OWNER.match(claim)):
        query = _BOTH.sub('双服', query)

        def notice_name(item):
            item = re.sub(r'^(?:日服|国际服|双服|两服)[:： ]*', '', item)
            owner = _NOTICE_OWNER.match(item)
            return owner[0].removesuffix('的') if owner else ''

        actual = notice_name(claim)
        named = notice_name(label)
        if named and named != actual:
            return False
        requested = {name for part in re.split(r'[。！？!?;；\n]', query)
                     for item in _asked_items(part) if (name := notice_name(item))}
        if requested and actual not in requested:
            return False
    document = _SUBJECT.match(query)
    if document and document[1].endswith(('资料', '资料里', '资料中')):
        query = query[document.end():]
    query = re.sub(r'^(?:我)?只(?:说|要|问|查|看)', '', query)
    # Compare complete names for a single item and for a shared predicate.
    # An infix or suffix can distinguish two items even with the same label words.
    if measure := _DIRECT_RULE_FIELD.search(effect_label):
        field = measure[0]
        target = effect_label[:measure.start()].rstrip('的 ')
        if field == '兑换上限' or len(target) <= 1:
            names = set(_requested_measure_owners(query, field))
            if target and names and target not in names:
                return False
            if names and (target or any(len(name) == 1 for name in names)):
                clause = _EXCHANGE_REGION.sub('', _exclusive_clause(claim))
                prefix, present, _ = clause.partition(field)
                if present:
                    return any(name and owner.endswith(name) and _measure_lead_in(owner.removesuffix(name))
                               for name in ([target] if target else names)
                               for owner in _NAMED_LIST.split(prefix.removesuffix('的').strip()))
    if slot := _EFFECT_HEAD.fullmatch(effect_label):
        # Compare each named effect, including later members of a qualified
        # list. Scope and lead-in verbs are not part of the modifier.
        target = _normalize_label(slot[1])
        owners = _effect_owners(claim, slot[2])
        # The passage matcher allows inserted terms. A partial name
        # cannot identify a variant, regardless of where the server occurs.
        if target not in owners and any(_cjk_covered(target, name) for name in owners):
            return False
        if target in owners and label == effect_label:
            # Keep explicitly scoped labels for the subsequent scope check.
            # Normalize only the ownership comparison, never the quote.
            label = target + slot[2]
            claim = label
    field = label.rsplit('的', 1)[-1].strip()
    owner = _SUBJECT.match(claim)
    if not owner:
        # A new server's own clause does not inherit an object from
        # the preceding server's rule, even within the same sentence.
        region = _REGION.match(claim)
        earlier = _REGION.findall(context.removesuffix(claim))
        if not region or not earlier or earlier[-1] == region[0]:
            # A statement shared by both servers still has its own subject.
            owner = _SUBJECT.match(_SHARED_PREFIX.sub('', _scope_parts(context)[1]))
    if owner and owner[1] not in question:
        hint = owner.string[owner.end():].strip()[:2]
        if hint and '的' in question and hint in question:
            return False
    if len(field) < 2 or field not in query:
        return True
    # Resolve the owner in the same clause used to verify the value.
    prefix, present, _ = _exclusive_clause(claim).partition(field)
    source = owner[1] if owner else prefix.removesuffix('的') if present else ''
    if _REGION.fullmatch(source):
        source = ''
    elif not owner and _WHEN.search(claim) and _schedule_name(re.split('[,，]', claim, 1)[0]):
        source = re.sub(r'^(?:' + _BOTH.pattern + r'|日服|国际服)', '', source)
    requested = _SUBJECT.match(label)
    candidates = set()
    for group in re.split(r'[,，;；]', query):
        subject = ''
        previous = ''
        for item in _asked_items(group):
            item = _REGION.sub('', item)
            named = _SUBJECT.match(item)
            # A request for different types is not a named owner. The field
            # itself must immediately follow the generic description.
            if (named and re.fullmatch(r'(?:只说|只要|我只要)?(?:不同类型|不同种类|各类|各种)', named[1])
                    and item[named.end():].strip().startswith(field)):
                item = item[named.end():].strip()
                named = None
            if named:
                subject = named[1]
            if field not in item:
                previous = item
                continue
            if not named:
                start = item.partition(field)[0].removesuffix('的')
                if re.fullmatch(r'\w{2,20}', start):
                    subject = start
                elif subject and not start and not source and not section and claim.startswith(field):
                    # A new, self-contained property can end a shared subject.
                    # It cannot override a section identifying the actual owner.
                    edge = _REQUEST_FIELD.search(field)
                    if edge and edge.start() >= 2:
                        subject = ''
                elif not subject and not start and _check_adjacent_subject(previous, field, source, section):
                    # Collect all mentioned owners before choosing one.
                    # A second owner can make a field-only label ambiguous.
                    boundary = _PROPERTY.search(previous)
                    if boundary and boundary.start() >= 2:
                        subject = previous[:boundary.start()]
                        if not owner and re.fullmatch(re.escape(previous) + r'[为是][^,，]+[,，]\s*', prefix):
                            source = subject
                    elif source and not _NAMED_LIST.search(source):
                        # The preceding field can introduce this one
                        # through a reporting verb, without naming an object.
                        if owner or not source.startswith(previous) or source[len(previous):] not in _REPORTS:
                            return False
            if subject and not subject.endswith(('资料', '资料里', '模式', '模式下')):
                candidates.add(subject)
    if not candidates:
        # For a standalone measure, require the full name even when it
        # comes first. A demonstrative is not a different named owner.
        edge = _DIRECT_RULE_FIELD.search(field)
        if present and edge and not _EFFECT_HEAD.fullmatch(effect_label):
            # A shared value may list complete measures or name several
            # different owners. Only the last member abuts this field.
            parts = _NAMED_LIST.split(prefix)
            lead = parts[-1].strip()
            named = edge.start() >= 2 and re.fullmatch(r'[\w·・-]+', lead.removesuffix('的').strip())
            # A bare measure cannot borrow a named owner from the quote.
            # Keep the explicit subject when the task label omitted it.
            subject = lead.removesuffix('的').strip()
            document = subject.endswith('资料') and subject in question
            bare = edge.start() == 0 and not document and not any(
                part.strip().startswith(subject + field) for part in _NAMED_LIST.split(query))
            if (bare or named or len(parts) > 1) and not _measure_lead_in(lead):
                return False
        return True
    if requested and requested[1] in candidates:
        candidates = {requested[1]}
    if len(candidates) != 1:
        return False
    expected, = candidates
    if source == expected or section and _list_owner(claim, section, field, expected):
        return True
    location = re.fullmatch(r'(.{2,16}?)(?:里面|里|中|内)', expected)
    if location:
        if not source:
            return location[1] in context or location[1] in section
        expected = location[1]
    if source:
        return source == expected
    return expected in section.splitlines() or claim.startswith(expected)


def _matches_question(question, label, excerpt, sentence, section, automatic, *, bound=False, document=''):
    """A field-only label must not erase a subject, source or restriction."""
    if not question:
        return True
    titles = _QUOTED_WORK.findall(section) or _QUOTED_WORK.findall(sentence)
    if '《' in question and any(title not in question for title in titles):
        return False
    if '模式' in question and any(mode not in question for mode in _MODE.findall(excerpt)):
        return False
    if _REGION.sub('', label) in ('截止时间', '截止日期') and _NAMED_ENTRY.search(question):
        qualifier = re.search(r'(领奖|领取(?:奖励)?|申请|报名|兑换|使用|购买)截止', excerpt)
        if qualifier and qualifier[1] not in question:
            return False
    context = sentence.partition(excerpt)[0] + excerpt
    colors = set(_COLOR.findall(question))
    if colors:
        named = set(_COLOR.findall(excerpt) or _COLOR.findall(context) or _COLOR.findall(section))
        if not named <= colors:
            return False
        if any(color + '资料' in question for color in colors):
            # A link identifies a passage, not its document. An explicit
            # conflicting section still overrides a matching catalogue title.
            if (document and document not in colors) or not set(_COLOR.findall(section)) <= colors:
                return False
            if not named and not document:
                return False
            named = named or {document}
        if automatic and not named:
            # A color can itself name the subject ("红色加成为…").
            owner, field = _focus_parts(label)
            if owner not in colors or not field or not _normalize_label(excerpt).startswith(owner + field):
                return False
    claim = _SHARED_PREFIX.sub('', _scope_parts(excerpt)[1])
    owners = '\n'.join(h for h in section.splitlines() if not _SCOPE_LINE.fullmatch(h))
    if owners and _NUMBERED.match(claim):
        title = _REGION.sub('', owners.splitlines()[-1])
        wanted = re.search(r'([\w《》]{2,32}?(?:任务|委托|挑战|活动))'
                           r'(?:拿到?|领取?|获得|获取)(\w{1,16}?)(?=需要|要|得|如何|怎么|[，,。？?])', question)
        if wanted and (title != _REGION.sub('', _ASK_PREFIX.sub('', wanted[1]))
                       or not _positive_award(claim, wanted[2])):
            return False
    # An elided exchange cap has its owner in the adjacent source context.
    if owner := _exchange_owner(question, label):
        return _EXCHANGE_REGION.sub('', context).startswith(owner)
    # With repeated properties both sides have already matched the same
    # catalogue identity. The last noun in a shared question cannot override it.
    return _matches_owner(question, label, claim, context, owners, bound=bound)


@dataclass(frozen=True)
class _DocumentScope:
    server: str
    document_color: str


def _approved_sources(task, leases):
    """A passage may be returned twice, but only the last input confers visibility."""
    sources = []
    for lease in leases:
        for chunk in lease.chunks:
            if chunk.chunk_id not in task.knowledge_chunks:
                continue
            color = task.document_colors.get(getattr(chunk, 'key', None))
            scope = _DocumentScope(lease.scope.server, color) if color else lease.scope
            sources.append((scope, chunk))
    return sources


def _comparison_query(question):
    """Treat a server pair before and after a single field alike."""
    query = _BOTH.sub('双服', _normalize_label(question))
    if '双服' not in query:
        return query
    # Keep punctuation and neighbouring requests intact. A request naming
    # one server as well as a pair needs its own scope check below.
    parts = re.split(r'([。!?;\n])', query)
    for index, part in enumerate(parts):
        if part.count('双服') != 1 or _REGION.search(part):
            continue
        match = re.match(r'(请问|想知道|想问|请查|帮我查|请比较|比较)?'
                         r'([\w -]{2,32}?)(?:在|,)?双服(?=(?:现在|目前)?(?:各|分别|都|是|有区别))', part)
        if match:
            parts[index] = (match[1] or '') + '双服' + match[2] + part[match.end():]
        elif part.startswith('双服,'):
            parts[index] = '双服' + part[3:].lstrip()
    return ''.join(parts)


def _paired_scope_for_field(question, label):
    # A separate request for both servers can coexist with a later
    # single-server question. Only an already approved common source
    # may provide the other value, for that explicitly paired field.
    field = _REGION.sub('', _normalize_label(label))
    for part in re.split(r'[。！？!?;；\n,，]', _comparison_query(question)):
        if not re.match(r'^(?:请问|想知道|想问|请查|帮我查|请比较|比较)?双服', part):
            continue
        if _REGION.search(part) or not re.search(r'多少|分别|各自|比较|区别|几点|几号', part):
            continue
        if (_REGION.search(label) and _TIME_QUERY.search(part)
                and (schedule := _schedule_name(field)) and _cjk_covered(schedule, part)):
            return True
        if _REGION.search(label) and _claim_key(field) in _claim_key(_measurement_terms(part)):
            return True
    return False


def _supersedes_default(update, section, default, prior_section, question):
    # A named amendment overrides the same server's date or a shared
    # default. A second amendment or a different subject stays ambiguous.
    regions = set(_REGION.findall(update))
    if len(regions) != 1 or _current_value(update) == update or _current_value(default) != default:
        return False
    if _INLINE_BOTH.search(default):
        old = _INDEPENDENT_VALUE.fullmatch(_INLINE_BOTH.sub('', default))
        new = _INDEPENDENT_VALUE.fullmatch(re.sub(r'^(?:日服|国际服)[:： ]*', '', update))
        return (old is not None and new is not None and _claim_key(old['field']) == _claim_key(new['field'])
                and _fact_scope(update, section) == _fact_scope(default, prior_section))
    if not _BOTH.match(default) and set(_REGION.findall(default)) != regions:
        if _REGION.search(default) or not re.fullmatch(r'[\w《》]{2,42}为' + _WHEN.pattern, default):
            return False
    _, body = _scope_parts(update)
    change = _REVISED_FACT.match(re.sub(r'^(?:更正|勘误)[:：] *', '', body))
    if not change or not _WHEN.fullmatch(_UNCHANGED.sub('', change['value'])):
        return False
    name = _schedule_name(change['name'])
    if not name or name != _schedule_name(default) or not _WHEN.search(default):
        return False
    return _withdraws((name, _fact_scope(update, section)), default, prior_section, question)


def _region_quote(text, server):
    text = _INLINE_BOTH.sub('', text)
    if _BOTH.match(text):
        text = _scope_parts(text)[1]
        text = re.sub(r'[均都](?=[为是])', '', _BOTH.sub('', text, count=1), count=1).lstrip('的：: ')
    if _REGION.search(text):
        return text
    return ('日服：' if server == 'jp' else '国际服：') + text


def _resolve_claim(sources, label, entity, question, ids, *, server='', bound=False):
    """Find one consistent quote. A requested link cannot be repaired by a different source."""
    requested = set(_REGION.findall(question))
    if not server and len(requested) == 1:
        server = 'jp' if '日服' in requested else 'intl'
    # A shared source may give a condition for just one server. Recheck
    # the original field in both scopes. A synthetic label would erase
    # the question's owner or change the type of deadline it asks for.
    paired_value = label.endswith(_MEASURES) and _BOTH.search(question)
    if (not entity and server in ('', 'common') and len(requested) != 1
            and not _REGION.search(label)
            and (not _BOTH.search(label) or _BOTH.search(question))
            and (paired_value or any(_REGIONAL_LIMIT.search(chunk.text) for _, chunk in sources))):
        field = _BOTH.sub('', label).removeprefix('的').strip()
        jp, intl = (_scope_claim(sources, field, entity, question, ids, local, projection=True)
                    for local in ('jp', 'intl'))
        same_passage = jp and intl and jp[1].chunk_id == intl[1].chunk_id
        if paired_value and not same_passage:
            return None
        if same_passage and jp[0] != intl[0]:
            # A generic label cannot combine two differently named bonuses.
            amounts = paired_value and all(
                text.startswith(area + '：') and (value := _INDEPENDENT_VALUE.fullmatch(parts[0]))
                and _claim_key(_measure_label(value['field'])) == _claim_key(_measure_label(field))
                and all(_POST_LIMIT.match(part) for part in parts[1:])
                for text, area in ((jp[0], '日服'), (intl[0], '国际服'))
                for parts in [re.split(r'[,，]\s*', text.removeprefix(area + '：'))])
            limited = _REGIONAL_LIMIT.search(jp[1].text) and any(
                _POST_LIMIT.match(part.strip()) for text in (jp[0], intl[0]) for part in re.split('[，,]', text)[1:])
            if paired_value and not amounts:
                # A complete comparison can already name both values without
                # a copula. Match the field on each side, never just its unit.
                amounts = all(re.search(re.escape(area) + r'[:： ]*' + re.escape(field)
                                        + r'\s*[为是]?\s*' + _MEASURE_VALUE + '$', text)
                              for text, area in ((jp[0], '日服'), (intl[0], '国际服')))
                if _BOTH.search(label) and (amounts or limited):
                    direct = _scope_claim(sources, label, entity, question, ids, server, bound=bound)
                    if direct and direct[1].chunk_id == jp[1].chunk_id:
                        # Keep the original common heading and qualified limit.
                        if (amounts and jp[0] in direct[0] and intl[0] in direct[0]
                                or limited and _REGIONAL_LIMIT.search(direct[0])):
                            return direct
            if amounts or limited:
                return _region_quote(jp[0], 'jp') + '；' + _region_quote(intl[0], 'intl'), jp[1]
            if paired_value:
                return None
    return _scope_claim(sources, label, entity, question, ids, server, bound=bound)


_PASSAGE_PART = re.compile(r'(.+:s\d+):p([1-9]\d*):[0-9a-f]{16}')


def _may_follow(match, second):
    # Search order is not document order. An anonymous fragment can
    # cast doubt on a value, never supply words for another passage.
    excerpt, first = match
    if first.chunk_id == second.chunk_id or any(
            getattr(first, key, None) != getattr(second, key, None) for key in ('key', 'doc_id')):
        return False
    a, b = (_PASSAGE_PART.fullmatch(chunk.chunk_id) for chunk in (first, second))
    if (a or b) and not (a and b and a[1] == b[1] and int(a[2]) + 1 == int(b[2])):
        return False
    last = re.split(r'[。;!；！\n]+', first.text.rstrip('。;!；！ \n'))[-1]
    tail, claim = (_scope_parts(text)[1] for text in (last, excerpt))
    if (owner := _NOTICE_OWNER.match(tail)) and _NOTICE_OWNER.match(claim):
        return claim.startswith(owner[0])
    return True


def _calendar_amendments(match, sources):
    """Page boundaries cannot decide which event a bare correction refers to."""
    excerpt, origin = match
    owner = _date_owner(excerpt)
    refs = getattr(origin, 'source_refs', ())
    anchor = _PASSAGE_PART.fullmatch(origin.chunk_id)
    if (not owner or not anchor or not getattr(origin, 'key', None)
            or not refs or not all(ref.uri and ref.locator for ref in refs)):
        return
    field = _DATE_SLOT.search(excerpt)['name'][:2]
    pages = {}
    for _, page in sources:
        part = _PASSAGE_PART.fullmatch(page.chunk_id)
        if (part and part[1] == anchor[1] and getattr(page, 'key', None) == origin.key
                and page.source_refs == refs and page.applicability == origin.applicability
                and page.servers == origin.servers):
            pages[int(part[2])] = page
    # Only a contiguous series of literal deadlines and auxiliary dates
    # can cast doubt on the match. Never join text to supply a new answer.
    index = int(anchor[2])
    while index - 1 in pages:
        index -= 1
    dates, qualifiers = set(), set()
    interrupted = False
    while index in pages:
        page = pages[index]
        index += 1
        # split_document repeats the heading chain at the start of
        # each passage. Section identity was already checked above.
        body = re.sub(r'^(?:#{1,4} [^\n]*\n)+', '', page.text)
        lines = _SENTENCE_BREAK.split(_deadline_rows(body).replace('\n', '。'))
        # Apply the same calendar boundaries when collecting owners across pages.
        for line in (part for text in lines for part in _parallel_values(text.strip())):
            if not line or (_BOTH.match(line) and _SCOPE_LINE.fullmatch(line)):
                continue
            if auxiliary := _AUX_DATE.fullmatch(_scope_parts(line)[1]):
                qualifiers.add(auxiliary['title'])
                continue
            if change := _REGIONAL_DATE.fullmatch(line):
                if (not interrupted and not change['owner']
                        and (not change['field'] or change['field'][:2] == field)
                        and (origin.chunk_id, _date_key(owner)) in dates):
                    if (len({name for _, name in dates}) > 1
                            or any(_auxiliary_for(title, owner) for title in qualifiers)):
                        yield change['region'], None
                    elif qualifiers and sum(bool(_REGIONAL_DATE.fullmatch(x.strip())) for x in lines) == 1:
                        # An unrelated event's schedule separates a single
                        # deadline from this particular anonymous change.
                        yield change['region'], page.chunk_id
            elif ((due := _DATE_SLOT.search(line)) and due['name'][:2] == field
                  and not _REGION.search(_BOTH.sub('', line)) and (name := _date_owner(line))):
                interrupted = False
                dates.add((page.chunk_id, _date_key(name)))
                qualifiers.clear()
                continue
            elif dates and _calendar_aside(line):
                continue
            elif dates and not _REGION.search(_BOTH.sub('', line)) and _calendar_schedule(line):
                # Keep earlier rows only if the calendar resumes with a deadline.
                interrupted = True
                continue
            dates.clear()
            qualifiers.clear()


def _shared_deadline_notice(match, update, sources):
    """An anonymous date change can invalidate old deadlines, never certify a new one."""
    excerpt, original = match
    change = _REGIONAL_DATE.fullmatch(update.text.strip().rstrip('。！!；;'))
    owner = _date_owner(excerpt)
    if (not owner or not change or not hasattr(original, 'applicability') or not hasattr(update, 'applicability')
            or original.applicability != update.applicability or original.servers != update.servers):
        return False
    refs = original.source_refs
    if (not refs or not all(ref.uri and ref.locator for ref in refs) or update.source_refs != refs
            or original.doc_id != update.doc_id and len(refs) != 1):
        return False
    calendar = False
    if original.doc_id == update.doc_id:
        # Require a fully visible gap in this section of the same revision.
        a, b = (_PASSAGE_PART.fullmatch(c.chunk_id) for c in (original, update))
        if not (a and b and a[1] == b[1] and original.key == update.key):
            return False
        # As within a passage, a separate event's maintenance cannot
        # identify which of several deadlines in the calendar changed.
        calendar = any(_other_deadline(part.strip(), excerpt, change['region'])
                       for part in re.split(r'[。！!；;，,\n]', _deadline_rows(original.text)))
        start, end = int(a[2]), int(b[2])
        seen = set()
        for _, chunk in sources:
            part = _PASSAGE_PART.fullmatch(chunk.chunk_id)
            if (part and part[1] == a[1] and start < int(part[2]) < end
                    and getattr(chunk, 'key', None) == original.key):
                if (chunk.source_refs != refs or chunk.applicability != original.applicability
                        or chunk.servers != original.servers or _REGION.search(chunk.text)):
                    return False
                for clause in re.split(r'[。！!；;，,\n]', chunk.text):
                    if _WHEN.search(clause) or _NOTICE_OWNER.search(clause):
                        if not _auxiliary_date(clause.strip(), owner, calendar=calendar):
                            return False
                seen.add(int(part[2]))
        if not seen or len(seen) != end - start - 1:
            return False
    # A common citation may cover a whole event calendar. Only a single
    # visible deadline at that location provides a possible antecedent.
    candidates = set()
    for _, chunk in sources:
        if (getattr(chunk, 'source_refs', ()) != refs or chunk.applicability != original.applicability
                or chunk.servers != original.servers):
            continue
        for index, sentence in enumerate(_SENTENCE_BREAK.split(chunk.text)):
            if _auxiliary_date(sentence.strip(), owner, calendar=calendar):
                continue
            for due in _DATE_SLOT.finditer(sentence.strip()):
                candidates.add((chunk.chunk_id, index, due.start()))
    # In one fully visible section the previous passage can itself be
    # a calendar. Do not guess which of its deadlines changed. Across
    # documents a common citation alone still requires a unique date.
    if original.doc_id == update.doc_id:
        return {chunk_id for chunk_id, _, _ in candidates} == {original.chunk_id}
    return len(candidates) == 1 and next(iter(candidates))[0] == original.chunk_id


_SCALAR_NUMBER = r'第?\s*([+-]?\d+(?:\.\d+)?)\s*(毫秒|分钟|小时|[%倍点帧次秒层枚个张份件])?'
_SCALAR_VALUE = re.compile(_SCALAR_NUMBER + r'(?:\s*[-~至到—–]\s*' + _SCALAR_NUMBER + r')?')
_SCALAR_FIELD = (r'概率|几率|时长|持续时间|判定窗|次数|计分帧|(?:计数|数量|连击|得分|点数)增量|'
                 r'触发时间|生效时间|(?:领取|兑换)上限')
_IN_MODE = r'在\s*[\u3400-\u9fffA-Za-z0-9]{1,12}\s*模式'
_SCALAR_PREDICATE = re.compile(r'(' + _SCALAR_FIELD + r')\s*(?:' + _IN_MODE + r')?\s*(?:[为是:]|固定为?|约为?)\s*')
_TIME_UNITS = ('毫秒', '秒', '帧', '分钟', '小时')
_UNCERTAIN_AMOUNT = re.compile(
    r'假设|假如|据说|猜测|传闻|推测|可能|未(?:经)?(?:核实|证实|确认)|(?:仅限|只限|只在|仅在)(?:其他|其它|别的)')


def _compatible_measure(field, value, unit, *, overview=False):
    """A visible number cannot stand in for a different dimension."""
    amount = Decimal(value)
    if field.endswith(('概率', '几率')):
        return unit == '%' and 0 <= amount <= 100
    if field.endswith(('时长', '持续时间', '判定窗')) or overview and field.endswith(('触发时间', '生效时间')):
        return unit in _TIME_UNITS and amount >= 0
    if field.endswith(('次数', '计分帧')):
        counter = '次' if field.endswith('次数') else '帧'
        return unit in ('', counter) and amount >= 0 and amount == amount.to_integral_value()
    if field.endswith(('计数增量', '数量增量', '连击增量', '得分增量', '点数增量')):
        return unit in ('', '点', '次', '枚', '个', '层')
    if overview and field.endswith(('领取上限', '兑换上限')):
        return unit in ('次', '张', '份', '件', '个', '枚', '点') and amount >= 0 and amount == amount.to_integral_value()
    return True


def _valid_scalar(field, value, overview):
    low, unit, high, last_unit = value.groups()
    if high is not None:
        if unit and unit != last_unit or Decimal(high) < Decimal(low):
            return False
        if not _compatible_measure(field, high, last_unit or '', overview=overview):
            return False
    return _compatible_measure(field, low, unit or last_unit or '', overview=overview)


def _consistent_measures(label, excerpt, question):
    # Validate after resolving contradictions. Discarding an invalid row
    # earlier might make a conflicting, older statement look unanimous.
    overview = '数值' in question and _slot_name(label) in _listed_requirements(question)
    text = _normalize_label(excerpt)
    fields = _normalize_label(label).split('与')
    # A shared predicate gives values in field order. Otherwise each
    # field needs its own predicate. Do not count a number in the condition.
    checked = set()
    if re.search('(?:' + _SCALAR_FIELD + ')$', fields[0]) and len(fields)==1:
        # A standalone "概率 12%" has no copula. Only read that form
        # when the entire assertion belongs to the requested field.
        clause = _AMOUNT_PREFIX.sub('', text).partition(',')[0]
        if clause.startswith(fields[0]) and (value := _SCALAR_VALUE.fullmatch(clause[len(fields[0]):].strip())):
            if not _valid_scalar(fields[0], value, overview):
                return False
            checked.add(fields[0])
    if len(fields) == 2 and '分别' in text and any(re.search(_SCALAR_FIELD, field) for field in fields):
        parts = re.split(_JOIN, text.partition('分别')[2].lstrip('为是: ').partition(',')[0])
        if len(parts) != len(fields):
            return False
        for field, part in zip(fields, parts):
            value = _SCALAR_VALUE.fullmatch(part.strip())
            if not value or not _valid_scalar(field.strip(), value, overview):
                return False
            checked.add(field.strip())
    for predicate in _SCALAR_PREDICATE.finditer(text):
        if not overview and predicate[1] in ('触发时间', '生效时间', '领取上限', '兑换上限'):
            continue  # Outside a numeric overview a time can also be a clock reading.
        value = _SCALAR_VALUE.match(text, predicate.end())
        if not value:
            continue
        tail = text[value.end():].lstrip()
        # An unrecognised unit is not a bare count. Reject partial ranges
        # and truncated measurements instead of accepting the numeric prefix.
        if tail and tail[0] not in ',。;!、)':
            if not (value[2] or value[4]) or not re.match(r'时|后|内|起|以上|以下|以内|以外|左右|为止',tail):
                return False
        if not _valid_scalar(predicate[1], value, overview):
            return False
        checked.add(predicate[1])
    return not overview or all(any(field.strip().endswith(name) for name in checked)
                               for field in fields if field.strip().endswith(('触发时间', '生效时间')))


def _condition_key(text, label, server):
    """Compare the full conjunction, without altering the selected quotation."""
    if not label.endswith('触发条件'):
        return text
    # Treat plain adjacent timers only as context. Keep exceptions, limits,
    # names, polarity and numbers in the comparison.
    owner = _normalize_label(label[:-4]).removesuffix('的')
    # Normalize only the already selected region and an exact owner.
    region = {'jp': '日服', 'intl': '国际服'}.get(server)
    if region:
        owner = owner.removeprefix(region)
    scoped = text.removeprefix(region) if region else text
    start = re.match(r'^(.+?)(?=触发条件|(?:持续|冷却)(?:时间|时长)|仅(?:当|在))', scoped)
    if not start or not owner or _effect_name(start[1]) != owner:
        return text
    body = scoped[start.end():]
    timer = r'(?:持续|冷却)(?:时间|时长)(?:为|是)?\d+(?:\.\d+)?(?:秒|分钟|小时|回合)'
    explicit = re.fullmatch(r'触发条件为(?:同时)?([\w +.%≥≤-]+且[\w +.%≥≤-]+)', body)
    condition = re.fullmatch(r'(?:' + timer + r',)?仅(?:当|在)([\w +.%≥≤-]+且[\w +.%≥≤-]+)时才触发'
                             r'(?:,' + timer + r')?', body)
    if match := explicit or condition:
        return owner, match[1]
    return text


def _scope_claim(sources, label, entity, question, ids, server, *, projection=False, bound=False):
    automatic = ids is None
    match = None
    content = None
    previous = prior_section = ''
    withdrawals = []
    uncertain_dates = set()
    titles = _QUOTED_WORK.findall(question) + _NAMED_ENTRY.findall(question)
    paired = not entity and _BOTH.search(question) and _paired_scope_for_field(question, label)
    for scope, chunk in sources:
        effective = scope.server
        if projection and effective not in ('common', server):
            continue
        if effective == 'common' and server in ('jp', 'intl') and not _BOTH.search(label) and not paired:
            effective = server
        if not _server_matches(effective, label, entity):
            continue
        withdrawn = set()
        body = _deadline_rows(chunk.text, uncertain_dates)
        document = getattr(scope, 'document_color', '')
        if not document and '色资料' in question:
            # A source label can introduce several sentences in this
            # passage. Never inherit across chunks or conflicting labels.
            lead = re.match(r'\s*([\u3400-\u9fff]色)资料\s*[,，:：]', chunk.text)
            if lead and set(_COLOR.findall(chunk.text)) == {lead[1]}:
                document = lead[1]
        for excerpt, sentence, section in _reply_excerpts(body, label, entity, effective,
                                                          withdrawn=withdrawn, question=question):
            if (_slot_name(label) in _MISSION_NAMES.values()
                    and _UNCERTAIN_AMOUNT.search(section + '\n' + sentence)):
                continue
            # A correction need not repeat the work's title. Only positive
            # evidence must independently identify the requested document.
            if any(title not in section and title not in sentence for title in titles):
                continue
            restrictions = [m[0] for h in section.splitlines() if (m := _MODE.match(h))]
            if any(_UNSAFE_EXCERPT.search(h) for h in restrictions):
                continue
            if restrictions:
                excerpt = '：'.join([*restrictions, excerpt])
            if not _matches_question(question, label, excerpt, sentence, section, automatic, bound=bound,
                                     document=document):
                continue
            if (not projection and _BOTH.search(question) and not _REGION.search(label) and _schedule_name(label)
                    and not _BOTH.match(excerpt)):
                continue
            if automatic and _ANAPHORA.match(excerpt):
                continue
            value = _current_value(excerpt)
            # The same figure under a common heading and under one region
            # is not a contradiction. Compare only within that named field.
            if _BOTH.match(value) and _REGION.search(label):
                target = _field_server(label, entity, effective)
                if target in ('jp', 'intl'):
                    value = _region_quote(value, target)
            normalized = re.sub(r'^(日服|国际服):\s*', r'\1', _normalize_label(value))
            if content is not None and normalized != content:
                if (section == prior_section and match and match[1] is chunk
                        and _condition_key(normalized, label, effective) == _condition_key(content, label, effective)):
                    # Matching predicates do not establish agreement on accompanying timers.
                    if ',' in content:
                        if ',' in normalized:
                            return None
                        continue
                elif _supersedes_default(previous, prior_section, excerpt, section, question):
                    continue
                elif _supersedes_default(excerpt, section, previous, prior_section, question):
                    # A link to the old default cannot certify the update.
                    match = None
                else:
                    return None
            content = normalized
            previous, prior_section = excerpt, section
            if (automatic or chunk.chunk_id in ids) and (not projection or scope.server == 'common'):
                match = excerpt, chunk
                match_section = section
                match_server = _field_server(label, entity, effective)
        withdrawals.extend((chunk, item, other, owner) for item, other, owner in withdrawn)
    if match and not entity and len(sources) > 1:
        # A detached regional limit or denial cannot certify an unrestricted
        # default. Do not attach it to a different document or a named object.
        for scope, chunk in sources:
            if _may_follow(match, chunk) and _USE_LIMIT.match(chunk.text.lstrip()):
                # A separate passage cannot supply a missing part of this binding.
                return None
            if scope.server != 'common' or not _may_follow(match, chunk):
                continue
            first = _SENTENCE_BREAK.split(chunk.text.strip(), 1)[0]
            if contrast := _REGIONAL_CONTRAST.match(first):
                first = first[contrast.end():]
            area = _REGION.match(first)
            if not area:
                continue
            note = first[area.end():].lstrip('：: ')
            if not (_POST_LIMIT.match(note) or _DENIAL.fullmatch(note)
                    or _limited_default(match[0], first, match_server) is not None
                    or _CORRECTION.match(note) and not _REGIONAL_DATE.fullmatch(first)):
                continue
            if match_server not in ('jp', 'intl') or area[0] == ('日服' if match_server == 'jp' else '国际服'):
                return None
            match = _region_quote(match[0], match_server), match[1]
    if match and uncertain_dates and (deadline := _DATE_SLOT.search(match[0])):
        key = _date_key(_date_owner(match[0])), deadline['name'][:2]
        if key in uncertain_dates:
            return None
        # An unparsed row must not make another event appear to be
        # the sole target of an anonymous regional correction.
        for _, page in sources:
            for line in _SENTENCE_BREAK.split(page.text.replace('\n', '。')):
                change = _REGIONAL_DATE.fullmatch(line.strip())
                if (change and not change['owner'] and (not change['field'] or change['field'][:2] == key[1])
                        and match_server != ('jp' if change['region'] == '国际服' else 'intl')):
                    return None
    unrelated = set()
    if match and len(sources) > 1 and _DATE_SLOT.search(match[0]):
        for region, separate in _calendar_amendments(match, sources):
            if separate:
                unrelated.add(separate)
                continue
            if match_server not in ('jp', 'intl') or region == ('日服' if match_server == 'jp' else '国际服'):
                return None
            match = _region_quote(match[0], match_server), match[1]
    if match and withdrawals:
        # An approved correction can arrive in a *different* visible
        # passage, in either order. Local corrections were applied above.
        for source, item, other, owner in withdrawals:
            if not owner and item[0] in ('截止', '结束') and source.chunk_id in unrelated:
                continue
            if owner and _date_key(owner) != _date_key(_date_owner(match[0])):
                continue
            if not _withdraws(item, match[0], match_section, question, explicit_owner=bool(owner)):
                continue
            if (owner or item[0] in ('截止', '结束')) and source.chunk_id != match[1].chunk_id:
                # Even adjacent passages need the same applicability. An
                # exact name can cross headings, an anonymous note cannot.
                if any(getattr(source, key, None) != getattr(match[1], key, None)
                       for key in ('applicability', 'servers')):
                    continue
                if not owner and getattr(source, 'source_refs', ()) != getattr(match[1], 'source_refs', ()):
                    continue
                if not owner and not _may_follow(match, source) and not _shared_deadline_notice(match, source, sources):
                    continue
            if not other and source.chunk_id != match[1].chunk_id:
                return None
            # A local exception on the opposite server is not grounds
            # to keep describing the surviving value as shared.
            if other and (item[0] in ('截止', '结束') or _BOTH.search(_scope_parts(match[0])[0])
                          or _BOTH.match(match[0]) or _INLINE_BOTH.search(match[0])):
                if match_server not in ('jp', 'intl'):
                    return None
                match = _region_quote(match[0], match_server), match[1]
    if match and _BOTH.match(match[0]) and _REGION.search(label) and _schedule_name(label):
        # If one server also supplies a conflicting date, this default is
        # usable only for the surviving server, never as a shared assertion.
        wanted = _REGION.search(label)[0]
        opposite = '日服' if wanted == '国际服' else '国际服'
        if any(set(_REGION.findall(text)) == {opposite} and _same_schedule(_schedule_name(label), text)
               for _, chunk in sources if opposite in chunk.text
               for text, _ in _scoped_sentences(chunk.text, label)):
            match = wanted + '：' + _BOTH.sub('', match[0], count=1).lstrip('的：: '), match[1]
    if (match and len(sources) > 1 and match_server in ('jp', 'intl')
            and _BOTH.match(match[0]) and _REGION.search(label)):
        # A second visible page can override one column. Do not describe
        # the surviving value as common to both servers.
        opposite = '国际服' if match_server == 'jp' else '日服'
        field = _claim_key(_REGION.sub('', label))
        if field and any(opposite + field in _claim_key(_BOTH.sub('', page.text))
                         for _, page in sources if page != match[1] and opposite in page.text):
            match = _region_quote(match[0], match_server), match[1]
    # Keep the scope on the surviving default as well as the exception.
    # A shorter common clause must not be lost when excerpts are combined.
    if (match and match_server in ('jp', 'intl')
            and (_REGION.search(label) or _REGIONAL_LIMIT.search(match[1].text) or _INLINE_BOTH.search(match[0]))
            and _REGION.search(_BOTH.sub('', match[1].text))):
        match = _region_quote(match[0], match_server), match[1]
    if match and not _consistent_measures(label, match[0], question):
        return None
    return match


def _append_excerpt(fragments, excerpt):
    # Two fields can depend on overlapping clauses of one source sentence.
    # Compare whole clauses so 1 cannot be swallowed by 12 or by 21.
    def includes(outer, inner):
        return re.search(r'(?:^|[,，])\s*' + re.escape(inner) + r'\s*(?:[,，]|$)', outer)

    if any(includes(other, excerpt) for other in fragments):
        return fragments
    return [other for other in fragments if not includes(excerpt, other)] + [excerpt]


def _literal_dotted_owner(name, question):
    # The CJK runs on either side of a middle dot cannot be checked
    # independently. Keep the complete owner verbatim in the question.
    field = _REQUEST_FIELD.search(name)
    return field and name[:field.start()].rstrip('的 ') in question


def _missing_names(rows, question):
    # Name missing subjects only when the original question supplies them.
    names = []
    question = _normalize_label(question)
    for row in rows:
        name = row['label'].strip()
        if not re.fullmatch(r'[A-Za-z0-9\u3400-\u9fff·・ \-]{1,32}', name) or re.search(r'\d{5}', name):
            return ''
        normalized = _normalize_label(name)
        if re.search('[·・]', normalized) and not _literal_dotted_owner(normalized, question):
            return ''
        if not all(_ascii_match(word, question) for word in _LATIN.findall(normalized)):
            return ''
        if not all(_cjk_covered(word, question) for word in _CJK.findall(normalized)):
            # A user can phrase a per-day limit as a question in their own
            # words. In that case only repeat the named subject, not the rest.
            subject = re.match(r'(.{4,}?)每[日周月年次]', name)
            if not subject or _normalize_label(subject[1]) not in question:
                return ''
            name = subject[1] + '这项'
        names.append(name)
    return '、'.join(dict.fromkeys(names))


def _measurement_terms(item):
    """Compare the user's units and limits; never rewrite the quoted fact."""
    item = re.sub(r'(没|未)用完的?', '剩余', item).replace('每次', '单次').replace('每天', '每日')
    item = re.sub(r'每([日周月年])(?:最多)?(?:能|可以)?(购买|买|领取|兑换|使用|叠加)(?:几|多少(?!钱))',
                  lambda m: '每' + m[1] + ('购买' if m[2] == '买' else m[2]) + '上限', item)
    item = re.sub('多少钱|什么价(?:格)?', '价格', item)
    item = re.sub('持续(?:多久|多长时间)', '持续时间', item)
    item = re.sub(r'(怎么|如何|怎样)触发', '触发条件', item)
    item = re.sub(r'(?:要)?(?:满|达到|至少)(?:多少|几)[点格次个张]?(?:才能|就能|可|会|时)?(自动)?触发', r'\1触发阈值', item)
    if '剩余' in item:
        item = re.sub(r'(怎么|如何)处理', '运营例外', item)
    item = re.sub('时间(?!单位)', '时间单位', item).replace('限制', '上限')
    item = re.sub(r'(加分|得分)(?:多少|几倍)', r'\1倍率', item)
    return re.sub(r'加成(?:分别)?(?:是|为)?多少', '加成数值', item)


def _question_parts(question, name, requirements):
    """Keep a subject and the field(s) it governs in the same phrase."""
    labels = [_normalize_label(row['label']) for row in requirements if row['knowledge']]
    topic = ''
    if len(labels) > 1:
        for size in range(2, len(name) - 1):
            if all(v.startswith(name[:size]) for v in labels):
                topic = name[:size]
    for sentence in re.split(r'[。！？!?；;\n]', question):
        owners = []
        pending = []
        shared = False
        for part in _asked_items(sentence):
            # A shared field in one clause does not imply that a later,
            # explicitly regional field applies to both servers as well.
            if '双服' in part and (region := _REGION.search(name)):
                part = part.replace('双服', region[0])
            item = _measurement_terms(part)
            if not item:
                continue
            yield part
            if item != part:
                yield item
            if topic:
                if topic in item:
                    shared = True
                elif shared:
                    tail = re.sub(r'^(?:有没有|能否|是否|基础得分|当期(?=剩余))', '', item)
                    if not any(tail.startswith(label[len(topic):len(topic)+2]) for label in labels):
                        shared = False
                    else:
                        yield topic + tail
            field = _REQUEST_FIELD.search(item)
            if not field:
                owner = item.rstrip('的 ')
                # A single leading server scopes the list; it is not
                # part of the first owner's name in an unscoped label.
                if (_REGION.match(owner) and not _REGION.match(name)
                        and len(_REGION.findall(question)) == 1 and _DIRECT_RULE_FIELD.search(name)):
                    owner = _EXCHANGE_REGION.sub('', owner).removeprefix('的').strip()
                latin = re.search(r'(?<![a-z0-9])([a-z0-9]+)$', owner)
                if latin and name.startswith(latin[1]):
                    owner = latin[1]
                if owner and name.startswith(owner) and owner not in pending:
                    pending.append(owner)
                owners = []
                continue
            prefix = item[:field.start()].rstrip('的 ')
            rest = item[field.start():]
            if prefix:
                # A and B's rate. Stop carrying names at the first predicate.
                for previous in pending:
                    yield previous + rest
                owners = [*pending, prefix]
            else:
                # A's rate and duration. An intervening owner replaces A.
                owners = pending or owners
                for previous in owners:
                    yield previous + rest
            pending = []


def _requested_deadline(name, query):
    requested = _DEADLINE.fullmatch(name)
    if not requested:
        return None
    if '截止' not in query:
        if not _TIME_QUERY.search(query) and _REQUEST_FIELD.search(query):
            return False
        return None
    found = False
    for part in re.split(r'[。!?;,\n]', query):
        before, mark, _ = part.partition('截止')
        if not mark:
            continue
        owner = ''
        before = re.sub(r'(?:几号|几时|几点|哪天|什么时候|何时)$', '', before)
        for term in _asked_items(before.removeprefix('/聊').strip().removesuffix('分别')):
            item = _DEADLINE.fullmatch(re.sub('领奖$', '领取奖励', term.removesuffix('的')) + '截止')
            if not item:
                owner = ''
                continue
            owner = item['title'] or owner
            found = True
            if (item['verb'] == requested['verb']
                    and owner.removesuffix('的') == requested['title'].removesuffix('的')):
                return True
    return False if found and requested['title'] else None


def _asked_schedule(name, query):
    """Share an explicit subject across a list of time questions only."""
    schedule = _SCHEDULE.fullmatch(name)
    if not schedule or not _TIME_QUERY.search(query):
        return False
    subject, action = schedule['subject'], schedule['action']
    for clause in re.split(r'[。!?;\n]', query):
        shown = ''
        for part in re.split(r'[、,]', clause):
            timed = _TIME_QUERY.search(part)
            if not timed:
                shown = ''
                continue
            prefix = _ASK_PREFIX.sub('', part[:timed.start()].strip()).removeprefix('/聊').strip()
            if prefix:
                shown = prefix.removesuffix('的')
            predicate = part[timed.end():].strip()
            if shown == subject and predicate.removesuffix('呢') == action:
                return True
            if action == '发放' and subject == shown + '奖励' and predicate.removesuffix('呢') in ('发奖励', '发放奖励'):
                return True
    return False


_HOW_TO_CLAIM = re.compile(r'(?:怎么|怎样|如何)(?:领取?|拿到?|获得|获取)$')
_DIRECT_PROPERTY = re.compile(r'(?:奖励|报酬|奖品|步骤|' + _REQUEST_FIELD.pattern + r')$')


_EFFECT_FIELD = r'(伤害倍率|持续时间|触发概率|触发条件|倍率|概率|加成|效果)'
_EFFECT_LABEL = re.compile(r'([\w-]{2,24}?)的?\s*' + _EFFECT_FIELD)
_EFFECT_SEPARATOR = r'\s*(?:的|[:：])?\s*'
_SHORT_DURATION = r'持续\s*(?:为)?\s*\d+(?:\.\d+)?\s*(?:秒钟?|分钟)'
_LISTED_DURATION = re.compile(r'[\w-]{2,24}?' + _EFFECT_SEPARATOR + _SHORT_DURATION)
_RECOVERY_AMOUNT = r'恢复\s*(?:生命值?\s*)?\d+(?:\.\d+)?\s*点(?:生命值?)?'
_NOTICE_CLOCK = re.compile(
    r'(?P<amount>' + _RECOVERY_AMOUNT + r'|(?:提升|提高|增加|减少|降低|回复|治疗|造成)[^\W\d_]{0,12}\d+(?:\.\d+)?点)'
    r'|(?<![\d.])' + _HOUR + _ZONE + _CLOCK_END, re.I)
_RECOVERY_EFFECT = re.compile(r'(?:(?:' + _BOTH.pattern + r'|日服|国际服)[: ]*)?([\w-]{2,24}?)'
                              + _EFFECT_SEPARATOR + r'(?:效果(?:为|是)?)?' + _RECOVERY_AMOUNT)
_EFFECT_HEAD = re.compile(r'([\w-]{2,32}?)' + _EFFECT_SEPARATOR + _EFFECT_FIELD)


def _effect_owners(claim, field):
    text = _normalize_label(claim)
    text = re.sub(r'^(?:' + _BOTH.pattern + r'|日服|国际服)[: ]*的?', '', text)
    text = re.sub(r'^(?:涉及|包括|包含|获得)', '', text, count=1)
    shared = _shared_value(text)
    heads = text[:shared.start()] if shared else text
    owners, pending = set(), []
    for item in _NAMED_LIST.split(heads):
        item = item.strip()
        if match := _EFFECT_HEAD.match(item):
            if match[2].endswith(field):
                owners.add(match[1])
                owners.update(pending)
            pending.clear()
        elif shared and re.fullmatch(r'[\w-]{2,24}', item):
            pending.append(item.removesuffix('的'))
    return owners


def _effect_requests(query):
    """Return a scope for each explicitly named skill, never a product of two lists."""
    if '效果' not in query or _BOTH.search(query):
        return []
    # Remove a single shared region only for parsing the names. Validation
    # still receives the original question with its region intact.
    if len(_REGION.findall(query)) == 1:
        query = re.sub(r'^(?:在\s*)?(?:日服|国际服)\s*(?:[:：,，]\s*)?的?|在\s*(?:日服|国际服)\s*(?:中|里)?'
                       r'(?=(?:这[几两二三四五六\d][个种项类]技能)?的?(?:分别|都)?(?:是|有)?(?:什么|哪些)?效果)', '', query, count=1)
    if _REGION.search(query):
        return []
    query = re.sub(r'^(?:请)?(?:给我|帮我)?(?:对比|比较|介绍|讲讲|说说)?(?:一下)?', '', query)
    query = _DIRECT_ASK.sub('', query)
    query = re.sub(r'[,，]\s*具体数值$', '', query)
    # A restriction may precede the list or follow a question mark.
    # Conflicting selections cannot define one shared predicate.
    selector = r'只(?:说|要|问|查|看)' + _EFFECT_FIELD
    leading = re.match(selector + r'\s*[,，]\s*', query)
    trailing = re.search(r'[,，?？]\s*' + selector + r'$', query)
    if leading and trailing:
        return []
    if leading:
        query = query[leading.end():]
    elif trailing:
        query = re.sub(r'[,，]\s*具体数值$', '', query[:trailing.start()])
    selected = leading or trailing
    parts = [part.strip() for part in _NAMED_LIST.split(query)]
    if not 2 <= len(parts) <= _MAX_OPEN_GAPS:
        return []
    # "A 的效果和 B 的持续时间" binds each property independently.
    separate = [_EFFECT_LABEL.fullmatch(part) for part in parts]
    if all(separate):
        return [(m[1], m[2]) for m in separate] if not selected else []
    # "A、B 这两种技能的效果" has a single shared predicate.
    if any(separate[:-1]):
        return []
    last = re.fullmatch(r'([\w-]{2,24}?)(?:这[几两二三四五六\d][个种项类])?(?:技能)?'
                        r'的?(?:分别|都)?(?:是|有)?(?:什么|哪些)?效果', parts[-1])
    if not last:
        return []
    names = [*parts[:-1], last[1]]
    if any(not re.fullmatch(r'[\w-]{2,24}', name) or _PREDICATE.search(name) for name in names):
        return []
    return [(name, selected[1] if selected else '效果') for name in names]


def _scoped_effect_label(name, query, server):
    # Only compare names inside the requested scope. With no explicit
    # server, use the active one, never a guess from the proposed label.
    if '效果' in query and (area := _REGION.match(name)) and not _BOTH.search(query):
        regions = set(_REGION.findall(query))
        if not regions and server in ('jp', 'intl'):
            regions = {'日服' if server == 'jp' else '国际服'}
        if regions == {area[0]}:
            return name[area.end():].lstrip(':： ')
    return name


def _listed_effect(label, question, requirements, previous):
    """Identify a list of owners followed by a shared request for effects."""
    if len(requirements) < 2 or not (slot := _EFFECT_LABEL.fullmatch(label)):
        return None
    if not re.search(r'效果|数值|机制|持续|概率|倍率', question):
        return None
    query = question.rstrip('。?! ')
    if previous and re.fullmatch(r'这几[个种项](?:技能|效果)(?:都)?(?:有)?(?:什么)?(?:效果)?(?:,具体数值)?', query):
        query = _normalize_label(previous).rstrip('。?! ')
    query = re.sub(r'^(?:请)?(?:给我|帮我|先)?(?:对比|比较|介绍|讲讲|说说)?(?:一下)?'
                   r'(?:(?:不同类型|各类|不同种类)的?技能)?', '', query)
    if requests := _effect_requests(query):
        return any(slot[1] == owner and (field == '效果' or slot[2].endswith(field))
                   for owner, field in requests)
    names = {_normalize_label(row['label']) for row in requirements if row['knowledge']}
    owners_by_length = sorted({m[1] for n in names if (m := _EFFECT_LABEL.fullmatch(n))}, key=len, reverse=True)
    owners = set()
    fields = []
    for part in re.split(r'[,、和与及?]', query):
        part = part.strip()
        if owner := next((n for n in owners_by_length if part.startswith(n)), ''):
            if fields:
                # Independent clauses such as “A 的概率和 B 的倍率”.
                return None
            owners.add(owner)
            part = part[len(owner):].strip()
        if not part:
            continue
        field = re.sub(r'^(?:只(?:说|要|问|查))?的?(?:这[几两二三四五六七八九\d][个种项类])?(?:技能)?的?'
                       r'(?:都|具体)?(?:是|有)?(?:什么)?', '', part)
        field = re.sub(r'(?:都?(?:讲讲|说说)|呢|(?:分别|各)?是多少)$', '', field)
        if field in ('能持续几秒', '持续几秒'):
            field = '持续时间'
        if field not in ('', '效果', '数值', '机制', '倍率', '概率', '持续时间', '触发条件', '伤害倍率',
                         '触发概率', '加成'):
            return None
        fields.append(field)
    specific = [f for f in fields if f not in ('', '效果', '数值', '机制')]
    if not owners or not fields or len(owners) == 1 and len(specific) < 2:
        return None
    return slot[1] in owners and (not specific or any(slot[2].endswith(f) for f in specific))


def _asked_for_fact(row, question, requirements, previous='', *, server='') -> bool | None:
    """True for a named request, False for a conflict, None for implicit scope.

    A verified link can resolve an implicit request, never a contradiction.
    """
    if not question:
        return None
    if not row.get('entity_refs') and (request := _requested_bonus(question)) and request.metrics:
        if metric := request.field(row['label']):
            return metric in request.metrics
    name = _normalize_label(row['label'])
    if not re.fullmatch(r'[a-z0-9\u3400-\u9fff·・ \-]{1,32}', name) or re.search(r'\d{5}', name):
        return None
    if row.get('evidence') and '数值' in question and _category_value(name):
        # An overview requests values for its named categories. A shared
        # property name cannot identify or disqualify a particular category.
        if _slot_name(name) in _listed_requirements(question):
            return None
    query = _comparison_query(question).replace('通用', '共用')
    if re.search('[·・]', name) and not _literal_dotted_owner(name, query):
        return None
    name = _BOTH.sub('双服', name).replace('底层机制', '机制')
    for left, right in re.findall(r'([\u3400-\u9fff]{2})与([\u3400-\u9fff]{2})', name):
        query = re.sub(left + '[与和]' + right, left + right, query)
    if '与' in name:
        left, right = name.split('与', 1)
        for phrase in re.split(r'[，,。！？!?；;\n]', query):
            items = _NAMED_LIST.split(phrase)
            if any(_cjk_covered(left, a) and b.strip().startswith(right)
                   for a, b in zip(items, items[1:])):
                return True
    if '双服' in query or _REGION.search(query):
        name = _measure_label(name, query)
    if '双服' in query and not _REGION.search(query):
        name = _REGION.sub('双服', name).removesuffix('差异')
        if name.endswith('运营例外') and any(
                _cjk_covered(name, p) for p in re.split(r'[，,。！？!?；;]', query)):
            return True
    if '截止' in name:
        # In a notice, "A 的奖励和截止时间" gives both fields the same
        # owner. Only a bare second field may borrow that exact name and scope.
        column = name in ('双服截止时间', '双服截止日期')
        if column or (name.endswith(('截止时间', '截止日期')) and _NOTICE_OWNER.fullmatch(name[:-4])):
            for clause in re.split(r'[。!?;,\n]', query):
                pair = _NAMED_LIST.split(_ASK_PREFIX.sub('', clause.strip()))
                if len(pair) != 2 or not pair[0].endswith('奖励'):
                    continue
                if not re.fullmatch(name[-4:] + r'(?:分别|各自|各)?[是为]?(?:什么|多少|哪天|几号|几点|什么时候|何时|呢)?', pair[1]):
                    continue
                owner = pair[0][:-2].removesuffix('的')
                if column and owner.startswith('双服') and _NOTICE_OWNER.fullmatch(owner[2:]):
                    return True
                if owner.startswith('双服') and (region := _REGION.match(name)):
                    owner = region[0] + owner[2:]
                if owner == name[:-4].removesuffix('的'):
                    return True
        relevant = _requested_deadline(name, query)
        if relevant is not None:
            return relevant
    # Accept field-only time and redemption questions for one explicit task.
    if len(_NAMED_ENTRY.findall(query)) == 1:
        if name in ('截止时间', '截止日期') and re.search(
                r'(?:什么时候|何时|哪天|几号|几点)(?:截止|结束)|(?:截止|结束)(?:到|在|是)?(?:什么时候|何时|哪天|几号|几点)', query):
            return True
        if name == '完成期限' and re.search(r'最晚.*(?:完成|做完)', query):
            return True
        if name in ('领取次数', '领取上限') and re.search(r'(?:反复|重复|多次)领|领(?:取)?几次', query):
            return True
    if _asked_schedule(name, query):
        return True
    latin, runs = _LATIN.findall(name), _CJK.findall(name)
    if not latin and not runs:
        return None
    if (name.endswith('领取上限') and (owner := _adjacent_cap_owner(query))
            and name.removesuffix('领取上限').removesuffix('的') == owner):
        return True
    parts = list(dict.fromkeys(_question_parts(query, name, requirements)))
    if any(all(_ascii_match(word, item) for word in latin) and
           all(_cjk_covered(word, item) for word in runs) for item in parts):
        return True
    # A neighbouring question can ask for a different subject's time.
    # An omitted suffix is allowed only beside its own time question.
    if (name.endswith(('时间', '日期', '时刻')) and (event := _SCHEDULE.fullmatch(name))
            and any(_TIME_QUERY.search(item) and _cjk_covered(name[:-2], item)
                    and re.search(event['action'] + r'(?=$|[呢的]|[日时几]|是|到|在|何|哪)', item)
                    for item in parts)):
        return True
    # "A's effect and B's duration" asks for A by name. A visible
    # quote can answer it even when the plan omitted the citation. A
    # general skill overview still needs independently verified links.
    effect_name = _scoped_effect_label(name, query, server)
    if '效果' in query and (slot := _EFFECT_LABEL.fullmatch(effect_name)):
        effects = _effect_requests(_ASK_PREFIX.sub('', query))
        if slot[2] == '效果' and row.get('evidence') and effects:
            return None if any(owner == slot[1] for owner, _ in effects) else False
        if (slot[1], slot[2]) in effects and slot[2] != '效果':
            return True
        if (slot[1], '效果') in effects and any(field != '效果' for _, field in effects):
            return True
    if row.get('evidence'):
        shared = _listed_effect(effect_name, query, requirements, previous)
        if shared is not None:
            # None still requires a verified link. A broad prompt alone
            # cannot supply evidence or fill an unbound requirement.
            return None if shared else False
    field = _REQUEST_FIELD.search(name)
    if field and len(name[:field.start()].rstrip('的 ')) >= 2:
        subject = name[:field.start()].rstrip('的 ')
        # A sibling limit does not invalidate an exact, independently
        # requested claim. Keep requiring a verified link for that clause.
        if (field[0] == '领取条件' and row.get('evidence')
                and any(part.startswith(subject) and _HOW_TO_CLAIM.fullmatch(part[len(subject):])
                        for part in parts)):
            return None
        for part in parts:
            if field[0] in part:
                return False
            if subject in part and _REQUEST_FIELD.search(part.partition(subject)[-1]):
                return False
            other = _REQUEST_FIELD.search(part)
            if other and other.start() >= 2 and len(other[0]) >= 4:
                return False
    # A new lookup can supply a valid link for a different question. Reject
    # a conflicting, explicitly requested property, not an implicit follow-up.
    slot = _DIRECT_PROPERTY.search(name)
    if slot and not any(slot[0] in part for part in parts):
        owner = name[:slot.start()].rstrip('的 ')
        conflict = False
        for part in parts:
            item = re.sub(r'(?:是|有|为)?(?:什么|哪些|多少|几点|几次)?[呢吗吧]?$', '', part)
            claim = _HOW_TO_CLAIM.search(item)
            if claim:
                item = item[:claim.start()]
            wanted = _DIRECT_PROPERTY.search(item)
            # An overview of several mechanics can include different kinds
            # of numbers. Keep the link implicit. A specific property such
            # as "加成数值" still excludes an unrelated probability.
            if (wanted and wanted[0] == '数值' and not _REQUEST_FIELD.search(item[:wanted.start()])
                    and re.search(r'几[类种]|各[类种项]|不同|类型|所有', item)
                    and (slot[0].endswith(('概率', '数量', '加成', '倍率', '上限', '下限', '阈值'))
                         or slot[0] in ('触发时间', '生效时间') and _slot_name(name) in _listed_requirements(question))):
                continue
            if wanted and wanted.start() >= 2 and wanted[0] not in name:
                conflict = True
            elif claim and slot[0].endswith(('上限', '下限')):
                # A limit is not a way to obtain an item, even for the
                # same subject. A separate explicit limit is handled above.
                conflict = True
            elif claim and owner:
                # A new name can contain the old one. Compare whole subjects;
                # a demonstrative alone does not name a different owner.
                subject = re.sub(r'^(?:那么?(?![个张些种])|请问|想问|我想知道|换个话题|换个问题)+', '', item)
                if owner in (item, subject):
                    break
                if (len(subject) >= 2 and not re.fullmatch(
                        r'[这那](?:个|张|些|种)(?:牌|卡|券)?|现在|到底|具体', subject)):
                    conflict = True
            elif owner and owner in part:
                # Another clause can ask for this owner in natural language.
                break
        else:
            if conflict:
                return False
    if (re.search(r'每[日周月年次]|单次', name)
            and re.search(r'每[天日周月年次]|单次', query)):
        return False
    if re.search(r'在哪(?:里)?|位置|地点', query):
        if not re.search(r'位置|地点|入口|渠道|方法|途径', name):
            return False
    if name.endswith('运营例外') and any('剩余' in p for p in parts):
        return False
    if len(parts) > 1:
        for i in range(2, len(name) - 1):
            who, field = name[:i].rstrip('的 '), name[i:].lstrip('的 ')
            if len(who) >= 2 and len(field) >= 2 and any(who in p for p in parts) and any(field in p for p in parts):
                if not any(who in p and field in p for p in parts):
                    return False
    return None


def _unanswered_names(question, requirements, missing, asked):
    if any(row['entity_refs'] for row in missing):
        return ''
    if len(requirements) == 2 and len(missing) == 1:
        other = next(row for row in requirements if row is not missing[0])
        if not other['entity_refs'] and other['knowledge'] and _exchange_owner(question, other['label']):
            return '兑换上限' if other['label'].endswith('地点') else '兑换地点'
    if not any(asked(row) is False for row in missing):
        names = _missing_names(missing, question)
        if names:
            return names
        # “Both servers, separately” names two columns even if the
        # question does not spell out the two server names.
        if len(requirements) == 2 and len(missing) == 1:
            name = missing[0]['label']
            if name in ('截止时间', '截止日期', '完成期限', '领取次数', '领取上限') and asked(missing[0]):
                return name
            region = _REGION.match(name)
            if region and _paired_scope_for_field(question, name):
                field = name[region.end():]
                if {r['label'] for r in requirements} == {'日服' + field, '国际服' + field}:
                    names = _missing_names(missing, _BOTH.sub('日服和国际服', _comparison_query(question)))
                    if names:
                        return names
        # The requirement can spell out that a number or unit is needed.
        # Only use a shorter form if the user actually used that wording.
        short = [dict(label=re.sub(r'(?<=时间)单位$|(?<=加成)数值$', '', row['label'])) for row in missing]
        for item in short:
            if (item['label'].endswith(('日期', '时间', '时刻')) and _TIME_QUERY.search(question)
                    and _SCHEDULE.fullmatch(item['label'])):
                item['label'] = item['label'][:-2]
            if item['label'].endswith('演出') and item['label'][:-2] + '打' in question:
                item['label'] = item['label'][:-2]
        return _missing_names(short, question)
    # A model may have paired the right property with the wrong owner.
    # Quote a gap only when all other items match a literal user list.
    # This never assigns evidence or changes the plan.
    if len(missing) != 1 or any(not row['knowledge'] for row in requirements):
        return ''
    asked = re.sub(r'(?:分别|各自)?(?:是|为)?(?:什么|多少)[？?。\s]*$', '', question.strip())
    items = {_claim_key(item): item for item in _asked_items(asked.rstrip('？?。'))}
    if len(items) != len(requirements):
        return ''
    for row in requirements:
        if row is not missing[0] and items.pop(_claim_key(row['label']), None) is None:
            return ''
    if len(items) != 1:
        return ''
    name = next(iter(items.values()))
    if not re.fullmatch(r'[\u3400-\u9fff]{4,24}', name) or _ANAPHORA.match(name):
        return ''
    field = _REQUEST_FIELD.search(missing[0]['label'])
    if not field or not name.endswith(field[0]):
        return ''
    subject = name[:-len(field[0])].rstrip('的')
    return name if len(subject) >= 2 and not subject.startswith(('这', '那', '另')) else ''


def _reply_clauses(text):
    return [clause.strip() for clause in re.split('[，,。;；\n]', text)
            if clause.strip()]


def _document_field(question):
    # The document can be named only in a heading. Keep the original
    # question for source checks and match the field in its body.
    if len(set(_COLOR.findall(question))) == 1:
        return re.sub(r'^((?:日服|国际服|双服|两服)?)[\u3400-\u9fff]色资料[里中]?的(?=.)', r'\1', question)
    return question


def cancelled_knowledge_reply(task, leases, replacement, server):
    """Only an explicit, new lookup can contribute a quote after cancellation."""
    text = '已取消原任务。'
    if not replacement:
        return text
    sources = [] if task.input_limited else _approved_sources(task, leases)
    request = _requested_bonus(replacement)
    items = ([m + '加成' for m in request.names] if request and request.metrics else
             list(_asked_items(_document_field(_direct_measure_label(_bonus_query(replacement))))))
    quotes = []
    owner = ''
    missing = []
    for item in items:
        label = item
        if subject := _SUBJECT.match(item):
            owner = subject[1]
        elif owner and _PROPERTY.fullmatch(item):
            item = owner + '的' + item
        else:
            owner = ''
        hit = _resolve_claim(sources, item, None, replacement, None, server=server)
        if hit:
            quotes = _append_excerpt(quotes, hit[0].rstrip('。'))
        else:
            missing.append(dict(label=label))
    if quotes:
        text += '；'.join(quotes) + '。'
        if missing:
            text += (_missing_names(missing, replacement) or '其余项目') + '没查到能确认的资料。'
        return text
    return text + '新问题没查到能确认的资料。'


_DIRECT_RULE_FIELD = re.compile(
    r'(?:(?:每[日周月年次])?(?:领取|购买|兑换|叠加|使用)上限|伤害倍率|触发概率|触发条件|持续时间|持续时长|'
    r'冷却(?:时间|时长)?|加成|倍率|概率|上限|下限|阈值|消耗|间隔|数量|价格|次数|时长)$')
_DIRECT_ASK = re.compile(
    r'(?:(?:分别|各自|各|都)?(?:是|有|为)?(?:多少秒|几秒|多久|多少次|多少|多高|多大|几倍|几点|几次|几抽|什么|呢))?[？?。！!\s]*$')


def _direct_measure_label(query):
    # Strip the trailing scope only for field parsing. The original
    # question still determines which server can supply evidence.
    first, *rest = re.split(r'[？?。！!]', query, maxsplit=1)
    if rest and _DIRECT_ASK.sub('', first).strip().endswith('上限') and not _REQUEST_FIELD.search(rest[0]):
        query = first
    label = _DIRECT_ASK.sub('', query).strip()
    return re.sub(r'(?<=上限)\s*(?:（(?:日服|国际服)）|\((?:日服|国际服)\))$', '', label)


def _direct_fields(label):
    """Expand adjacent names or fields, never infer a requirement from the draft."""
    items = [part.strip() for part in _NAMED_LIST.split(label)]
    if (not 2 <= len(items) <= _MAX_OPEN_GAPS or _BOTH.search(label) or _REGION.search(label)
            or any(not re.fullmatch(_DIRECT_ITEM + r'|\w', item) or _QUESTION_LIST.search(item)
                   or _ANAPHORA.match(item) for item in items)):
        return []
    # "A and B's bonus" has two owners of one field. In "A's bonus and
    # duration" the field names instead share a single explicit owner.
    fields = [_DIRECT_RULE_FIELD.search(item) for item in items]
    if fields[-1] and not any(fields[:-1]):
        last = items[-1][:fields[-1].start()].rstrip('的 ')
        # A shared skill descriptor belongs to the list, not the last name.
        if re.fullmatch(_EFFECT_FIELD, fields[-1][0]):
            last = re.sub(r'这[几两二三四五六\d][个种项类]技能$', '', last)
        if not last:
            return []
        # A value with its own predicate should never become a name.
        if any(_PREDICATE.search(x) for x in items[:-1]):
            return []
        names = [name + fields[-1][0] for name in [*items[:-1], last]]
        return [(name, name) for name in names]
    names = []
    owner = ''
    prefixes = set()
    for item, field in zip(items, fields):
        if field:
            prefix = item[:field.start()].rstrip('的 ')
            if prefix:
                owner = prefix
                prefixes.add(owner)
            elif not owner:
                return []
            elif item == items[-1] and (subject := _adjacent_cap_owner(label)):
                owner = subject
            elif len(prefixes) > 1 and _CLAIM_CAP.fullmatch(item) and not _SUBJECT.match(names[-1][1]):
                # Distinct compact measures do not name a shared owner
                # for a separate claim cap. Require the field itself.
                owner = ''
            names.append((owner + field[0], item))
        else:
            owner = ''
            names.append((item, item))
    return names if len(set(name for name, _ in names)) == len(names) else []


_CLAIM_CAP = re.compile(r'领取上限(?:分别|各自|各|都)?(?:是|有|为)?(?:多少次?|几次|吗|呢)?[?!。]*$')


def _adjacent_cap_owner(query):
    # "B's refresh interval and claim cap" names B, not "B's refresh".
    # The possessive identifies the requested owner. The quote must name it too.
    parts = _NAMED_LIST.split(_normalize_label(query))
    if len(parts) < 2 or not _CLAIM_CAP.fullmatch(parts[-1].strip()):
        return ''
    item = parts[-2].strip()
    subject = _SUBJECT.match(item)
    field = _DIRECT_RULE_FIELD.search(item)
    if (subject and field and field.start() > subject.end() and '的' not in item[subject.end():]
            and not _REGION.search(item) and not _BOTH.search(item)):
        return subject[1]
    return ''


def requests_skill_effects(question):
    return bool(_effect_requests(_ASK_PREFIX.sub('', unicodedata.normalize('NFKC', question).strip())))


_DEADLINE_LABELS = ('截止时间', '截止日期', '结束时间', '结束日期')


_MEASURE_CONFIRMATION = re.compile(
    r'(冷却(?:时间|时长)?|补给间隔|(?:领取|兑换|叠加)上限)\s*(?:是|为)?\s*'
    r'\d+(?:\.\d+)?\s*(?:秒钟?|分钟|次|层)(?:对吗|吗|么|对不对|(?=\?))[\s?。!]*$')


_BONUS_CONFIRMATION = re.compile(
    r'(加成)\s*(?:是|为|有)?\s*[+-]?\d+(?:\.\d+)?\s*%\s*(?:对吗|吗|么|对不对|(?=\?))[\s?。!]*$')


def _measure_question(question):
    # A suggested number asks for verification. Look up the named field
    # without making the suggestion part of the subject or evidence.
    if '加成' in question:
        question = _BONUS_CONFIRMATION.sub(r'\1', question)
    return _MEASURE_CONFIRMATION.sub(r'\1', question)


def requests_quantity_field(question):
    # The user can name a measure without asking "how much". Use the
    # same field boundaries as the direct lookup, never the draft.
    if re.search(r'翻译|改写|复述|假设|如果|已知|设定|举例', question):
        return False
    query = _direct_measure_label(_measure_question(unicodedata.normalize('NFKC', question).strip()))
    if query.endswith(_DEADLINE_LABELS):
        subject = _ASK_PREFIX.sub('', query)
        subject = re.sub(r'^(?:日服|国际服)[:：\s]*的?', '', subject)
        # A server alone still calls for checking a numeric draft, but
        # it cannot establish which event the user means.
        if subject in _DEADLINE_LABELS:
            return bool(_REGION.search(query))
        return bool(_SCHEDULE.fullmatch(subject) and not _REGION.search(subject))
    return bool(_DIRECT_RULE_FIELD.search(query))


def requests_skill_values(question):
    """An explicit multi-field rule question needs evidence even if search was skipped."""
    if re.search(r'翻译|改写|复述|假设|如果|已知|设定|举例', question):
        return False
    query = _ASK_PREFIX.sub('', unicodedata.normalize('NFKC', question).strip())
    if _CLAIM_CAP.search(query):
        return True
    if not _NAMED_LIST.search(query):
        return False
    # A list can explicitly request skill values even when its regional
    # qualifiers cannot be distributed safely across the individual names.
    if '效果' in query and '技能' in query and re.search(r'什么|哪些|数值|多少|倍率|概率|持续时间|加成', query):
        return True
    if _effect_requests(query):
        return bool(re.search(r'技能|数值|多少|倍率|概率|持续时间|加成', query))
    if not re.search(r'多少|几倍|几次|几点|多高|多大|数值', query):
        return False
    items = _direct_fields(_DIRECT_ASK.sub('', query))
    return bool(items) and all(_EFFECT_LABEL.fullmatch(label) for label, _ in items)


def _effect_fields(sources, owner, field):
    pattern = re.compile(re.escape(owner) + _EFFECT_SEPARATOR + _EFFECT_FIELD)
    fields = dict.fromkeys(m[1] for _, chunk in sources for m in pattern.finditer(chunk.text)
                           if field == '效果' or m[1].endswith(field))
    if field in ('效果', '持续时间') and any(re.search(re.escape(owner) + _EFFECT_SEPARATOR + _SHORT_DURATION,
                                                  chunk.text) for _, chunk in sources):
        fields['持续时间'] = None
    if field == '效果' and any(re.search(re.escape(owner) + _EFFECT_SEPARATOR + _RECOVERY_AMOUNT, chunk.text)
                             for _, chunk in sources):
        fields['效果'] = None
    return fields


def _effect_reply(sources, question, server, requests):
    if server and not _server_matches(server, question, None):
        return None
    # Extract possible field names only. Each complete quote must still pass
    # the normal scope, withdrawal, owner and contradiction checks.
    parts, missing = [], []
    for owner, field in requests:
        found = False
        for prop in _effect_fields(sources, owner, field):
            hit = _resolve_claim(sources, owner + prop, None, question, None, server=server)
            if hit:
                parts = _append_excerpt(parts, hit[0].rstrip('。'))
                found = True
        if not found:
            missing.append(owner + field)
    return _direct_list_result(parts, missing, len(requests))


def _direct_list_reply(sources, question, server, items):
    parts = []
    missing = []
    for label, display in items:
        hit = _resolve_claim(sources, label, None, question, None, server=server)
        if hit:
            parts = _append_excerpt(parts, hit[0].rstrip('。'))
        else:
            missing.append(display)
    return _direct_list_result(parts, missing, len(items))


def _direct_list_result(parts, missing, total):
    if not parts:
        return None
    text = '；'.join(parts) + '。'
    if missing:
        text += '、'.join(missing) + '没查到能确认的资料。'
    return text, dict(reply_confirmed=total - len(missing), reply_source='local')


def duration_question(question):
    return re.sub(r'(?:(?<!技)能|会|可)?持续(?:(?:多少秒|几秒(?:钟)?|几分钟|多少分钟|多久|多长时间)(?:呢)?'
                  r'|(?:时间)?(?:为|是)?\s*\d+(?:\.\d+)?\s*(?:秒钟?|分钟)(?:(?:对|是真的|是)?吗|(?=[?？])))(?=[?？。!！]*$)',
                  '持续时间', question)


@dataclass(frozen=True)
class _SiteExcerpt:
    server: str
    text: str
    chunk_id: str


def site_list_reply(task, fields, question, server):
    """Read visible site text for this turn only, never creating knowledge links."""
    sources = []
    for region, value in fields:
        if region in ('jp', 'intl') and (not server or region == server):
            excerpt = _SiteExcerpt(region, value, f'site:{len(sources)}')
            sources.append((excerpt, excerpt))
    if task.turn_evidence_rejected or len({source.server for source, _ in sources}) != 1:
        sources = []
    text, info = _quantity_from_sources(task, sources, question, server)
    return text.replace('；', '。'), info


_PLAIN_AMOUNT = re.compile(
    r'(?P<label>[\w ]{2,48}?)(?:' + _IN_MODE + r')?\s*(?P<pair>分别)?[为是:：]\s*'
    r'(?=第?\s*[+-]?\d)')
_BARE_AMOUNT = re.compile(r'(?P<label>[\w ]{1,36}?(?:' + _SCALAR_FIELD + r'))\s+(?=[+-]?\d)')
_OVERVIEW_FIELD = re.compile(r'(?:' + _SCALAR_FIELD + r'|加成|倍率|上限|下限|阈值)$')
_SCOPE_CHANGE = re.compile(r'只|仅|不|别|除|先|取消')
_DRAFT_BREAK = r'[。；\n]'


def _amount_label(part):
    """Locate a candidate field only. Its draft value is never evidence."""
    body = _AMOUNT_PREFIX.sub('', part.strip())
    amount = _PLAIN_AMOUNT.match(body) or _BARE_AMOUNT.match(body)
    if not amount:
        return ''
    label = amount['label'].strip()
    if amount.groupdict().get('pair'):
        parts = re.split(_JOIN, re.split('[，,]', body[amount.end():], 1)[0])
        if '与' not in label or len(parts)!=2 or not all(_SCALAR_VALUE.fullmatch(s.strip()) for s in parts):
            return ''
    elif '与' in label and _slot_name(label) in _MISSION_NAMES.values():
        return ''
    return label


def _checked_quantities(sources, question, text, server):
    """Use a draft only to locate fields. Keep the source's own scope and restrictions."""
    names = _listed_requirements(question)
    groups = names if set(names) <= set(_MISSION_NAMES.values()) else ()
    checked = {}
    parts = re.split(_DRAFT_BREAK, text)
    end = 0
    for i, part in enumerate(parts):
        if i < end:
            continue
        label = _amount_label(part)
        if not label:
            continue
        if groups and _slot_name(label) not in groups:
            continue
        if (not groups and not any(label in chunk.text for _, chunk in sources)
                and not (_slot_name(label) in _MISSION_NAMES.values() and _OVERVIEW_FIELD.search(label))):
            continue
        if label not in checked:
            if len(checked) >= _MAX_READ_ITEMS:
                continue
            hit = _resolve_claim(sources, label, None, question, None, server=server)
            checked[label] = hit[0] if hit else ''
        # Remove separate draft restrictions, including an altered or
        # partial one. The full validated excerpt already carries them.
        end = i + 1
        while end < len(parts) and _POST_LIMIT.match(parts[end].strip()):
            end += 1
        yield i, end, label, checked[label]


def _group_amounts(sources, question, server):
    """Reconstruct a closed numeric overview directly from visible statements."""
    names = _listed_requirements(question)
    if (not names or '数值' not in question or _SCOPE_CHANGE.search(question)
            or not set(names) <= set(_MISSION_NAMES.values())):
        return None
    fields = {}
    for _, chunk in sources:
        for part in re.split(r'[。；\n]', chunk.text):
            label = _amount_label(part)
            if not label or len(fields) >= _MAX_READ_ITEMS:
                continue
            name = _slot_name(label)
            properties = label.split('与')
            if (name in names and name != label and not _RANKING.search(label)
                    and (_category_value(label) or len(properties)<=2
                         and all(_OVERVIEW_FIELD.search(field.strip()) for field in properties))):
                fields[label] = name
    quotes, covered = [], set()
    for label, name in fields.items():
        hit = _resolve_claim(sources, label, None, question, None, server=server)
        if hit:
            quotes = _append_excerpt(quotes, hit[0])
            covered.add(name)
    if not quotes:
        return '没查到能确认的资料。'
    missing = [name for name in names if name not in covered]
    if missing:
        quotes.append('、'.join(missing) + '没查到')
    return '。'.join(quotes) + '。'


def compact_source_quotes(task, leases, question, draft, shortened, server):
    """Protect a plain numeric list against loss or substitution during compression."""
    if (task.goal or task.priority_only or task.turn_knowledge_requested or task.turn_cancelled
            or task.turn_evidence_rejected or task.input_limited
            or not re.search(r'[各几多][类种项]', question) or _SCOPE_CHANGE.search(question)):
        return shortened
    sources = _approved_sources(task, leases)
    overview = _group_amounts(sources, question, server)
    if overview:
        return overview
    if not sources or len({(scope, chunk.key) for scope, chunk in sources}) != 1:
        return restore_quote_limits(task, leases, shortened, question, server)
    quotes, missing = [], []
    for _, _, label, excerpt in _checked_quantities(sources, question, draft, server):
        if excerpt:
            quotes = _append_excerpt(quotes, excerpt)
        elif label not in missing:
            missing.append(label)
    if len(quotes) + len(missing) >= 2:
        if not quotes:
            return '没查到能确认的资料。'
        if missing:
            quotes.append('、'.join(missing) + '没查到')
        return '。'.join(quotes) + '。'
    return restore_quote_limits(task, leases, shortened, question, server)


def restore_quote_limits(task, leases, text, question, server):
    """A verbatim quantity followed by a use restriction is not a standalone quote."""
    if (task.input_limited or task.turn_evidence_rejected or task.turn_cancelled
            or task.turn_corrected or task.priority_only or _SCOPE_CHANGE.search(question)):
        return text
    sources = _approved_sources(task, leases)
    if not task.goal and any(gap.startswith('knowledge_') for gap in task.open_gaps):
        names = _listed_requirements(question)
        if len(names) >= 2 and all('的' in name for name in names):
            # Preserve a missing item even if the draft only answered a
            # different part. Do not treat the lookup itself as a receipt.
            result = _direct_list_reply(sources, question, server, [(name, name) for name in names])
            return result[0] if result else '没查到能确认的资料。'
    overview = _group_amounts(sources, question, server)
    if overview:
        return overview
    parts = re.split('(' + _DRAFT_BREAK + ')', text)
    for i, end, label, excerpt in reversed(list(_checked_quantities(sources, question, text, server))):
        name = _slot_name(label)
        prefix = name if name in _MISSION_NAMES.values() else ''
        parts[2*i:2*end-1] = [excerpt or prefix + '没查到能确认的资料']
    return ''.join(parts)


def _trigger_quote(sources, question, server):
    """A single scoped paragraph can state a threshold as a predicate, without repeating its heading."""
    if len(sources) != 1 or server not in ('jp', 'intl'):
        return
    area = '日服' if server == 'jp' else '国际服'
    target = re.fullmatch(area + r'的?([\u3400-\u9fffA-Za-z]{2,20}?)的?触发条件(?:是什么|呢)?[？?。]?', question.strip())
    if not target or _ANAPHORA.match(target[1]) or _QUESTION_LIST.search(target[1]):
        return
    scope, chunk = sources[0]
    if (scope.server != server or getattr(chunk, 'servers', None) != (server,) or chunk.limitations
            or scope.version or scope.date or chunk.applicability.mode != 'current'):
        return
    # Match the complete source, never a matching piece of a multi-clause rule.
    # Neither the section nor the model draft may provide the subject or value.
    statement = re.fullmatch(
        r'#{1,6} +触发条件\n(' + re.escape(target[1]) +
        r'在[\u3400-\u9fffA-Za-z]{1,8}(?:达到|超过|高于|低于|满)'
        r'(?:[0-9]{1,8}|[一二三四五六七八九十百千万零两]{1,8})(?:次|点|层|秒|个|%)时触发。)', chunk.text.strip())
    if not statement:
        return
    quote = statement[1]
    if (_REGION.search(quote) or _BOTH.search(quote) or _UNRESOLVED.search(quote)
            or _VOID_HEADING.search(quote) or _CORRECTION.search(quote) or _UNSAFE_EXCERPT.search(quote)
            or re.search(r'[不未非无否仅且另限服版]|禁止|取消|假设|例如|曾经|可能|传闻', quote)):
        return
    return quote


def unplanned_quantity_reply(task, leases, question, server, *, complete_lookup=False):
    """Use only current evidence, without creating a task for a direct lookup."""
    sources = _approved_sources(task, leases or ())
    answer = _quantity_from_sources(task, sources, question, server)
    if (complete_lookup and not answer[1]['reply_confirmed'] and not task.input_limited
            and not (task.goal or task.turn_evidence_rejected or task.turn_cancelled or task.turn_corrected)
            and (quote := _trigger_quote(sources, _transition_text(question), server))):
        return quote, dict(reply_confirmed=1, reply_source='local')
    return answer


def _quantity_from_sources(task, sources, question, server):
    if not task.input_limited and sources:
        query = _ASK_PREFIX.sub('', unicodedata.normalize('NFKC', _bonus_query(question)).strip())
        query = re.sub(r'^(?:那(?:么)?|再)?(?:换成|改成|切到)?(?=日服|国际服)', '', query)
        query = _document_field(query)
        if area := _REGION.match(query):
            query = query[area.end():].strip().removeprefix('的').lstrip(':： ')
            if _DIRECT_ASK.sub('', query).strip() in _DEADLINE_LABELS:
                return '没查到能确认的资料。', dict(reply_confirmed=0, reply_source='unverified')
        query = re.sub(r'^[\u3400-\u9fff]色资料[里中]', '', query).strip()
        # Keep a shared selector until the list parser has used it.
        if '效果' not in query or not re.match(r'只(?:说|要|问|查|看)' + _EFFECT_FIELD + r'\s*[,，]', query):
            query = re.sub(r'^(?:我)?(?:只说|只要|只看|只问)', '', query).strip()
        query = _measure_question(duration_question(query))
        # The server can sit between the subject and its duration. Resolve
        # scope from the original question; keep the complete skill name.
        if not _BOTH.search(question) and len(_REGION.findall(question)) == 1:
            query = re.sub(r'在?(?:日服|国际服)的?[:：\s]*(?=持续时间)', '', query, count=1)
        query = re.sub(r'(?:是否有|有没有|有(?=领取上限吗))领取上限吗?[?。!]*$', '领取上限', query)
        label = _direct_measure_label(query)
        if (request := _requested_bonus(question)) and request.metrics:
            label = '、'.join(m + '加成' for m in request.names)
        if label and _QUESTION_LIST.search(label) and not task.turn_evidence_rejected:
            if requests := _effect_requests(area[0] + label if area else label):
                result = _effect_reply(sources, question, server, requests)
                if result:
                    return result
                return '没查到能确认的资料。', dict(reply_confirmed=0, reply_source='unverified')
            items = _direct_fields(label)
            if items:
                result = _direct_list_reply(sources, question, server, items)
                if result:
                    return result
        if label and not _QUESTION_LIST.search(label):
            hit = _resolve_claim(sources, label, None, question, None, server=server)
            if hit and (not task.turn_evidence_rejected or _normalize_label(label) in _normalize_label(hit[0])
                        and len(_focus_parts(label)[0]) >= 2):
                return hit[0].rstrip('。') + '。', dict(reply_confirmed=1, reply_source='local')
    return '没查到能确认的资料。', dict(reply_confirmed=0, reply_source='unverified')


def _unlinked_category(task, sources, question, server):
    """Find one unanswered category in a closed, single-document list."""
    names = task.scope_names
    if (len(names) < 2 or task.priority_only or task.scope_detail or task.turn_corrected
            or task.turn_quote_only_label or task.delivered or names != _listed_requirements(question)
            or server not in ('jp', 'intl') or server != task.plan_server
            or len(task.requirements) != len(names)
            or {_slot_name(row['label']) for row in task.requirements} != set(names)
            or any(not row['knowledge'] or row['entity_refs'] or row['fields']
                   for row in task.requirements)):
        return None
    if not sources:
        return None
    scope, first = sources[0]
    if (scope.server != server or not getattr(first, 'key', None)
            or any(other != scope or getattr(chunk, 'key', None) != first.key for other, chunk in sources)):
        return None
    visible = {chunk.chunk_id for _, chunk in sources}
    linked = {i for i, ref, cid in task.verified_knowledge if not ref and cid in visible}
    missing = set(range(len(names))) - linked
    if len(missing) == 1:
        index = missing.pop()
        row = task.requirements[index]
        if not row.get('evidence') and _slot_name(row['label']) != row['label']:
            return index
    return None


def _whole_listed_value(label, excerpt, chunk):
    # Require the entire statement, including the terminal punctuation and
    # any restriction. A heading carrying another scope cannot be discarded.
    lines = chunk.text.strip().splitlines()
    for line in lines[:-1]:
        heading = line.lstrip('#').strip()
        ordinal = re.fullmatch(r'[A-Za-z甲乙丙丁戊己庚辛壬癸]|[0-9一二三四五六七八九十]{1,3}', heading)
        if not line.startswith('#') or not (ordinal or heading in (_slot_name(label), label)):
            return False
    if (not lines or lines[-1].strip() != excerpt + '。'
            or not re.fullmatch(r'[A-Za-z]+(?:\s+|的)[\u3400-\u9fff]{2,20}', label)):
        return False
    fact, *limits = re.split(r'[，,]\s*', excerpt)
    value = re.fullmatch(re.escape(label) + r'\s*[为是]\s*([+-]?\d+(?:\.\d+)?)\s*([%％倍点帧次]|毫?秒)', fact)
    if not value or any(not _POST_LIMIT.match(note) for note in limits):
        return False
    if label.endswith('时间'):
        return value[2] in ('毫秒', '秒', '帧') and Decimal(value[1]) >= 0
    return _compatible_measure(label, value[1], value[2].replace('％', '%'))


def grounded_knowledge_reply(task, leases, question, text, limit, *, server='', quote_candidates=None):
    """Keep research progress independent of what can be vouched for in the answer."""
    if task.turn_cancelled:
        return '已取消原任务。', {}
    task.quoted.clear()
    knowledge = [(i, row) for i, row in enumerate(task.requirements) if row['knowledge']]
    if not task.goal or not knowledge:
        # A rejected set has no verified slots. Do not publish its draft or
        # create a task just to represent the failure.
        if task.turn_knowledge_requested and task.turn_evidence_rejected:
            return '没查到能确认的资料。', dict(reply_confirmed=0, reply_source='unverified')
        # Never display the protocol suffix when no knowledge fields remain.
        if 'taki_evidence' in text.casefold():
            text = re.split(r'(?i)\[?taki_evidence', text, maxsplit=1)[0].strip() or '没查到能确认的资料。'
        return text, {}
    if task.turn_first:
        knowledge.sort(key=lambda pair: pair[1]['label'] not in task.turn_first)
    # A delivered answer can close an old gap, never contribute a quote or a receipt token.
    total = sum((i, ref) not in task.delivered for i, row in knowledge for ref in row['entity_refs'] or [''])
    if not total:
        return '这些项目之前都答过了，这轮没有重新核对原文。', {}
    confirmed = 0
    fragments = []
    tokens = set()
    missing = []
    sources = _approved_sources(task, leases)
    can_infer = (task.turn_planned and not task.turn_cancelled and not task.turn_evidence_rejected
                 and not task.input_limited)
    category = _unlinked_category(task, sources, question, server) if can_infer else None
    if (not task.turn_evidence_rejected or task.input_limited or task.turn_corrected or task.priority_only
            or question != task.plan_question or task.delivered or task.targets
            or {scope.server for scope, _ in sources} != {server}):
        quote_candidates = None
    claim = (task.turn_claim_label if not task.turn_planned and not task.turn_evidence_rejected
             and not task.turn_knowledge_requested and not task.input_limited and not task.turn_corrected
             and server in ('jp', 'intl') and server == task.plan_server else None)
    inferred = False
    # Match each field to this question once, including gaps. This map
    # never contains source material and lasts only for this reply.
    requests = {}

    def asked(item):
        key = id(item)
        if key not in requests:
            requests[key] = _asked_for_fact(item, task.slot_question(item, question), task.requirements, server=server)
        return requests[key]

    for i, row in knowledge:
        found = {}
        remaining = [ref for ref in row['entity_refs'] or [''] if (i, ref) not in task.delivered]
        for ref in remaining:
            ids = {binding['chunk_id'] for binding in row.get('evidence', ())
                   if binding['entity_ref'] == ref
                   and (i, ref, binding['chunk_id']) in task.verified_knowledge}
            listed = i == category and asked(row) is None
            candidate = None
            if not ids:
                if row.get('evidence') or row['entity_refs']:
                    continue
                if quote_candidates and asked(row) is not False:
                    candidate = quote_candidates.get((server, i, task.signature(i)))
                if not candidate and not listed and not (claim and claim == row['label']) and not (can_infer and asked(row)):
                    continue
                if task.turn_quote_only_label and (row['label'] != task.turn_quote_only_label or len(sources) != 1
                                                or sources[0][0].server != server or server != task.plan_server):
                    continue
            hit = task._bound_claim(row, ref, sources, question, {candidate} if candidate else ids or None, server)
            if hit and listed and not _whole_listed_value(row['label'], *hit):
                continue
            if hit and task.turn_quote_only_label:
                # Do not detach a statement from a qualification or correction.
                excerpt, chunk = hit
                owner, name = _focus_parts(row['label'])
                if (chunk.text.strip().rstrip('。') != excerpt.strip().rstrip('。')
                        or not _normalize_label(excerpt).startswith((owner + '的' + name, owner + name))):
                    continue
            if hit:
                excerpt, chunk = hit
                found[ref] = excerpt, chunk.chunk_sha256[-12:], bool(ids or listed)
                inferred = inferred or not ids
        # A comparison can have one supported object and another still open.
        for ref in remaining:
            if ref not in found:
                missing.append(row)
                continue
            excerpt, key, recordable = found[ref]
            quotes = _append_excerpt(fragments, excerpt)
            if len('；'.join(quotes)) + 18 > limit:
                missing.append(row)
                continue
            fragments = quotes
            confirmed += 1
            tokens.add(key)
            # This is a pending quote, not a new model binding. Only publish()
            # can mark it answered after a matching delivery receipt.
            if recordable:
                task.quoted[i, ref] = task.fingerprint(_claim_key(excerpt))

    def outcome(answer, confirmed, source):
        return answer, dict(reply_total=total, reply_confirmed=confirmed, reply_source=source)

    if task.scope_names and missing:
        # Missing requested properties are distinct from already answered values.
        detail = task.scope_detail
        primary = {_slot_name(item['label']) for item in missing
                   if not detail or not item['label'].endswith('的'+detail)}
        gaps = [name for name in task.scope_names if name in primary]
        more = [name for name in task.scope_names if detail and
                any(item['label']==name+'的'+detail for item in missing)]
        notes = []
        if gaps:
            notes.append('、'.join(gaps)+('的数值' if more else ''))
        if more:
            notes.append(('三类' if len(more)==3 else '、'.join(more))+'的'+detail)
        if notes:
            prefix = ('；'.join(fragments)+'。') if fragments else ''
            phrase = '，还有'.join(notes)+'没查到。'
            if len(prefix)+len(phrase)<=limit:
                return outcome(prefix+phrase,confirmed,'local' if confirmed else 'unverified')
    if not fragments:
        return outcome('没查到能确认的资料。', 0, 'unverified')
    quoted = '；'.join(fragments)
    marker = _RECEIPT.search(text)
    if not inferred and not missing and marker and set(marker[1].split(',')) == tokens:
        draft = text[:marker.start()].strip()
        # An echo alone cannot justify changed numbers, omitted conditions,
        # a different subject, or text from a different server.
        if (draft and len(draft) <= limit and not _UNSAFE_EXCERPT.search(draft)
                and _reply_clauses(draft) == _reply_clauses(quoted)):
            return outcome(draft, total, 'model')
    if missing:
        names = _unanswered_names(question, task.requirements, missing, asked)
        if not names and task.priority_only and all(
                len(item['entity_refs']) == 1 and asked(item) is True
                and (title := task.entities.get(item['entity_refs'][0], {}).get('name'))
                and item['label'].startswith(title) for item in missing):
            names = _missing_names(missing, question)
        # A condition can mention the same object as a different missing
        # fact. Do not claim the quoted object itself was absent.
        if names and any(name in quoted for name in names.split('、')):
            names = ''
        tail = '。' + (names + '没查到。' if names else '其余缺资料，暂时没查到。')
        if len(quoted) + len(tail) > limit:
            tail = '。其余项目没查到。'
    else:
        tail = '。'
    return outcome(quoted + tail, confirmed, 'local')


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


def _listed_requirements(question):
    """Parse only unambiguous, closed lists. The names carry no factual evidence."""
    question = unicodedata.normalize('NFKC', question.strip()).rstrip('。?!')
    kinds = tuple(_MISSION_NAMES.values())
    if (re.fullmatch(r'(?:请|帮我|能不能)?(?:讲讲|讲一下|介绍一下|解释一下|说说|对比|比较)?'
                     r'(?:几类|各类|所有|三类|不同)?激奏(?:的)?(?:类型|种类|类别)'
                     r'(?:分别|各自)?(?:的)?(?:具体|底层|详细|数值|机制|规则|和|与|及|、|有什么区别|是什么)+', question)
            and not any(k in question.upper() for k in kinds)):
        return kinds
    only = _only_names(question)
    if only:
        return only
    compare = re.fullmatch(r'(?:请)?(?:对比|比较)([A-Za-z,、和与及 ]{3,50})的'
                           r'(?:具体|底层|详细|数值|机制|规则|和|与|及|、)+', question)
    if compare:
        names = re.split(r'\s*[,、和与及]\s*',compare[1].strip().upper())
        if 2 <= len(names) == len(set(names)) and set(names) <= set(kinds):
            return tuple(names)
    # A list of explicitly named properties may elide a repeated owner.
    parts = re.split(r'\s*(?:[?,。]?另外[ ,]?|[、和与])\s*',question)
    if not 2 <= len(parts) <= 6:
        return ()
    names = []
    owner = ''
    for part in parts:
        term = re.sub(r'(?:分别|各自)?(?:是什么|在哪(?:里)?|是多少|有多少)$','',part)
        who, sep, field = term.rpartition('的')
        if sep:
            if not re.fullmatch(r'[\u3400-\u9fff]{2,10}',who) or _ANAPHORA.match(who):
                return ()
            owner = who
        if not owner or not _PROPERTY.fullmatch(field) or len(field) < 4:
            return ()
        names.append(owner+'的'+field)
    return tuple(dict.fromkeys(names)) if len(set(names))==len(names) else ()


def _only_names(question):
    match = re.fullmatch(r'(?:改成)?只(?:说|讲|查|看)\s*([A-Za-z,、和与及 ]+)',question)
    if not match:
        return ()
    names = re.split(r'\s*[,、和与及]\s*',match[1].strip().upper())
    return tuple(names) if len(names)==len(set(names)) and set(names)<=set(_MISSION_NAMES.values()) else ()


def _slot_name(label):
    """Use a category only as a grouping key, never to prove its property."""
    name = re.match(r'(?:激奏\s*)?([a-zA-Z]+)(?=$|\s|[\u3400-\u9fff])',
                    unicodedata.normalize('NFKC', label).strip())
    return name[1].upper() if name and name[1].upper() in _MISSION_NAMES.values() else label


def _category_value(label):
    return (label.endswith('数值') and _slot_name(label) in _MISSION_NAMES.values()
            and re.fullmatch(r'(?:激奏\s*)?[a-zA-Z]+\s*的?\s*数值', label))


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
    document_colors: dict = field(default_factory=dict)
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
    turn_quote_only_label: str = ''
    turn_claim_label: str = ''
    turn_site_topic: str = ''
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
    # In-memory only, at most one receipt per requirement/object. Never a passage or a lease.
    delivered: dict = field(default_factory=dict)
    delivered_revision: str = ''
    quoted: dict = field(default_factory=dict)
    reply_digest: bytes = b''

    def signature(self, index):
        row = {k:v for k,v in self.requirements[index].items() if k != 'evidence'}
        objects = [self.entities.get(ref) for ref in self.targets + row['entity_refs']]
        return self.fingerprint(json.dumps([self.goal, self.targets, row, objects, self.catalog_version],
                                           sort_keys=True, ensure_ascii=False))

    @staticmethod
    def fingerprint(text):
        return hashlib.sha256(text.encode()).digest()

    def publish(self, request, message_id, text, scope, projection, proofs):
        # A new approval may amend a still-valid document. History can
        # remain valid even when derived task progress must be reconsidered.
        versions = {proof.approved_set_revision for proof in proofs}
        revision = versions.pop() if len(versions) == 1 else ''
        if revision != self.delivered_revision:
            self.delivered.clear()
        if revision and self.reply_digest == self.fingerprint(text) and scope and not self.input_limited:
            self.delivered_revision = revision
            for (i, ref), value in self.quoted.items():
                self.delivered[i, ref] = (message_id, request.message_id, projection, scope, value, self.signature(i))
        self.quoted.clear()
        self.reply_digest = b''

    @staticmethod
    def referenced_item(question):
        """A bare ordinal points to a previous answer. It is not a fresh subject."""
        text = re.sub(r'[\s，,]', '', unicodedata.normalize('NFKC', question)).rstrip('。?!')
        match = re.fullmatch(r'(?:那(?:么)?)?请?(?:继续|接着)?(?:查|说|核对)?第([一二三四五六1-6])'
                             r'(?:个|项|条|种)(?:问题)?(?:呢|怎么样)?', text)
        if match:
            return int(match[1].translate(str.maketrans('一二三四五六', '123456'))) - 1
        return None

    @staticmethod
    def has_list_item(index, *texts):
        """Only a visible list can anchor an ordinal outside a retained task."""
        token = f"[{index + 1}{'一二三四五六'[index]}]"
        for raw in texts:
            text = unicodedata.normalize('NFKC', raw).replace('**', '')
            # A repeated question alone is not an enumeration.
            if ResearchTask.referenced_item(text) is not None:
                continue
            if (re.search(rf'(?:^|[\s:;,。；，])(?:\(?{token}[.)、:]|第{token}(?:[项条个种])?[是为:、])\s*\S', text)
                    or re.search(rf'第{token}[项个条种](?:是|为|选|用|[:、])\s*\S', text)):
                return True
            if len(re.findall(r'(?m)^\s*[-*•]\s+\S', text)) > index:
                return True
            if index == 1 and re.search(r'一个是.{1,60}(?:另一个|一个)是|(?:二选一|两个选项|两种选择).{0,45}[、或]', text):
                return True
        return False

    def check_receipts(self, rows, speaker, question, valid_projection):
        # The caller already ran recovery (receipt, authority and lease checks).
        # Require exact projected messages, owner and plan identity as well.
        messages = {row['message_id']: row for row in rows}
        for key, (mid, source, projection, scope, _, signature) in list(self.delivered.items()):
            answer = messages.get(mid, {})
            prompt = messages.get(source, {})
            if not (answer.get('role') == 'assistant' and answer['speaker_id'] == 'Taki'
                    and answer['reply_to'] == source and valid_projection(projection, mid)
                    and prompt.get('role') == 'user' and prompt['speaker_id'] == speaker
                    and prompt['timestamp_ms'] == self.source_messages.get(source)
                    and signature == self.signature(key[0])):
                del self.delivered[key]
        # A direct request to revisit a slot requires fresh evidence for it.
        text = ''.join(question.split()).rstrip('。?？')
        pos = self.referenced_item(text)
        if pos is not None:
            self.delivered = {k:v for k,v in self.delivered.items() if k[0] != pos and pos < len(self.requirements)}
        elif not re.fullmatch(r'(?:请|那)?(?:接着|继续)(?:查|查下去|说|核对|补查)?吧?', text):
            self.delivered.clear()

    scope_names: tuple = ()
    scope_detail: str = ''

    def keep_requested_scope(self, question):
        if self.turn_cancelled or self.input_limited or self.analysis or self.targets:
            return
        actual = self.turn_question if self.priority_only else question
        names = self.scope_names if self.priority_only else _listed_requirements(actual)
        if not names or len(names)>6 or any(not r['knowledge'] or r['entity_refs'] or r['fields']
                                          for r in self.requirements):
            return
        groups = set(names) <= set(_MISSION_NAMES.values())
        if not self.requirements and (not groups or len(names)==1):
            return
        # A model may append an unrelated item from the same paragraph. Keep the
        # current indices of valid receipts when that item is in the middle.
        order = [i for i,r in enumerate(self.requirements) if _slot_name(r['label']) in names]
        if len(order) != len(self.requirements):
            if not groups and not order:
                return
            remap = {old:new for new,old in enumerate(order)}
            self.requirements = [self.requirements[i] for i in order]
            self.verified_knowledge = {(remap[i],ref,cid) for i,ref,cid in self.verified_knowledge if i in remap}
            self.delivered = {(remap[i],ref):v for (i,ref),v in self.delivered.items() if i in remap}
            self.quoted.clear()
        seen = {_slot_name(r['label']) for r in self.requirements}
        if len(self.requirements) + len(set(names)-seen)>6:
            self.input_limited = True
            return
        self.scope_names = names
        if not self.goal:
            self.goal = self.plan_question = actual
        for label in names:
            if label not in seen:
                self.requirements.append(dict(label=label,knowledge=True,entity_refs=[],fields=[],difficulty=''))

    def slot_question(self, item, question):
        # A requested condition supplements rather than replaces the original value.
        if (self.scope_detail and item['label'].endswith('的'+self.scope_detail)
                and _slot_name(item['label']) in self.scope_names):
            return item['label']
        return question

    def explicit_subset(self, question):
        if self.targets or self.entities or not self.scope_names:
            return False
        slots = set(self.scope_names)
        if slots!={_slot_name(row['label']) for row in self.requirements} or not slots<=set(_MISSION_NAMES.values()):
            return False
        text = unicodedata.normalize('NFKC',question).strip().rstrip('。?!')
        only = _only_names(text)
        exclude = re.fullmatch(r'不(?:讲|说|查|看)\s*([A-Za-z]+)\s*,\s*保留\s*([A-Za-z,、和与及 ]+)',text)
        keep = re.fullmatch(r'(?:那就?)?(?:(?:再)?(?:简述|概括|总结|补充)(?:一下)?'
                            r'(?P<field>触发条件|生效条件|使用限制)?,\s*)?(两|二|三)类都(?:要|保留)'
                            r'(?:,\s*先说\s*([A-Za-z]+),\s*再说\s*([A-Za-z,、和与及 ]+))?',text)
        if only:
            wanted = only
        elif exclude:
            wanted = re.split(r'\s*[,、和与及]\s*',exclude[2].strip().upper())
            if exclude[1].upper() not in slots or set(wanted) != slots-{exclude[1].upper()}:
                return False
        elif keep and '一二三'.index(keep[2].replace('两','二'))+1==len(slots):
            if keep[3]:
                order = [keep[3].upper(), *re.split(r'\s*[,、和与及]\s*',keep[4].strip().upper())]
                if len(order)!=len(slots) or set(order)!=slots:
                    return False
            if keep['field']:
                # A different requested detail replaces the supplementary
                # column, never the original per-category measurements.
                prior = ({s+'的'+self.scope_detail for s in slots}
                         if self.scope_detail and self.scope_detail != keep['field'] else set())
                rows = [row for row in self.requirements if row['label'] not in prior]
                labels = {row['label'] for row in rows}
                new = [s+'的'+keep['field'] for s in self.scope_names if s+'的'+keep['field'] not in labels]
                if len(new)+len(rows)>6:
                    self.input_limited = True
                    return False
                self.scope_detail = keep['field']
                self.requirements = rows
                self.requirements.extend(dict(label=label,knowledge=True,entity_refs=[],fields=[],difficulty='')
                                         for label in new)
            if keep[3]:
                self.scope_names = tuple(order)
                self.requirements.sort(key=lambda r:order.index(_slot_name(r['label'])))
                self.turn_first = tuple(r['label'] for r in self.requirements if _slot_name(r['label'])==order[0])
            return True
        else:
            return False
        if not set(wanted)<=slots or len(set(wanted))!=len(wanted):
            return False
        self.scope_names=tuple(wanted)
        self.requirements=[row for name in wanted for row in self.requirements if _slot_name(row['label'])==name]
        return True

    def has_findings(self) -> bool:
        return bool(self.discovered_entities or self.read_items or self.open_gaps)

    def record_entity(self, kind: str, ident, title: str, *, server: str = 'jp') -> str:
        ref = entity_ref(kind, ident)
        clean_title = _compact_text(title, _MAX_LABEL_CHARS)
        clean_server = _compact_text(server, 16)
        previous = self.entities.get(ref, {})
        if previous and (previous.get('server') != clean_server or previous.get('name') != title):
            self.delivered = {k:v for k,v in self.delivered.items()
                              if ref not in self.targets and ref not in self.requirements[k[0]]['entity_refs']}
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

    def recovered_knowledge_read(self, question):
        """A successful lookup is not proof that every part of a question was found."""
        if not any(row['knowledge'] for row in self.requirements):
            single = _transition_text(question).rstrip('？?。！!')
            if (self.last_question != question or not single or _QUESTION_LIST.search(single)
                    or re.search(r'[。？?！!\n]|各[类种项]|[几多][类种项]|分别', single)
                    or _listed_requirements(single)):
                return
        self.open_gaps[:] = [gap for gap in self.open_gaps
                             if gap not in ('knowledge_read:missing', 'knowledge_search:no_results',
                                            'knowledge_search:missing', 'knowledge_read:no_results')]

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

    def _claim_followup(self, question):
        # Keep only a single previously verified subject, never its passage.
        if not re.fullmatch(r'(?:那么?)?[这那](?:个|张)(?:牌|卡|券)?(?:怎么|怎样|如何)领取?[？?。！!]*', question.strip()):
            return ''
        if self.targets or self.input_limited or self.turn_evidence_rejected:
            return ''
        # Require either an explicit priority or exactly one requested field.
        prior = _ASK_PREFIX.sub('', self.plan_question.rstrip('。？！?!'))
        for i, row in enumerate(self.requirements):
            label = row['label']
            owner, field = _focus_parts(label)
            if (not owner or field != '领取条件' or _QUESTION_LIST.search(owner)
                    or row['entity_refs'] or row['fields'] or not row['knowledge']):
                continue
            if not (self.turn_first == (label,) or len(self.requirements) == 1
                    and _focus_parts(prior) == (owner, field)):
                continue
            if any(index == i for index, _, _ in self.verified_knowledge):
                return label
        return ''

    def focus_question(self, question):
        """Apply explicit scope changes to this turn's private copy of the plan."""
        if not self.plan_question or not all(row['knowledge'] for row in self.requirements):
            return '', False
        if self.explicit_subset(question):
            return self.plan_question, True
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
        # Separate a request or server prefix only before an exact first
        # owner. Keep the server in this turn's view and the saved plan intact.
        join = _NAMED_LIST.search(query)
        if join and len(set(_REGION.findall(query))) <= 1:
            head = query[:join.start()]
            known = {n for names in subjects.values() for n in names}
            known.update(self.entities.get(ref, {}).get('name') for row in self.requirements
                         for ref in row['entity_refs'])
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
            query = re.sub(r'(^|[,，;；、])(' + group + ')的?' + prop + r'(?=$|[,，;；、。？！?!]|' + _JOIN + ')',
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
                if (len(refs) > 1 or name not in self.plan_question) and not self._asked_binding(
                        query, label, ref, entity):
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

    def _restated_field(self, row, sources, server):
        # A partial first plan after a server correction may repeat one exact
        # owner and property. It cannot replace the plan or bind any evidence.
        if (not self.priority_only or self.turn_planned or self.turn_evidence_rejected or self.input_limited
                or self.turn_cancelled or len(self.requirements) < 2 or self.targets or self.entities
                or not self.turn_question or self.turn_question != self.plan_question
                or len(sources) != 1 or sources[0][0].server != server):
            return ''
        owner, name = _focus_parts(row['label'])
        if (not owner or not _PROPERTY.fullmatch(name)
                or not any(owner + sep + name in _normalize_label(self.plan_question) for sep in ('的', ''))):
            return ''
        matches = [r for r in self.requirements if _focus_parts(r['label']) == (owner, name)]
        if (len(matches) != 1 or row != matches[0]
                or any(not r['knowledge'] or r['entity_refs'] or r['fields'] or r.get('evidence')
                       or r.get('difficulty') for r in self.requirements)
                or self.turn_first and self.turn_first != (row['label'],)):
            return ''
        return row['label']

    def visible_siblings(self, args, server):
        """After an invalid batch, suggest quotes only for identical, already planned slots.

        Nothing is registered. The final answer must still validate the exact
        passage against the last visible sources and all conflicting claims.
        """
        if (not self.turn_planned or self.turn_evidence_rejected or self.turn_cancelled or self.turn_corrected
                or self.priority_only or self.input_limited or self.delivered or self.targets or self.verified_knowledge
                or server not in ('jp', 'intl') or self.plan_server not in ('', server)
                or args['goal'] != self.goal or args['entity_refs'] or args['action'] != 'set'):
            return {}
        rows = args['requirements']
        labels = {_normalize_label(item['label']) for item in rows}
        if (len(rows) < 2 or len(labels) != len(rows) or '' in labels
                or any(item.get('evidence') for item in self.requirements)
                or [dict(item, evidence=[]) for item in rows] != [dict(item, evidence=[]) for item in self.requirements]):
            return {}
        candidates = {}
        for i, item in enumerate(rows):
            links = item.get('evidence', ())
            if (not item['knowledge'] or item['entity_refs'] or item['fields'] or item['difficulty']
                    or any(link['entity_ref'] for link in links)):
                return {}
            if len(links) == 1 and links[0]['chunk_id'] in self.knowledge_chunks:
                candidates[server, i, self.signature(i)] = links[0]['chunk_id']
        return candidates

    def set_requirements(self, goal, targets, proposed, proofs, *, question='', server=''):
        # Only one explicit user request can identify a missing task name.
        # Existing plans and entity-bound fields keep their original slots.
        if (len(proposed) == 1 and not targets and not self.turn_planned and not self.priority_only
                and not proposed[0]['label'].strip() and proposed[0]['knowledge']
                and not proposed[0]['entity_refs'] and not proposed[0]['fields']
                and (request := _requested_bonus(question)) and len(request.metrics) == 1):
            proposed = [dict(proposed[0], label=request.names[0] + '加成')]
        narrowed = False
        if self.turn_quote_only_label:
            self.turn_evidence_rejected = True
        if self.turn_corrected and server and self.plan_server == server and len(proposed) == 1 and not targets:
            self.turn_quote_only_label = self._restated_field(proposed[0], _approved_sources(self, proofs), server)
        else:
            self.turn_quote_only_label = ''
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
            if (narrowed and not self.turn_quote_only_label) or links(self.requirements) - links(proposed):
                self.turn_evidence_rejected = True
        if self.delivered and not self.turn_planned and self.goal == goal and self.targets == targets:
            # Accept a subset only when its slots have unique, identical definitions.
            old = self.requirements
            slots = [dict(row, evidence=[]) for row in old]
            keys = [dict(row, evidence=[]) for row in proposed]
            if all(slots.count(row) == keys.count(row) == 1 for row in keys):
                updates, proposed = proposed, list(old)
                for row, key in zip(updates, keys):
                    proposed[slots.index(key)] = row
        if not narrowed:
            self.goal, self.targets = goal, targets
        self.turn_planned = True
        self.requirements = proposed
        for key, receipt in list(self.delivered.items()):
            i, ref = key
            if (i >= len(proposed) or self.signature(i) != receipt[-1]
                    or any(b['entity_ref'] == ref for b in proposed[i].get('evidence', ()))):
                del self.delivered[key]
        self.verified_knowledge = set(self._verified_links(proofs, question, server))
        return narrowed

    def refresh_knowledge(self, proofs, question, *, server='', approved=None):
        """Lost visibility or later contradictions may retire, never create a binding."""
        self.document_colors.clear()
        if approved and '色资料' in question:
            for key, title in approved(proofs).items():
                if re.fullmatch(r'[\u3400-\u9fff]色资料', title):
                    self.document_colors[key] = title[:2]
        self.knowledge_chunks = {chunk.chunk_id for proof in proofs for chunk in proof.chunks}
        # A different visible passage can amend a delivered fact even when the
        # original document is still approved. Reopen only, never infer a new link.
        for (i, ref), receipt in list(self.delivered.items()):
            label = self.requirements[i]['label']
            entity = self.entities.get(ref)
            withdrawn = set()
            changed = any(self.fingerprint(_claim_key(excerpt)) != receipt[4]
                          for scope, chunk in _approved_sources(self, proofs)
                          if _server_matches(scope.server, label, entity)
                          for excerpt, _, _ in _reply_excerpts(chunk.text, label, entity, server or scope.server,
                                                               withdrawn=withdrawn, question=question))
            if changed or any(not other and _withdraws(item, label, '', question) for item, other, _ in withdrawn):
                del self.delivered[i, ref]
        if self.verified_knowledge:
            kept = self._verified_links(proofs, question, server, existing=self.verified_knowledge)
            self.verified_knowledge.intersection_update(kept)

    def _asked_binding(self, question, label, ref, entity):
        """Collect adjacent names up to their property, including A and B's shared field."""
        query = re.sub(r'(?:分别|各自|各)?[是为]?(?:什么|多少)[？?。\s]*$', '', question.strip())
        regions = set(_REGION.findall(query))
        if len(regions) == 1 and not _server_matches('jp' if '日服' in regions else 'intl', '', entity):
            return False
        owners = set()
        for raw in _asked_items(query.rstrip('。？！?!')):
            part = _normalize_label(re.sub(r'^(?:我)?(?:只)?(?:想)?(?:问|查)(?:一下)?', '', raw))
            field = part.endswith(label)
            name = part.removesuffix(label).removesuffix('的') if field else part
            region = _REGION.match(name)
            if region:
                name = name[region.end():].strip()
            if field and owners and name.endswith(('各自', '分别')) and not any(
                    _normalize_label(obj.get('name') or '') == name for obj in self.entities.values()):
                name = name[:-2].removesuffix('的')
            if name:
                found = {key for key, obj in self.entities.items()
                         if _normalize_label(obj.get('name') or '') == name
                         or _typed_identifier(obj).fullmatch(name)}
                if len(found) == 1:
                    owners.update(found)
                elif not _typed_identifier(entity, any_id=True).fullmatch(name):
                    owners.clear()
                if (region and ref in found
                        and not _server_matches('jp' if region[0] == '日服' else 'intl', '', entity)):
                    return False
            if field:
                if ref in owners:
                    return True
                owners.clear()
        return False

    def _bound_claim(self, item, ref, sources, question, ids, server):
        """Check the same individual binding for task progress and the final quote."""
        question = self.slot_question(item, question)
        label = item['label']
        entity = self.entities.get(ref) if ref else None
        if ref and not entity:
            return None
        bound = False
        if entity:
            # Shared labels are normal. Counting the same object twice is not.
            matching = [r for row in self.requirements if row['knowledge']
                        and row['label'] == label and row.get('difficulty') == item.get('difficulty')
                        for r in row['entity_refs']]
            if matching.count(ref) != 1:
                return None
            name = _normalize_label(entity.get('name') or '')
            if not name or sum(_normalize_label(e.get('name') or '') == name for e in self.entities.values()) != 1:
                # A non-unique title cannot identify an object in the passage.
                # Keep the typed ID match, without changing the catalogue entry.
                entity = dict(entity, name='')
            if len(matching) > 1 and question and not self.turn_question and _PROPERTY.fullmatch(label):
                if not self._asked_binding(question, label, ref, entity):
                    return None
                bound = True
            if self.priority_only and entity.get('name') and label not in question:
                # Recheck a shared property against the bound owner, without
                # asking the source to repeat both names from the question.
                owner, field = _focus_parts(label)
                if (owner == name and _PROPERTY.fullmatch(field)
                        and self._asked_binding(question, field, ref, entity)):
                    label, bound = field, True
        if (request := _requested_bonus(question)) and request.metrics and not entity:
            metric = request.field(label)
            if metric:
                if metric not in request.metrics:
                    return None
                label = ''.join(_REGION.findall(label)) + metric + ' 加成'
        if not entity and label.endswith('效果') and (
                slot := _EFFECT_LABEL.fullmatch(_scoped_effect_label(label, question, server))):
            query = _ASK_PREFIX.sub('', unicodedata.normalize('NFKC', question).strip())
            if effects := _effect_requests(query):
                # A generic plan cannot override the user's selected field.
                fields = {field for owner, field in effects if owner == slot[1]}
                if len(fields) != 1 or (server and not _server_matches(server, question, None)):
                    return None
                for prop in _effect_fields(sources, slot[1], fields.pop()):
                    hit = _resolve_claim(sources, slot[1] + prop, None, question, ids, server=server)
                    if hit:
                        return hit
                return None
        return _resolve_claim(sources, label, entity, question, ids, server=server, bound=bound)
    def _verified_links(self, proofs, question, server, *, existing=None):
        if not any(item.get('evidence') for item in self.requirements):
            return

        # Read only previously issued, still visible passages from the validated
        # leases. Neither the passage nor the answer belongs in a saved plan.
        sources = _approved_sources(self, proofs)
        for index, item in enumerate(self.requirements):
            bindings = item.get('evidence', ())
            if existing is not None:
                # Refresh can only remove links. Recheck every surviving
                # link against *all* visible sources, including amendments.
                bindings = [b for b in bindings if b['chunk_id'] in self.knowledge_chunks
                            and (index, b['entity_ref'], b['chunk_id']) in existing]
            if not bindings:
                continue
            if (not item['entity_refs'] and _asked_for_fact(
                    item, self.slot_question(item, question), self.requirements, self.last_question, server=server) is False):
                continue
            for binding in bindings:
                cid = binding['chunk_id']
                ref = binding['entity_ref']
                if self._bound_claim(item, ref, sources, question, {cid}, server):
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
                    if ref not in supported and (index, ref) not in self.delivered:
                        missing.append(f'{ref}/knowledge' if ref else 'knowledge')
            rows.append(dict(label=item['label'], complete=not missing, missing=missing))
            prior = [ref for i,ref in self.delivered if i == index]
            if prior:
                rows[-1]['answered_before'] = prior
        status = ('completed' if self.analysis or rows and all(row['complete'] for row in rows) else
                  'partial' if self.readings or self.knowledge_chunks or self.delivered else 'waiting')
        if self.input_limited and status == 'completed':
            status = 'partial'
        return dict(status=status, items=rows)

    def context(self):
        return dict(goal=self.goal, requirements=self.requirements, entities=list(self.entities.values()),
                    targets=[self.entities[ref] for ref in self.targets],
                    coverage=self.coverage(), note='上轮任务记录；对象身份可续用，字段事实本轮重新读取，当前用户修改优先。' +
                    ('answered_before 仅表示上轮已答并送达，只补缺项。旧答不能作本轮原文或确认依据，重新引用须重新读取并绑定。'
                     if self.delivered else ''))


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

    def begin(self, request, valid_source, *, inherit=True, transition='', catalog_version='', question='', check_progress=False):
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
        task.turn_claim_label = previous._claim_followup(question) if previous and not transition else ''
        task.turn_first = ()
        if previous and transition == 'resume':
            question = _RESUME_PREFIX.sub('', _transition_text(question))
        task.turn_question, task.priority_only = (task.focus_question(question)
                                                  if previous and question else ('', False))
        if not task.priority_only:
            task.scope_names = ()
            task.scope_detail = ''
        elif task.scope_names:
            # A user-requested reduction may have pruned the working copy.
            # Freeze that scope before accepting the next tool proposal.
            kept = {_slot_name(row['label']) for row in task.requirements}
            task.scope_names = tuple(name for name in task.scope_names if name in kept)
        task.selection = None
        task.revision = generation
        task.transition = transition
        task.readings = {}; task.knowledge_chunks.clear()
        task.document_colors.clear()
        task.verified_knowledge.clear()
        task.quoted.clear()
        task.reply_digest = b''
        if task.priority_only or not check_progress or not catalog_version or task.catalog_version != catalog_version:
            task.delivered.clear()
        task.turn_planned = task.turn_cancelled = task.turn_evidence_rejected = False
        task.turn_knowledge_requested = False
        task.turn_corrected = False
        task.turn_quote_only_label = ''
        task.turn_site_topic = ''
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
                incomplete.update(_SKILL_FIELDS)
    else:
        for name in dict.fromkeys('level' if f == 'play_level' else f for f in fields):
            if name in _SKILL_FIELDS or name == 'attributes': continue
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
