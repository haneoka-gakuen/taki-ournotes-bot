"""Read a public Haneoka guide on explicit request. No knowledge writes or model calls."""
import asyncio
from functools import cache
import re
import time

from ..sources.errors import ChartDataError
from ..sources.haneoka.transport import public_response
from .guide_directory import ARTICLES

_ROOT = 'https://haneoka.org/zh-CN/guides/'
_GUIDE = re.compile(r'guides?|攻略|机制解析', re.I)
_READ = re.compile(r'读|看|查|讲|写了|说了|原文|正文|全文|摘录|markdown|怎么说|怎么写', re.I)
_URL = re.compile(re.escape(_ROOT) + r'([a-z0-9-]+)(?:\.md|/)(?:#([a-z0-9-]+))?')
_PREVIOUS = re.compile(r'^Haneoka《[^》\n]+》[^\n]* 原文摘录\n.+\n' + _URL.pattern + r'\Z', re.M | re.S)
_SHORT = {
    'event-points': ('活动pt', '挑战pt', '活动积分'),
    'just-window': ('扩窗', '扩判'), 'team-builder-manual': ('配队工具',),
    'team-builder-is-all-you-need': ('配队论文',), 'skip-live': ('跳过演出',),
    'daily-route': ('日常安排',), 'life-recovery': ('回复队',),
}


def _fold(text):
    return re.sub(r'[\W_]+', '', text.casefold())


@cache
def _labels():
    labels = []
    for key, (_, _, chapters) in ARTICLES.items():
        for name in _SHORT.get(key, ()):
            labels.append((_fold(name), key, ''))
        for anchor, heading, aliases in chapters:
            for name in (heading, *aliases):
                label = _fold(name)
                if len(label) >= 3 and label not in ('国际服', '日服', '新手攻略'):
                    labels.append((label, key, anchor))
    return labels


def _match(text, within=None):
    query = _fold(text)
    if within in ARTICLES:
        matches = [(len(name), anchor) for name, k, anchor in _labels()
                   if k == within and anchor and name in query]
        return within, max(matches, default=(0, ''))[1]
    exact = [(key, _fold(title)) for key, (_, title, _) in ARTICLES.items() if _fold(title) in query]
    if len(exact) > 1:
        return '', ''
    if len(exact) == 1:
        key, name = exact[0]
        rest = query.replace(name, '')
        return key, next((a for a, h, _ in ARTICLES[key][2] if _fold(h) in rest), '')
    hits = [(name, key, anchor) for name, key, anchor in _labels() if name in query]
    titles = [(name, key) for name, key, anchor in hits if not anchor]
    keys = {key for _, key in titles}
    if not keys:
        keys = {key for _, key, _ in hits}
    if len(keys) != 1:
        return '', ''
    key, = keys
    return key, max(((len(name), anchor) for name, k, anchor in hits if k == key and anchor),
                    default=(0, ''))[1]


def _paragraphs(raw, key):
    """Require the article's own identity and H1, then walk the complete Markdown."""
    url = _ROOT + key
    title = ARTICLES[key][1]
    header, sep, body = raw.decode('utf-8').replace('\r\n', '\n').partition('\n---\n')
    required = {'---', 'kind: "guides"', 'type: "article"', 'lang: "zh-CN"', 'server: "global"',
                f'id: "{key}"', f'canonical: "{url}/"', f'markdown: "{url}.md"', f'title: "{title}"'}
    if not header.startswith('---\n') or not sep or not required.issubset(header.splitlines()) or not body.strip().startswith('# ' + title + '\n'):
        return []
    result = []
    heading = parent = ''
    for block in body.strip().split('\n\n')[1:]:
        block = block.strip()
        if block.startswith('#'):
            heading = block.lstrip('# ').strip()
            if block.startswith('## '):
                parent = heading
            continue
        if block.startswith(('|', '![', '资料截至', '$$', '<', '~~~', '```')):
            continue
        plain = re.sub(r'\[([^\]\n]+)\]\(https://haneoka\.org/[^)\s]+\)', r'\1', block)
        if len(plain) >= 10 and not re.search(r'https?://|<|>|@|[\x00-\x09\x0b-\x1f]', plain):
            result.append((heading, plain, parent))
    return result


