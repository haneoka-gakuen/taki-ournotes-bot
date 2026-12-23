# L3: Structured scope for band-wide music recommendations and short follow-ups.
# Effects: no I/O. Only user-supplied chart filters can become query arguments.
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace

from ..config import read_flag
from ..domain.regions import CURRENT_REGION, REGION_ALIASES, REGIONS
from .song_conditions import DIFFICULTY_NAMES, LEVEL_PHRASES


@dataclass(frozen=True)
class SongSelection:
    goal: str
    region: str
    difficulty: str = ''
    low: int = 1
    high: int = 40
    band_ids: tuple[int, ...] = ()
    limit: int = 0
    practice: str = ''
    fc_requested: bool = False
    issue: str = ''
    continued: bool = False

    @property
    def server(self):
        return REGIONS[self.region].catalog

    def clarification(self):
        if self.issue:
            return self.issue
        if self.goal == 'practice' and not self.difficulty:
            intro = ('短纵先慢练两下、三下，打完立即收手。长纵先按四下分组，组间不停顿，'
                     '速度稳了再加快。手腕紧就先停。' if '纵' in self.practice else '')
            return intro + '你主要打 HARD 还是 EXPERT？也可以一起告诉我想练的等级范围。'
        if self.goal in ('harder', 'easier', 'both', 'fc_high') and not self.difficulty:
            if not self.fc_requested:
                return '你主要打 HARD 还是 EXPERT？如果要比较实验全连负荷，可以回复“按 FC，EX 24～29”。'
            return '你主要打 HARD 还是 EXPERT？可以一起说等级范围。我能按实验 FC 估值找候选，不能据此认定玩家共识。'
        if self.goal in ('harder', 'easier', 'both') and not self.fc_requested:
            return '要按全连难度找吗？回复“按 FC”就可以用实验估值比较同级谱面。'
        if self.goal in ('list', 'latest') and not self.difficulty and (self.low, self.high) != (1, 40):
            return '这个等级范围要看 HARD 还是 EXPERT？'
        return ''


_REGION = re.compile(r'(?<![a-z])(?:intl|jp|tw|kr|en|hk)(?![a-z])|港澳[台臺]服|[国國]际服|國際服|[日台臺港韩韓英国]服')
_DIFF = re.compile(r'(?<![a-z])(?:expert|exp|ex|hard|hd|normal|nm|easy|ez)(?![a-z])|(?:专家|简单|困难|普通)难度')
_BANDS = (r'mygo!{0,5}|狗团|狗隊', r'ave\s*mujica|母鸡卡|鸡团',
          r'夢限大みゅーたいぷ|梦限大(?:mewtype)?|梦团', r'millsage|茉团', r'一家\s*dumb\s*rock!?|家团')
_ALL = re.compile(r'[五5](?:个)?(?:乐队|团)|各(?:个)?(?:乐队|团)|按(?:乐队|团)|分团|狗[、, ]*鸡[、, ]*梦[、, ]*茉[、, ]*家')
_RANGE = re.compile(r'(?<![\d./-])(?:lv\.?\s*)?(\d{1,2})\s*级?\s*(?:[~～〜\-–—]|到|至)\s*(\d{1,2})(?![\d./-])\s*级?')
_SINGLE = re.compile(r'(?<![\d.])(?:lv\.?\s*)?(\d{1,2})\s*(?:级|难度)')
_COUNT = re.compile(r'(?<!哪)(?:前|每团|各|推荐|找|给我|列出)?\s*(\d+|[一二两三四五六七八九十])\s*首')
_SHARE = re.compile(r'(?:沿用|按|照|接着|跟|用)(?:刚才|前面|之前|上面|刚刚|上次|上一条|同样|相同)(?:的)?(?:范围|条件|区间|要求|难度|标准|一样)')
_FC = re.compile(r'(?<![a-z])fc(?![a-z])|全[连連]|定数')
_AVOID = re.compile(r'(?:(?:不想|不要|别|不用|不需要|忽略|排除|不)(?:看|查|按|用|考虑|提|算|想|要)?(?:实验)?(?:fc|全连|定数|诈称|逆诈称|纵连)|'
                    r'不限制|除了|排除|以外|不包括|不要推荐|不用推荐|不需要推荐|不是要|并非|不求|不问)')
