"""Bounded, public FxEmbed timeline reads. Never uses personal login or paid X credentials."""
import json
import re
from time import time
from urllib.parse import urlsplit

import aiohttp


class FeedError(ValueError):
    pass


def number(value):
    if not re.fullmatch(r'[1-9]\d{0,19}', str(value), re.ASCII):
        raise FeedError('invalid_identity')
    return str(value)


def handle(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_]{1,15}', value):
        raise FeedError('invalid_handle')
    return value.lower()


def media_type(link):
    if not isinstance(link, str) or len(link) > 2048 or not link.isascii() or re.search(r'[\s\\#]', link):
        raise FeedError('invalid_media')
    target = urlsplit(link)
    if target.scheme == 'https':
        if target.netloc == 'pbs.twimg.com' and target.path.startswith('/media/'):
            return 1
        if target.netloc == 'video.twimg.com' and target.path.endswith('.mp4'):
            return 2
    raise FeedError('invalid_media')


def media_urls(item):
    group = item.get('media') or {}
    items = group.get('all') or []
    if (not items and group) or len(items) > 4:
        raise FeedError('unsupported_media')
    links = []
    for asset in items:
        link = asset['url']
        expected = {'photo': 1, 'video': 2, 'gif': 2}.get(asset['type'])
        if media_type(link) != expected:
            raise FeedError('unsupported_media')
        links.append(link)
    return links


def parse_post(item, account, now):
    """Keep the publisher and author separate. Repost publication time is often unavailable."""
    author = item['author']
    share = item.get('reposted_by')
    actor = share or author
    if handle(actor['screen_name']) != account or actor.get('protected') or author.get('protected'):
        raise FeedError('identity_changed')
    post = number(item['id'])
    reply = item.get('replying_to')
    kind = ('repost' if share else 'reply' if reply else 'quote' if item.get('quote') else 'original')
    published = item['created_timestamp']
    if type(published) is not int or not 0 < published <= now + 300:
        raise FeedError('invalid_time')
    raw = item.get('text')
    reason = ''
    if not isinstance(raw, str) or not re.sub(r'https?://\S+', '', raw, flags=re.I).strip() or len(raw) > 6000 or raw.rstrip().endswith(('…', '...')):
        reason = 'incomplete'
    if item.get('article') or item.get('is_note_tweet') or item.get('quote') or reply:
        reason = 'context_required'
    links = []
    try:
        links = media_urls(item)
    except (ValueError, KeyError, TypeError, AttributeError):
        reason = 'unsupported_media'
    display_name = ' '.join(str(author.get('name') or '').split())[:60]
    if '<' in display_name or '>' in display_name:
        display_name = ''
    return dict(post=post, author=handle(author['screen_name']), name=display_name,
                actor=number(actor['id']), source=account, kind=kind, published=published,
                text=raw[:6000] if isinstance(raw, str) else '', media=links, reason=reason,
                parent=str(reply.get('status') or '')[:20] if isinstance(reply, dict) else '')


async def read_page(session, account, cursor):
    params = {'with_replies': '1'}
    if cursor:
        params['cursor'] = cursor
    url = f'https://api.fxtwitter.com/2/profile/{handle(account)}/statuses'
    async with session.get(url, params=params, allow_redirects=False) as response:
        if response.status != 200:
            raise FeedError(f'http_{response.status}')
        data = bytearray()
        async for chunk in response.content.iter_chunked(32768):
            data.extend(chunk)
            if len(data) > 4_000_000:
                raise FeedError('oversized_page')
        result = json.loads(data)
        if result.get('code') != 200 or not isinstance(result.get('results'), list) or not 1 <= len(result['results']) <= 100:
            raise FeedError('empty_page')
        return result['results'], (result.get('cursor') or {}).get('bottom')


async def timeline(account, anchor, *, pages=8):
    """Do not advance past a missing boundary. Use timeline order, not numeric sort of repost IDs."""
    found = []
    cursor = None
    seen = set()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=22), trust_env=False) as client:
        for _ in range(pages):
            items, cursor = await read_page(client, account, cursor)
            for item in items:
                if item.get('pinned') or item.get('is_pinned'):
                    continue
                post = parse_post(item, account, time())
                if post['post'] in seen:
                    continue
                seen.add(post['post'])
                found.append(post)
                if anchor and post['post'] == anchor:
                    return found
            if not anchor and found:
                return found
            if not isinstance(cursor, str) or not 0 < len(cursor) <= 4096:
                break
    raise FeedError('gap')