def _read(key, deadline):
    remaining = min(5.0, deadline - time.monotonic())
    if key not in ARTICLES or remaining <= 0:
        return []
    try:
        status, raw, headers = public_response(_ROOT + key + '.md', 512 * 1024, remaining, header_retry=False)
        if status == 200 and headers.get('content-type', '').split(';')[0].strip().lower() == 'text/markdown':
            return _paragraphs(raw, key)
    except (ChartDataError, UnicodeError):
        pass
    return []


async def guide_reply(question, delivered, deadline, limit):
    """Return a bounded, attributed excerpt, or empty for an unrelated turn."""
    previous = _PREVIOUS.search(delivered)
    link = _URL.search(question)
    named = re.search(r'haneoka|羽丘', question, re.I)
    if re.search(r'别读|不要读|别查|不要查|别看|不要看|论坛|帖子|社区|群聊|聊天记录|另外|顺便|别联网|不要联网|不要访问', question):
        return ''
    if '://' in question and (not link or re.findall(r'https?://[^\s，。！？]+', question) != [link[0]]):
        return ''
    follow = previous and re.search(r'这篇|那篇|这节|那节|接着读|继续读|读不到全文|那段|那一篇|这段', question)
    if not (link or named and (_GUIDE.search(question) or '《' in question) or follow
            or '《' in question and (_GUIDE.search(question) or previous)):
        return ''
    if not _READ.search(question) and not link and not (follow and '怎么' in question):
        return ''
    if link:
        key, anchor = link[1], link[2] or ''
    elif follow and not re.search(r'《|换一篇|另一篇|那篇|那一篇', question):
        key, anchor = _match(question, previous[1])
    else:
        key, anchor = _match(question)
    more = bool(previous and re.search(r'继续读|接着读', question))
    sample = not key and not link and not re.search(r'《|那篇|这篇|关于|有关', question) and re.search(
        r'能(?:不能)?读|读得到|读不到|能看|可以读|能否读', question)
    if sample:
        key = 'daily-route'
    if key not in ARTICLES:
        return '没定位到具体文章。发我 Haneoka 攻略的篇名或链接吧。\n' + _ROOT
    _, title, chapters = ARTICLES[key]
    url = _ROOT + key + '/'
    sections = {a: h for a, h, _ in chapters}
    if anchor and anchor not in sections:
        return '没找到这个小节。\n' + url
    paragraphs = await asyncio.to_thread(_read, key, deadline)
    if not paragraphs:
        return f'这次没能读到《{title}》的 Markdown 正文。\n' + url
    if more and key == previous[1]:
        start = next((i + 1 for i, (_, p, _) in enumerate(paragraphs) if '\n' + p + '\n' in delivered), None)
        if start is None:
            return '没能在当前正文里定位上次的段落。\n' + url
        paragraphs = paragraphs[start:]
    if anchor:
        paragraphs = [row for row in paragraphs if sections[anchor] in (row[0], row[2])]
    if not paragraphs:
        if anchor:
            return '这个小节没找到可单独摘读的文字。可以打开原文查看。\n' + url + '#' + anchor
        return '没有找到可继续摘读的正文段落。\n' + url
    if not more and not anchor:
        # Prefer the original paragraph containing the requested subject.
        focus = _fold(question).replace(_fold(title), '')
        terms = [term for term in _SHORT.get(key, ()) if term in focus]
        if terms:
            paragraphs.sort(key=lambda pair: -sum(term in _fold(pair[1]) for term in terms))
    heading, paragraph, _ = paragraphs[0]
    anchor = next((a for a, h in sections.items() if h == heading), '')
    section = f' · {heading}' if anchor else ''
    source = url + ('#' + anchor if anchor else '')
    intro = '我刚读到了这篇的 Markdown 正文。\n' if sample or '读不到全文' in question else ''
    result = f'{intro}Haneoka《{title}》{section} 原文摘录\n{paragraph}\n{source}'
    if len(result) <= limit:
        return result
    return f'《{title}》这段太长了，可以在原文里看。\n' + source