_OTHER = re.compile(r'《|》|「|」|https?://|gbp|pjsk|maimai|arcaea|osu!|世界计划|少女乐团派对|别的游戏|其他游戏|'
                    r'roselia|afterglow|poppin|morfonica|raise a suilen|crychic|其他乐队|其他团|别的团|'
                    r'不含|不看|忽略|未公开|未实装|未收录|还没实装|还没收录|尚未|下次更新|同名曲|这首歌|哪天|什么时候|'
                    r'活动排名|剧情|卡池|卡牌|留影卡|配队|分数|倍率|效率|激奏|预测|bpm|nps|每秒|时长|秒钟|'
                    r'\d[./:]\d|\d{3,}|(?:\d+\s*(?:月|日|号|秒|键|毫秒))|昨天|上星期|上个月|[红蓝绿紫黄]色|翻唱|原创')
_SONG = re.compile(r'谱面|练习曲|曲目|曲子|歌曲|新曲|新歌|收录|实装|哪[一几]?首|歌单|曲库|乐曲|歌|首')
_WANT = re.compile(r'哪些|哪[几一]?首|有啥|有什么|有没有|推荐|给我|帮我|找|筛|挑|列|整理|查询|查一|看看|盘点|排名|排行|清单|一览|合集|分别|说说')
_RECENT = re.compile(r'最新|新收录|新实装|最近(?:新|增加|新增|加入|收录|实装|更新|追加|上架)|最近的?(?:新?[歌曲]|乐曲)')
_SPECIAL = re.compile(r'短纵连?|长纵连?|纵连')
_HISTORY = re.compile(r'(?:目前|我)?(?:已经|已|刚)?(?:攻克|打过|打完|打通|通过|过了|能打|打得过|打得动|fc了|全连了)[^,。!?;]{0,42}(?:[,。;]|$)')


def _clean(question):
    text = unicodedata.normalize('NFKC', question).casefold().strip()
    return re.sub(r'^(?:<@!?\w+>|@?taki|@?立希)[\s,:]*', '', text).strip()


def shared_scope_requested(question):
    return bool(_SHARE.search(_clean(question)))


def _bounds(text, diff):
    """Consume only integers bound to levels, after removing player history and result counts."""
    lows, highs = [], []
    def span(m):
        lows.append(int(m[1]))
        highs.append(int(m[2]))
        return ' '
    rest = _RANGE.sub(span, text)
    for pattern, op in LEVEL_PHRASES:
        def bound(m):
            value = m['level']
            if '.' in value:
                raise ValueError
            (lows if op[0] == '>' else highs).append(int(value) + {'>': 1, '<': -1}.get(op, 0))
            return ' '
        rest = pattern.sub(bound, rest)
    def single(m):
        lows.append(int(m[1]))
        highs.append(int(m[1]))
        return ' '
    rest = _SINGLE.sub(single, rest)
    if diff:
        rest = re.sub(r'(?<![\d.])(\d{1,2})(?![\d.])', single, rest)
    if re.search(r'\d', rest) or len(lows) > 1 or len(highs) > 1:
        raise ValueError
    if not lows and not highs:
        return None
    low, high = (lows or [1])[0], (highs or [40])[0]
    if not 1 <= low <= high <= 40:
        raise ValueError
    return low, high


