"""Compose final-turn instructions and resolve sources issued in this turn."""

from dataclasses import dataclass
import json
import re
from urllib.parse import parse_qsl, urlsplit


def closing_instruction(*, public_guide, story_premise, story_fact, just_evidence, participation,
                        coverage, scope_note):
    if public_guide:
        text = '用本轮提供的公开导航直接回答，优先给用户问的功能和入口。'
    elif story_premise:
        text = ('本轮只按群友给定的关系推导。用「按你给的关系」说明前提，说清辈分和能确定的称谓。'
                '长幼或婚姻没给就不猜，不把假设说成原作设定。')
    elif story_fact:
        text = '只答群友问到的项。缺的答案直说不知道。单项未知只写这一句，提到多个人时用名字。'
    elif just_evidence:
        text = '只输出本轮回复。用实际读到的审核资料回答，缺失的结论直接说不知道。'
    elif participation:
        text = '本轮检索预算结束。结合当前群聊和已有结果决定是否接话，按 reply/skip/defer 的 JSON 格式输出，不要再调用工具。'
    else:
        text = '本轮检索预算结束。用已有资料和计算结果给出完整结论；确实查不到的单项简短标明具体缺口，不再调用工具。'
    if coverage is not None:
        text += '\n任务完成情况：' + json.dumps(coverage, ensure_ascii=False) + '；逐项回应，缺资料的项目直接说具体缺口。'
    if scope_note:
        text += '\n' + scope_note
    return text


WEB_URL = r'https?://(?:[^\s()<>\[\]，。；！？）]|\([^\s()<>]*\))+'


def web_url_key(url, *, keep_fragment=False):
    try:
        parts = urlsplit(url)
    except ValueError:
        return (url,)
    query = tuple((name, value) for name, value in parse_qsl(parts.query, keep_blank_values=True)
                  if not name.lower().startswith('utm_'))
    return (parts.scheme.lower(), parts.netloc.lower(), parts.path.replace('%28', '(').replace('%29', ')'),
            query, parts.fragment if keep_fragment else '')


WEB_MARKER = re.compile(r'\[W([0-9]{1,4})\](?!\()')


def cited_web_answer(text, references):
    """Resolve only source IDs issued in this turn. Keep the full footer for unmarked replies."""
    refs = tuple(references)
    if not refs:
        return text, refs
    indices = [int(n) for n in WEB_MARKER.findall(text)]
    if not indices:
        return text, refs
    if any(not 1 <= n <= len(refs) for n in indices):
        return WEB_MARKER.sub('', text).strip(), refs
    selected = {}

    def inline(match):
        ref = refs[int(match[1]) - 1]
        key = web_url_key(ref['url'])
        if key in selected:
            return ''
        selected[key] = ref
        url = ref['url'].replace('(', '%28').replace(')', '%29')
        return f'[来源{len(selected)}]({url})'

    linked = WEB_MARKER.sub(inline, text)
    return linked, tuple(selected.values())


def append_web_sources(text, references):
    linked={web_url_key(url) for url in re.findall(r'\]\((' + WEB_URL + r')\)', text, re.I)}
    missing=[]
    for ref in references:
        identity=web_url_key(ref['url'])
        if identity in linked:continue
        linked.add(identity)
        title=re.sub(r'[\[\]<>\r\n]',' ',ref['title'])
        if len(title)>64:title=title[:63]+'…'
        missing.append('['+title+']('+ref['url'].replace('(','%28').replace(')','%29')+')')
    return text+'\n\n来源：\n'+'\n'.join(missing) if missing else text


def delivered_web_urls(text, references):
    """Intersect the final visible links with typed citations, after any length rewrite."""
    allowed = {ref['url'].replace('(', '%28').replace(')', '%29') for ref in references}
    linked = re.findall(r'\]\((' + WEB_URL + r')\)', text, re.I)
    return tuple(dict.fromkeys(url for url in linked if url in allowed))[:4]


def previous_web_text(previous, lead, limit, *, excerpt=True):
    text, urls = previous
    links = ''
    for i,url in enumerate(urls,1):
        link = f'\n[上次来源{i}]({url})'
        if len(lead + links + link) <= limit:
            links += link
    if not links:
        return None
    if excerpt:
        # Quote delivered wording as such. Never replay raw search drafts or arbitrary URLs.
        body = text.split('\n来源：',1)[0]
        body = re.sub(r'\[来源\d+\]\('+WEB_URL+r'\)','',body)
        body = re.sub(r'\[([^\]]*)\]\('+WEB_URL+r'\)',r'\1',body)
        body = re.sub(WEB_URL,'',body,flags=re.I).strip()
        space = min(360, limit - len(lead + links) - 16)
        if body and space >= 60:
            end = max(body.rfind(mark,0,space) for mark in ('。','！','？','\n'))+1
            if len(body)<=space or end:
                lead += '\n上次答复摘录：\n'+(body if len(body)<=space else body[:end].rstrip()+'…')
    return lead+links


def web_timeout_text(prefix, references, limit):
    """Keep only typed citations. Search prose and page titles are not an answer."""
    text = prefix + '查到了相关资料，但没来得及整理出结论。'
    links = 0
    for ref in references:
        url = ref['url'].replace('(', '%28').replace(')', '%29')
        candidate = text + f'\n[来源{links+1}]({url})'
        if len(candidate) <= limit:
            text = candidate
            links += 1
            if links == 2:
                break
    return text if links else None


@dataclass(frozen=True, slots=True)
class ReplyDraft:
    text: str
    draft: str
    attribution: str
    sources: tuple
    protected: bool


def assemble_reply(text, prefix, references, *, protected, site_quote, attribution):
    """A verified or cancelled task cannot acquire model-supplied links or a later rewrite."""
    if attribution is not None and not protected:
        # Replace standalone model-written Haneoka labels with the verified footer.
        text=re.sub(r'(?im)^[ \t]*(?:来源|資料來源|资料来源|source)[：:][ \t]*Haneoka'
            r'(?:[ \t]*[（(](?:日服|国际服(?:英文)?)[）)]|[ \t]*(?:日服|国际服(?:英文)?)'
            r'(?:[ \t]*[（(](?:版本[ \t]*)?[\w.-]+[）)]|[ \t]*(?:角色)?(?:数据|资料|档案))'
            r'|[ \t]*/[ \t]*(?:日服|国际服(?:英文)?)'
            r'(?:[ \t]*/[ \t]*版本[ \t]+[\w.-]+)?)?[ \t]*$', '', text).rstrip()

    footer = attribution() if attribution is not None and (site_quote or not protected) else ''
    draft, sources = (text, ()) if protected else cited_web_answer(text, references)
    rendered = append_web_sources(prefix + draft + footer, sources)
    return ReplyDraft(rendered, draft, footer, sources, protected)
