# L3: Read-only evidence for the Agent's catalog and calendar tools.
# Input: Original question and current repository identities.
# Effects: Read local aliases only. No source refresh, model or platform calls.
"""Recover explicit conditions for comparison with structured tool arguments."""
from __future__ import annotations

from dataclasses import replace
import re
import unicodedata

from ..commands import split_page
from ..data import SongNames
from ..domain.regions import REGION_ALIASES
from ..query.entity_lexicon import known_alias_names, resolve_entity, find_anchor
from ..query.song_identity import QueryProblem, song_choice_problem
from ..query.song_query import parse_filter
from ..query.song_conditions import DIFFICULTY_PATTERN, INTEGER_LEVEL_HINT, extract_song_conditions, remove_song_conditions
from ..query.card_catalog import LIVE, parse_card_request
from ..structured_query import QuerySpec

LIVE_LABELS = "|".join(map(re.escape, LIVE.values()))
_CHART = re.compile(r"(?:查一下|查询|查看|看看)?\s*(ZZENTITY\d+ZZ|\d{1,6})\s*的?\s*"
                    r"(EXPERT|EASY|NORMAL|HARD|EX|HD|EZ|NM)?\s*的?谱面", re.I)
REGION_PREFIX = r"(?:(" + "|".join(map(re.escape, sorted(REGION_ALIASES, key=len, reverse=True))) + r")\s*)?"


def protected_text(question, repository):
    text = unicodedata.normalize("NFKC", question).strip()
    names = set(known_alias_names(repository, text))
    for song in repository.songs:
        names.update(SongNames.spellings(song))
    for row in (*repository.songs, *repository.cards, *repository.support_cards):
        names.update((row.title, getattr(row, "band", ""), getattr(row, "character", "")))
        names.update(n for values in row.localized.values() for n in values.values())
    names.discard("")
    # Longest full names first, including adjacent Chinese grammar. English
    # fragments must not match inside unrelated words. Restore exact text later.
    saved = {}
    color_words = tuple(re.finditer(r"颜色|顏色|属性|屬性|[红紅蓝藍绿綠黄紫黑白橙青灰]色", text))
    candidates = sorted({unicodedata.normalize("NFKC", n) for n in names}, key=lambda n: (-len(n), n))
    if candidates:
        pattern = "|".join((r"(?<![A-Za-z])" if n[0].isascii() and n[0].isalpha() else "")
                           + re.escape(n) + (r"(?![A-Za-z])" if n[-1].isascii() and n[-1].isalpha() else "") for n in candidates)
        def keep(match):
            # A short entity such as the song 颜 must not consume part of 颜色.
            # Complete names (including titles containing color words) still win.
            if any(word.start() <= match.start() and match.end() <= word.end()
                   and match.end() - match.start() < word.end() - word.start()
                   for word in color_words):
                return match[0]
            index = len(saved)
            token = f"ZZENTITY{index}ZZ"
            while token.casefold() in text.casefold() or token in saved:
                index += 1
                token = f"ZZENTITY{index}ZZ"
            saved[token] = match[0]
            return token
        text = re.sub(pattern, keep, text, flags=re.I)
    replacements = {"請": "请", "國服": "国服", "臺服": "台服", "韓服": "韩服", "國際服": "国际服", "分類": "分类", "成員": "成员", "樂隊": "乐队", "樂曲": "乐曲", "藍色": "蓝色", "綠色": "绿色", "紅色": "红色",
                    "譜面": "谱面", "等級": "等级", "擊奏": "击奏", "純": "纯", "歷史": "历史", "活動": "活动",
                    "資料": "资料", "詳情": "详情", "查詢": "查询", "幫我": "帮我", "顏色": "颜色", "屬性": "属性",
                    "回復": "回复", "減少無效": "减少无效", "強化": "强化", "延長": "延长", "頁": "页", "級": "级",
                    "什麼": "什么", "簡介": "简介", "幾": "几", "為": "为"}
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text, saved


def restore(text, saved):
    for token, name in saved.items():
        text = text.replace(token, name)
    return text.strip()