def _goal(text, bands):
    if re.search(r'什么(?:叫|是)|啥是|什么意思|怎么定义|指什么|解释一下|为什么叫|好听|喜欢|评价|翻译|歌手|作曲|歌词|谁唱|封面', text):
        return ''
    if _SPECIAL.search(text):
        if (_WANT.search(text) and _SONG.search(text) and '诈称' not in text
                and not (_RECENT.search(text) or _FC.search(text))):
            return 'practice'
        return ''
    if '诈称' in text or '詐稱' in text:
        if not (_WANT.search(text) or bands or _DIFF.search(text) or _FC.search(text) or '呢' in text):
            return ''
        easy = '逆诈称' in text
        hard = '诈称' in text.replace('逆诈称', '')
        return 'both' if easy and hard else 'easier' if easy else 'harder'
    if (_FC.search(text) or '实际难度' in text) and _WANT.search(text) and re.search(
            r'(?:高|低)于(?:标级|标定等级|标称等级)', text):
        return 'harder' if '高于' in text else 'easier'
    if _RECENT.search(text) and _SONG.search(text) and (_WANT.search(text) or bands
                                                       or re.search(r'(?:最新|最近)(?:的)?(?:[几一两\d]首)?(?:曲目|歌曲?|乐曲|新曲)', text)):
        return 'latest'
    if (bands or _RANGE.search(text)) and _FC.search(text) and re.search(r'最难|最高|偏难|最难打|从高到低', text):
        return 'fc_high'
    if (_ALL.search(text) or _RANGE.search(text) or bands and '乐队' in text) and _SONG.search(text) and _WANT.search(text) and not re.search(
            r'最|难打|容易|简单|好打|推荐|练习|手速|密度|全连|fc|定数|长按|好听|好看|喜欢|评价|难点|打法|适合|哪首', text):
        return 'list'
    return ''

