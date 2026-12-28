"""Same-release mission milestones for the public activity guide."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import re

from .activity_guide import ITEM, MEMBER, positive
from .activity_infographic import source_date, source_name


@dataclass(frozen=True)
class TicketMissions:
    pool_id: str
    expires: int
    image: str
    goals: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class CampaignDay:
    unlock: int
    band: int
    completed: int


@dataclass(frozen=True)
class Campaign:
    days: tuple[CampaignDay, ...]
    closes: int
    member: int
    character: str
    clears: int
    grade: str


def event_tickets(event, pool):
    """The New Year item pool is linked by the event mission reward, not the featured card pools."""
    start, end = source_date(event['startAt']), source_date(event['endAt'])
    expires = source_date(pool['endAt'])
    ticket = pool['ticketItem']
    if (pool['category'] != 'ticket' or pool['id'] != '49' or source_date(pool['startAt']) != start
            or type(expires) is not int or expires < end or ticket['id'] != 2000025):
        raise ValueError('unmatched event mission ticket')
    labels = {(1, 0): '登录', (76, 0): '通关演出', (137, 0): '通关多人演出',
              (139, 3): '多人激奏区间前 3 名', (139, 2): '多人激奏区间前 2 名', (139, 1): '多人激奏区间第 1 名'}
    groups, seen = defaultdict(list), set()
    for row in event['missions']:
        raw = row['raw']
        if (raw['_eventId'] != int(event['id']) or row['sourceTable'] != 'MasterEventMission'
                or row['sourceId'] != raw['_id'] or row['sourceId'] in seen or len(row['rewards']) != 1):
            raise ValueError('invalid ticket mission')
        seen.add(row['sourceId'])
        result = row['rewards'][0]
        ref, item = result['resourceRaw'], result['reward']
        key = (ITEM, ticket['id'], 1)
        if (result['sourceId'] != row['sourceId'] or result['sourceTable'] != row['sourceTable']
                or raw['_missionRewardIds'] != [result['rewardId']] or ref['_id'] != result['rewardId']
                or (ref['_resourceType'], ref['_resourceId'], ref['_resourceCount']) != key
                or (result['resourceType'], result['resourceId'], result['resourceCount']) != key
                or (item['resourceType'], item['resourceId'], item['count']) != key):
            raise ValueError('inconsistent event mission ticket')
        kind = raw['_missionType']
        groups[kind, raw['_value'] if kind == 139 else 0].append(positive(raw['_achievementCount']))
    if (set(groups) != set(labels) or len(seen) != 111
            or any(sorted(goals) != list(range(1, len(goals)+1)) for goals in groups.values())):
        raise ValueError('incomplete ticket missions')
    return TicketMissions(pool['id'], expires, ticket.get('image') or '',
                          tuple((label, len(groups[key])) for key, label in labels.items()))


def _limited(entries, group, category):
    if not isinstance(entries, dict) or len(entries) > 20000:
        raise ValueError('invalid limited mission catalog')
    for key, row in entries.items():
        if row['kind'] != 'limited-mission' or row['groupId'] != group:
            continue
        if key != row['id'] or row['groupCategory'] != category:
            raise ValueError('unmatched limited mission')
        yield row


def starter_missions(entries, event):
    """The start-dash campaign is separate from both kinds of event missions."""
    goals = {}
    for row in _limited(entries, 3, 17):
        if (row['missionType'] != 167 or row['category'] != 17 or len(row['rewards']) != 1
                or not 0 < source_date(row['startAt']) <= source_date(event['startAt'])
                or source_date(row['endAt']) != 0):
            raise ValueError('unmatched starter mission')
        item = row['rewards'][0]
        goal = positive(row['goal'])
        if goal in goals or item['resourceType'] != ITEM:
            raise ValueError('invalid starter mission')
        goals[goal] = (item['resourceId'], positive(item['count']))
    if {goal: key for goal, (key, _) in goals.items()} != {1: 2000002, 2: 2000002, 3: 2000005}:
        raise ValueError('incomplete starter missions')
    return tuple((goal, *goals[goal]) for goal in sorted(goals))


def new_year_campaign(entries, event, master):
    """Group the staggered limited missions by releaseDay, not shared startAt or priority."""
    start, end = source_date(event['startAt']), source_date(event['endAt'])
    by_day = defaultdict(list)
    for row in _limited(entries, 4, 2):
        if (row.get('staggered') is not True or source_date(row['startAt']) != start
                or source_date(row['endAt']) != end):
            raise ValueError('unmatched campaign period')
        by_day[positive(row['releaseDay'])].append(row)
    if sorted(by_day) != [1, 2, 3, 4, 5]:
        raise ValueError('incomplete campaign days')
    bands = {source_name(band['bandName']): positive(band['bandId']) for band in master['bands'].values()}
    members, grades, days = set(), set(), []
    for day, rows in sorted(by_day.items()):
        if Counter(row['missionType'] for row in rows) != {1: 1, 2: 1, 79: 6, 125: 1}:
            raise ValueError('incomplete campaign objectives')
        if (next(row['goal'] for row in rows if row['missionType'] == 1) != day
                or next(row['goal'] for row in rows if row['missionType'] == 125) != 1
                or sorted(row['goal'] for row in rows if row['missionType'] == 79) != list(range(1, 7))):
            raise ValueError('invalid campaign clear steps')
        card = next(row for row in rows if row['missionType'] == 2)
        if card['goal'] != 8*day or len(card['rewards']) != 1:
            raise ValueError('unsupported campaign milestone')
        item = card['rewards'][0]
        if item['resourceType'] != MEMBER or item['count'] != 1 or item.get('rarity') != 3:
            raise ValueError('unmatched campaign member')
        members.add(positive(item['resourceId']))
        targets = set()
        for row in rows:
            if row['missionType'] not in (79, 125):
                continue
            description = source_name(row['title'])
            match = re.search('「([^」]+)」', description)
            if not match or bands.get(match[1]) not in range(1, 6):
                raise ValueError('unknown campaign band')
            targets.add(bands[match[1]])
            if row['missionType'] == 125:
                grade = re.search('スコアランク(SS|[SABCD])以上', description)
                if not grade or 'メンバーのみ' not in description:
                    raise ValueError('unknown campaign score rule')
                grades.add(grade[1])
        if len(targets) != 1:
            raise ValueError('ambiguous daily campaign band')
        days.append(CampaignDay(start+(day-1)*86400000, targets.pop(), card['goal']))
    if len(members) != 1 or len(grades) != 1 or len({d.band for d in days}) != len(days):
        raise ValueError('ambiguous campaign rewards')
    member = members.pop()
    card = master['members'][str(member)]
    if card['id'] != member or card['rarity'] != 3 or card.get('__contentPreview'):
        raise ValueError('campaign member unavailable')
    character = master['characters'][str(card['characterId'])]
    name = source_name(character['characterName'])
    if not name or character['characterId'] != card['characterId']:
        raise ValueError('campaign character unavailable')
    return Campaign(tuple(days), end, member, name, 6, grades.pop())
