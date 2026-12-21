"""Rehearse a redacted handover in memory. No target path, operator secrets, clients or live service."""
import argparse
import json
import re
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from ournotes_bot.application.news_store import NewsStore


def check(condition):
    if not condition:
        raise ValueError('invalid redacted handover manifest')


def number(value):
    check(isinstance(value, str) and re.fullmatch('[1-9][0-9]{0,19}', value))
    return value


def preview(manifest):
    check(isinstance(manifest, dict) and set(manifest) == {
        'handle', 'user_id', 'last_id', 'groups', 'excluded', 'parts', 'baseline'})
    name = manifest['handle']
    check(isinstance(name, str) and re.fullmatch('[a-z0-9_]{1,15}', name))
    groups = manifest['groups']
    check(isinstance(groups, list) and 0 < len(groups) <= 32 and
          all(isinstance(g, str) and re.fullmatch('[A-Z]{1,3}', g) for g in groups))
    check(len(set(groups)) == len(groups))
    for key in ('excluded', 'parts', 'baseline'):
        check(isinstance(manifest[key], list))
    report = Counter()
    exceptions = []
    store = NewsStore(':memory:', 'exercise-only')
    with closing(store.db) as db, db:
        db.execute("INSERT INTO sources VALUES(?,?,?,NULL,NULL,0,0,'')",
                   (name, number(manifest['user_id']), number(manifest['last_id'])))
        for value in manifest['excluded']:
            report['excluded'] += db.execute(
                "INSERT OR IGNORE INTO withdrawn VALUES(?)", (number(value),)).rowcount
        for source in ('baseline', 'parts'):
            for i, row in enumerate(manifest[source]):
                check(isinstance(row, dict) and set(row) == {'group', 'post', 'part', 'state'})
                gid, post, part, state = row['group'], number(row['post']), row['part'], row['state']
                check(isinstance(gid, str) and re.fullmatch('[A-Z]{1,3}', gid))
                check(type(part) is int and 0 <= part <= 4)
                check(state in ('sent', 'pending', 'failed', 'sending', 'unknown'))
                mapped = {'sent': 'success', 'pending': 'preview', 'failed': 'preview',
                          'sending': 'uncertain', 'unknown': 'uncertain'}[state]
                previous = store.one("SELECT status FROM outbox WHERE gid=? AND post=? AND part=?", (gid,post,part))
                if gid not in groups:
                    issue = 'unmapped'
                elif store.one("SELECT 1 FROM withdrawn WHERE post=?", (post,)):
                    issue = 'excluded_part'
                elif previous:
                    issue = 'duplicate' if previous[0] == mapped else 'conflict'
                else:
                    db.execute("INSERT INTO outbox VALUES(?,?,NULL,?,?,NULL,NULL,0,NULL)", (gid,post,part,mapped))
                    report[mapped] += 1
                    if mapped == 'success':
                        continue
                    issue = state
                exceptions.append(dict(source=source, row=i, post=post, group=gid, part=part, reason=issue))
        return dict(account=name, cursor=store.one("SELECT anchor FROM sources")[0],
                    input_parts=len(manifest['parts']), baseline=len(manifest['baseline']),
                    imported=dict(report), exceptions=exceptions,
                    sendable=store.one("SELECT count(*) FROM outbox WHERE status='pending'")[0],
                    cutover=False)


def example():
    prior = dict(group='A', post='80', part=0, state='sent')
    return dict(handle='example', user_id='1', last_id='125', groups=['A','B'],
                excluded=[str(i) for i in range(101,126)], baseline=[prior],
                parts=[prior, dict(prior,state='pending'), dict(prior,part=1,state='unknown'),
                       dict(prior,post='99',state='pending'), dict(prior,post='111'),
                       dict(prior,group='C'), dict(prior,group='B')])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--example', action='store_true', help='Use a synthetic example instead of stdin')
    args = parser.parse_args()
    try:
        if args.example:
            data = example()
        else:
            raw = sys.stdin.buffer.read(4_000_001)
            check(len(raw) <= 4_000_000)
            data = json.loads(raw)
        print(json.dumps(preview(data), indent=2))
    except (ValueError, TypeError):
        parser.error('Invalid redacted manifest. See docs/NEWS_STAGE1.md.')