def parse_selection(question, previous=None, *, shared=False):
    """A different speaker can opt into public filters, never into someone else's history."""
    if not question or len(question) > 420:
        return None
    raw = _clean(question).translate(str.maketrans('詐稱縱長', '诈称纵长'))
    if (_AVOID.search(re.sub(r'\s+', '', raw)) or _OTHER.search(raw)
            or re.search(r'(?:fc|全连)了', raw) and not _WANT.search(raw)):
        return None
    text = _HISTORY.sub(' ', raw)
    # A technical goal must come from a user request, not a quoted bot promise.
    explicit_share = shared_scope_requested(text)
    if shared and not explicit_share:
        previous = None
    bands = tuple(range(1, 6)) if _ALL.search(text) else tuple(
        i for i, name in enumerate(_BANDS, 1) if re.search(name, text))
    goal = _goal(text, bands)
    regions = {REGION_ALIASES[m[0]] for m in _REGION.finditer(text) if m[0] in REGION_ALIASES}
    diffs = {DIFFICULTY_NAMES[m[0].upper().removesuffix('难度')] for m in _DIFF.finditer(text)}
    # Bare answers to a clarification may contain only scope changes. Do not hijack
    # an ordinary new question that happens to mention "EX" or another region.
    bare = _DIFF.sub('', _REGION.sub('', _RANGE.sub('', _SHARE.sub('', text))))
    bare = _ALL.sub('', bare)
    for pattern, _ in LEVEL_PHRASES:
        bare = pattern.sub('', bare)
    bare = _SINGLE.sub('', bare)
    if previous and previous.goal in ('harder', 'easier', 'both', 'fc_high'):
        bare = _FC.sub('', bare)
    for name in _BANDS:
        bare = re.sub(name, '', bare)
    bare = re.sub(r'主要打|我打|我主要打|同样|我也|再试一次|再试试|给我一份|这个|范围|难度|区间|用|改成|换成|改为|切到|缩小到|缩到|且|'
                  r'改到|换到|再来|继续|只看|还是|那|呢|吧|呀|了|就|也|请你|请|着重|找|在|内|按|只|的|我|要|[\s,。?!:、]', '', bare)
    changed = (regions or diffs or bands or _RANGE.search(text) or _SINGLE.search(text) or '再试' in text
               or any(pattern.search(text) for pattern, _ in LEVEL_PHRASES))
    follow = previous and (explicit_share and goal or not bare and (explicit_share or changed))
    # A switch from FC comparisons to a drill is itself a follow-up. Only
    # the acknowledged user's chart filters carry over, not the FC ranking.
    if (previous and goal == 'practice'
            and previous.goal in ('harder', 'easier', 'both', 'fc_high', 'practice')):
        follow = True
    if previous and goal and not follow and (re.match(r'^(?:那|改成|换成|只看|同样|再看)', text)
                                              or re.fullmatch(r'(?:逆)?诈称[谱曲]?呢[?。]?', text)):
        follow = True
    if previous and previous.goal in ('harder', 'easier', 'both') and re.fullmatch(
            r'(?:好[, ]*)?(?:就|那)?(?:按|用|看)?\s*(?:fc|全连)(?:定数|估值|难度)?(?:吧|就行)?[。! ]*', text):
        follow = True
    if explicit_share and not previous and not goal:
        return None
    if not goal and not follow:
        return None
    if not goal and follow:
        goal = previous.goal
    if not read_flag('OURNOTES_SONG_PRACTICE' if goal == 'practice' else 'OURNOTES_SONG_SELECTION', True):
        return None
    inherited = previous if follow else None
    default = inherited or SongSelection(goal, CURRENT_REGION.get().code)
    if len(regions) > 1 or len(diffs) > 1:
        return replace(default, issue='请一次选一个区服和一个难度，例如日服 EXPERT。')
    difficulty = next(iter(diffs), default.difficulty)
    counts = _COUNT.findall(text)
    if len(counts) > 1:
        return replace(default, issue='请告诉我要列几首，分团时按每团计算。')
    limit = 0 if goal == 'practice' else default.limit
    if counts:
        value = counts[0].replace('两', '二')
        limit = int(value) if value.isdecimal() else '零一二三四五六七八九十'.index(value)
        if not 1 <= limit <= 10:
            return replace(default, issue='每次可列 1～10 首，分团时按每团计算。')
    try:
        levels = _bounds(_COUNT.sub('', _ALL.sub('', text)), difficulty)
    except ValueError:
        return replace(default, issue='请给一个明确的整数等级范围，例如 EX 24～29，起点不能超过终点。')
    low, high = levels or (default.low, default.high)
    drill = '、'.join(dict.fromkeys(_SPECIAL.findall(text)))
    # Keep only the requested practice type between turns, never a player profile.
    fc_requested = bool(_FC.search(text)) or (goal in ('harder', 'easier', 'both', 'fc_high') and default.fc_requested)
    return SongSelection(goal, next(iter(regions), default.region), difficulty, low, high,
                         bands or default.band_ids, limit, drill or default.practice,
                         fc_requested, continued=bool(follow))


def answer_selection(plan, repository, stats):
    """One bounded local response. No model retry on unsupported or partial data."""
    clarification = plan.clarification()
    if clarification:
        stats['status'] = 'invalid_argument' if plan.issue else 'clarify'
        return clarification
    filters = dict(server=plan.server, difficulty=plan.difficulty, low=plan.low, high=plan.high,
                   band_ids=plan.band_ids)
    if plan.goal == 'practice':
        from .song_practice import practice_answer
        answer = practice_answer(plan.practice, repository, stats=stats, **filters)
        tips = []
        if '短纵' in plan.practice or '长纵' not in plan.practice:
            tips.append('短纵从两下、三下开始，最后一下及时收手。')
        if '长纵' in plan.practice or '短纵' not in plan.practice:
            tips.append('长纵按四下分组稳拍，组间不停顿。双手交替前先看旁边有没有别的键。')
        return ''.join(tips) + '\n' + answer
    from .song_recommendation import recommend_songs
    return recommend_songs(repository, **filters, goal=plan.goal, stats=stats,
                           limit=plan.limit or (2 if len(plan.band_ids) > 1 else 5))