def trim(text):
    text = re.sub(r"^(?:(?:请|帮我|给我|麻烦|查一下|找一下|查询|查看|查找|列出|看看|想看|只看|查|找|看)\s*)+", "", text)
    text = re.sub(r"(?:都有哪些|有哪些|有什么|有啥|有哪几首|有哪几张|哪些|所有|(?<!包含)全部|列表|的|[？?。！!])", " ", text)
    return text.strip()


def color_conditions(text):
    """Normalize color grammar after complete entity names have been protected."""
    text = re.sub(r"([红蓝绿黄紫黑白橙青灰])(?:色)?属性", r"\1色", text)
    text = re.sub(r"(?:颜色|属性)(?:是|为)?\s*(?:[=：:]\s*)?", "颜色=", text)
    text = re.sub(r"([红蓝绿黄紫黑白橙青灰])(?=卡|歌曲|歌|成员|角色|SNAP|留影|支援|快照)", r"\1色", text, flags=re.I)
    return text


def calendar_command(question, repository):
    """Ground calendar modes only when the whole question selects the same scope."""
    text = question.strip()
    text = text.strip('？?。！!')
    text = re.sub(r'^(?:请|帮我|查询|查看|查一下)\s*', '', text)
    event = re.fullmatch(REGION_PREFIX +
                         r'(?:本期|这期|当前|最近)活动(?:的)?(?:加成|奖励|任务|卡池)', text, re.I)
    if event:
        return '/查活动 ' + (event[1] + ' ' if event[1] else '') + '当前'
    text, saved = protected_text(question, repository)
    if re.search(r"[红蓝绿黄紫黑白橙青灰]色|颜色|属性", color_conditions(text)):
        return None  # Colored members refer to cards, not character profiles.
    text = re.sub(r'^(?:(?:请|請|帮我|幫我|查一下|查询|查詢|查看|看看|想看)\s*)+', '', text).strip(" ？?。！!")
    calendar = re.fullmatch(
        REGION_PREFIX +
        r"(现在|当前|最近|这期|本期|这次|下期|下一期|下次|下一次|下一个)(?:的)?\s*活动\s*"
        r"((?:啥时候|什么时候|何时|几号)(?:开始|结束)|(?:开始|结束)(?:时间|日期)(?:是什么|是啥|是几号)?|"
        r"结束了|结束|还在|还在进行|还没结束)(?:啊|呀|呢|吗|嘛|吧)?", text, re.I)
    if calendar:
        region, which, request = calendar.groups()
        if which in {'下期', '下一期', '下次', '下一次', '下一个'} and '开始' not in request:
            return None
        mode = '下期' if which in {'下期', '下一期', '下次', '下一次', '下一个'} else '日程开始' if '开始' in request else '日程'
        return '/查活动 ' + (region or '') + ' ' + mode
    current = re.fullmatch(
        REGION_PREFIX +
        r"(现在|当前|最近|这期|本期|这次)(?:的)?\s*(活动|卡池)\s*"
        r"(?:是什么|有哪些|有什么|详情|(?:啥时候|什么时候|何时|几号)(?:开始|结束)|"
        r"(?:开始|结束)(?:时间|日期)(?:是什么|是啥|是几号)?)?(?:啊|呀|呢|吗|嘛|吧)?", text, re.I)
    if current:
        region, which, kind = current.groups()
        region = (region or "").casefold()
        mode = "最近" if kind == "卡池" and which == "最近" else "当前"
        return f"/查{kind} " + (region + " " if region else "") + mode
    listing = re.fullmatch(REGION_PREFIX + r"(历史)?(活动|卡池)(?:有哪些|有什么|列表)", text, re.I)
    if listing:
        region, history, kind = listing.groups()
        return f"/查{kind} " + (region + " " if region else "") + ("历史" if history else "列表")
    detail = re.fullmatch(REGION_PREFIX + r"(活动|卡池)\s*(.+?)\s*(?:的)?详情", text, re.I)
    if detail:
        return "/查" + detail[2] + " " + (detail[1] + " " if detail[1] else "") + restore(detail[3], saved)
    detail = re.fullmatch(r"(.+?)\s*的?\s*(活动|卡池)详情", text)
    if detail:
        return ("/查活动 " if detail[2] == "活动" else "/查卡池 ") + restore(detail[1], saved).removesuffix("的")
    return None


