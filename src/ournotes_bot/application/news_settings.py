"""Owner-only configuration and display policy for the personal news service."""
import json
import re
from datetime import datetime, timedelta, timezone

from .backend_protocol import require, identity

ZONE = timezone(timedelta(hours=8))
TTL = 30 * 86400
DEFAULTS = dict(enabled=False, accounts=[], groups=[], model='main', monthly=0, currency='USD', interval=30, x_budget=0)
TYPES = ('original', 'repost', 'reply', 'quote')
GID = r'[a-zA-Z0-9_-]{1,128}'


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def names(values, pattern, maximum):
    require(isinstance(values, list) and len(values) <= maximum and all(
        identity(x) and re.fullmatch(pattern, x) for x in values) and len(set(values)) == len(values), 'news_names')
    return set(values)


def validate(cfg):
    require(isinstance(cfg, dict) and set(cfg) == set(DEFAULTS) and type(cfg['enabled']) is bool
            and cfg['model'] in ('main', 'fallback') and type(cfg['monthly']) is int
            and cfg['currency'] in ('USD','CNY') and 0 <= cfg['monthly'] <= 100000 and type(cfg['interval']) is int and 5 <= cfg['interval'] <= 3600
            and type(cfg['x_budget']) is int and cfg['x_budget'] == 0
            and isinstance(cfg['accounts'], list) and len(cfg['accounts']) <= 100
            and isinstance(cfg['groups'], list) and len(cfg['groups']) <= 32, 'news_config')
    accounts, tags, groups = set(), set(), set()
    for item in cfg['accounts']:
        require(isinstance(item, dict) and set(item) == {'handle','label','enabled','minutes','tags','types','translate'}
                and identity(item['handle']) and re.fullmatch('[a-z0-9_]{1,15}', item['handle'])
                and item['handle'] not in accounts and identity(item['label']) and len(item['label']) <= 40 and not re.search('[<>]',item['label'])
                and type(item['enabled']) is bool and type(item['translate']) is bool
                and type(item['minutes']) is int and 2 <= item['minutes'] <= 1440, 'news_account')
        accounts.add(item['handle'])
        tags.update(names(item['tags'], r'[^,\n，]{1,30}', 12))
        require(names(item['types'], '[a-z]+', 4) <= set(TYPES), 'news_filter')
    for group in cfg['groups']:
        require(isinstance(group, dict) and set(group) == {'id','enabled','include','exclude','tags'}
                and identity(group['id']) and re.fullmatch(GID, group['id']) and group['id'] not in groups
                and type(group['enabled']) is bool, 'news_group')
        groups.add(group['id'])
        for field in ('include','exclude'):
            require(names(group[field], '[a-z0-9_]{1,15}', 100) <= accounts, 'news_members')
        require(names(group['tags'], r'[^,\n，]{1,30}', 100) <= tags, 'news_tags')
    require(len(encode(cfg).encode()) <= 30000, 'news_size')


def matches(group, account):
    name = account['handle']
    return (name not in group['exclude'] and
            (name in group['include'] or bool(set(group['tags']).intersection(account['tags']))))


def targets(cfg):
    if not cfg['enabled']:
        return set()
    return {(g['id'], a['handle'], kind) for g in cfg['groups'] if g['enabled']
            for a in cfg['accounts'] if a['enabled'] and a['translate'] and matches(g, a)
            for kind in a['types']}


def caption(info, label, translation):
    owner = info['name'] or info['author']
    title = f"【{label}】@{info['source']}"
    if info['kind'] == 'repost':
        title = f"【{label}】转推了【{owner}】"
    body = f"{title}\n\n{translation}\n\n"
    if info['kind'] == 'repost':
        body += '原帖发布于 '
    body += datetime.fromtimestamp(info['published'], ZONE).strftime('%Y-%m-%d %H:%M')
    return re.sub(r'https?://\S+', '', body, flags=re.I).strip()