class UnresolvedSong(QueryProblem):
    """An unresolved title is a diagnostic, never a directly executable list."""
    def __new__(cls, req, page):
        error = super().__new__(cls, "当前数据中无法确认这个查询对象，请用完整名称或 ID。", "unknown_entity")
        error.exploration = QuerySpec("song", page=page, song_filter=replace(req, term=""))
        return error


def catalog_conditions(question, repository, *, prepared=None):
    """Compare typed card or song filters against the original text, preserving titles."""
    text, saved = prepared if prepared is not None else protected_text(question, repository)
    text = color_conditions(text)
    if re.search(r"[红蓝绿黄紫黑白橙青灰]色|颜色=", text):
        text = re.sub(r"(?:角色|成员)(?=\s*(?:有哪些|都有谁|有什么|的|[?？]|$))", "成员卡", text)
    snap_card = re.search(
        r"SNAP|留影卡|支援卡|(?<!榜单)(?<!榜线)(?<!排名)(?<!数据)(?<!缓存)(?<!观测)(?<!历史)(?<!版本)(?<!公告)(?<!资料)快照",
        text, re.I,
    )
    card = snap_card or re.search(r"成员卡|角色卡|卡牌", text, re.I) or re.search(r"卡", text, re.I)
    if card:
        if re.search(r"(?<!哪)(?:多少|几)\s*张", text):
            return None  # Preserve field count questions (e.g. 有多少张快照 / 快照有多少张).
        if "技能" in text and not re.search(rf"LIVE(?:技能)?(?:分类|类型)?(?:是|为)?(?:=)?(?:{LIVE_LABELS})|(?:击奏|激奏)(?:技能)?(?:分类|类型)?(?:是|为)?(?:=)?(?:JUST|COMBO|LUCK)", text, re.I):
            return None  # Preserve textual skill search and field-short answers.
        # Textual skill search stays in the existing skill grammar. These are
        # source-classified LIVE / gekisou categories, not skill-description guesses.
        trigger = re.search(r"SNAP|快照|生日卡|[红蓝绿黄紫黑白橙青灰]色|(?<![A-Za-z])(?:BD|EX)(?![A-Za-z])|得意|LIVE|击奏|激奏|(?:SSR|SR|R)\s*(?:或|/|、)\s*(?:SSR|SR|R)|[=：:]", text, re.I)
        if not trigger and not re.search(r"(?<![A-Za-z])(?:SSR|SR|R)(?![A-Za-z])", text, re.I):
            return None
        support = snap_card is not None
        text = text[:card.start()] + " " + re.sub(r"^\s*(?:是|为)", "", text[card.end():])
        text = trim(text)
        text = re.sub(r"生日", " BD ", text)
        text = re.sub(r"(?i)(LIVE)(?:技能(?!延长))?(?:分类|类型)?(?:是|为)?\s*(?:[=：:]\s*)?", " LIVE=", text)
        text = re.sub(r"(?:激奏|击奏)(?:技能)?(?:分类|类型)?(?:是|为)?\s*(?:[=：:]\s*)?", " 击奏=", text)
        text = re.sub(r"得意(?:乐曲)?(?:标签)?(?:是|为)?\s*(?:[=：:]\s*)?", " 得意=", text)
        # Grammar-only tokens are masked above, so a title's color/rarity is intact.
        text = re.sub(r"([红蓝绿黄紫黑白橙青灰]色)", r" \1 ", text)
        text = re.sub(r"(?<![A-Za-z])(?:SSR|SR|R|BD|EX)(?![A-Za-z])", lambda m: " " + m[0] + " ", text, flags=re.I)
        text = re.sub(r"\s*(?:或|、)\s*", "/", text)
        text = re.sub(r"\s*[/,，|]\s*", "/", text)
        # Free entities and bare filters precede named dimensions. A protected
        # name after a dimension is deliberately retained as that field's value.
        text = restore(text, saved)
        try:
            req = parse_card_request(text, repository, support=support)
        except ValueError as exc:
            return QueryProblem(str(exc), "ambiguous" if "歧义" in str(exc) else "invalid_arguments")
        if not 1 <= req.page <= 100:
            return QueryProblem("页码应在 1～100 之间。")
        return QuerySpec("support_card" if support else "card", page=req.page, card_request=req)
    if not re.search(r"歌曲|乐曲|曲目|歌|谱面", text):
        return None
    text = re.sub(r'(ZZENTITY\d+ZZ)(?=(?:EX|HD|NM|EZ)\s*\d)', r'\1 ', text, flags=re.I)
    evidence = extract_song_conditions(text, include_explicit_lv=True)
    if (evidence.decimal_level(text)
            or re.search(r"lv\.?\s*=?\s*\d+\.\d+|\d+\.\d+\s*级", text, re.I)
            or any(re.match(r"\s*\d+\.\d+\s*(?:的?[歌乐曲谱]|[?？]?$)", text[m.end():])
                   for m in DIFFICULTY_PATTERN.finditer(text))):
        return QueryProblem(INTEGER_LEVEL_HINT)
    advanced = re.search(r"[红蓝绿黄紫黑白橙青灰]色|颜色|属性|激奏|击奏|纯(?:JUST|COMBO|LUCK)|\d+(?:\.\d+)?级|lv", text, re.I)
    if not advanced:
        chart = _CHART.fullmatch(text)
        if chart:
            from ..query.song_query import DIFFS
            term = restore(chart[1], saved)
            difficulty = DIFFS[(chart[2] or "EX").upper()]
            subject = find_anchor("chart", term, repository)
            if subject.song_choices:
                return song_choice_problem(subject.song_choices, difficulty)
            if subject.ambiguous:
                return QueryProblem("匹配多个歌曲，请用 ID 选择。", "ambiguous")
        return None
    if not re.search(r"[红蓝绿黄紫黑白橙青灰]色|颜色|属性|激奏|击奏|纯|全难度", text) and extract_song_conditions(text).has_level:
        return None
    text = trim(text)
    text = re.sub(r"(?:歌曲|乐曲|曲目|谱面|歌)(?:是)?", " ", text)
    text = re.sub(r"(?:激奏|击奏)(?:类型|顺序)?(?:是|为)?\s*(?:[=：:]\s*)?", " 激奏=", text)
    text = re.sub(r"激奏=同时包含", "激奏=包含全部", text)
    text = re.sub(r"(?<![=全])(?:带有|包含|带)(JUST|COMBO|LUCK)(?:\s*激奏=)?", r" 激奏=\1 ", text, flags=re.I)
    text = re.sub(r"(?<![=A-Za-z])(纯(?:JUST|COMBO|LUCK))", r" 激奏=\1 ", text, flags=re.I)
    text = re.sub(r"混合\s*激奏=", " 激奏=混合 ", text)
    text = re.sub(r"([红蓝绿黄紫黑白橙青灰]色)", r" \1 ", text)
    text = re.sub(r"\s*(?:或|、)\s*", "/", text)
    text = re.sub(r"([红蓝绿黄紫黑白橙青灰]色)\s*和\s*([红蓝绿黄紫黑白橙青灰]色)", r"\1/\2", text)
    evidence = extract_song_conditions(text, include_explicit_lv=True)
    if evidence.conflict:
        return QueryProblem("一次查询请指定一个等级条件和一个难度。")
    if evidence.has_level:
        text = remove_song_conditions(text, evidence) + f" {evidence.difficulty} lv{evidence.comparison}{evidence.level:g}"
    else:
        text = re.sub(r"(\d+(?:\.\d+)?)级", r" lv=\1 ", text)
    text, page = split_page(restore(text, saved))
    if not 1 <= page <= 100:
        return QueryProblem("页码应在 1～100 之间。")
    try:
        req = parse_filter(text, repository, force=True)
    except ValueError as exc:
        return QueryProblem(str(exc))
    anchor = find_anchor("song", req.term, repository) if req.term else None
    if anchor and anchor.song_choices:
        if req.levels:
            return QuerySpec("song", page=page, song_query=req.query)
        return song_choice_problem(anchor.song_choices)
    if anchor and anchor.ambiguous:
        return QueryProblem("匹配多个歌曲，请使用完整名称或 ID。", "ambiguous")
    if req.term and resolve_entity("song", req.term, repository) is None:
        # Free conversation often leaves words outside the command grammar.
        # Keep the parsed constraints, but never assert that those words matched a title.
        return UnresolvedSong(req, page)
    return QuerySpec("song", page=page, song_query=req.query)
