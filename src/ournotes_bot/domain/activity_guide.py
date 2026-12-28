# L3: Verified guide facts. All stored dates are original catalog milliseconds.
from dataclasses import dataclass

from .activity_infographic import exact_id, nonnegative, source_date, source_name
from .info_catalog import ACTIVITY_ATTRIBUTES, CHALLENGE_EVENT, TRIAL_EVENT, activity_ranking_modes

SR_MEMBER_TICKET = 57
ITEM, MEMBER, SUPPORT, STAMP, STICKER, IMMERSIVE_HOME = 1, 2, 3, 9, 17, 19
KINDS = {ITEM: 'Item', MEMBER: 'MemberCard', SUPPORT: 'SupportCard', STAMP: 'Stamp', STICKER: 'Sticker', IMMERSIVE_HOME: 'HomeSpot'}
FIXED = 'MasterEventAchievementReward'
LOOP = 'MasterEventAchievementLoopReward'


def positive(value):
    if not nonnegative(value):
        raise ValueError('expected positive guide value')
    return value


@dataclass(frozen=True)
class Window:
    scope: str
    id: str
    start_ms: int
    end_ms: int

    def active(self, now_ms):
        return self.start_ms <= now_ms <= self.end_ms


def window(scope, row):
    start, end = source_date(row['startAt']), source_date(row['endAt'])
    if type(start) is not int or type(end) is not int or not 0 < start < end < 10**14:
        raise ValueError('invalid guide dates')
    return Window(scope, exact_id(row['id']), start, end)


@dataclass(frozen=True)
class Reward:
    kind: str
    resource_type: int
    id: int
    count: int
    name: str
    image: str


def reward(row):
    kind = KINDS[positive(row['resourceType'])]
    if row['kind'] != kind:
        raise ValueError('guide resource type mismatch')
    return Reward(kind, row['resourceType'], positive(row['resourceId']), positive(row['count']),
                  source_name(row['name']), row.get('image') or '')


@dataclass(frozen=True)
class Tiers:
    reward: Reward
    thresholds: tuple[int, ...]

    @property
    def total(self):
        return self.reward.count * len(self.thresholds)


@dataclass(frozen=True)
class Repeat:
    reward: Reward
    first_pt: int
    interval_pt: int


@dataclass(frozen=True)
class Milestones:
    targets: tuple[Tiers, ...]
    remaining: tuple[Tiers, ...]
    loops: tuple[Repeat, ...]


def milestones(event, tables):
    grouped, loops = {}, []
    for table in (FIXED, LOOP):
        expected = {}
        for row in tables[table]:
            if row['eventId'] != int(event['id']) or row['sourceTable'] != table or not row['rewardIds']:
                raise ValueError('foreign or empty achievement')
            for ident in row['rewardIds']:
                slot = (positive(row['id']), positive(ident))
                if slot in expected:
                    raise ValueError('duplicate achievement reference')
                expected[slot] = row
        for row in event['rewards']:
            if row['sourceTable'] != table:
                continue
            raw, ref = row['raw'], row['resourceRaw']
            item = reward(row['reward'])
            slot = positive(row['sourceId']), positive(row['rewardId'])
            reference = expected.pop(slot, None)
            if (not reference or any(reference[k[1:]] != value for k, value in raw.items())
                    or raw['_id'] != slot[0] or raw['_eventId'] != int(event['id'])
                    or slot[1] not in raw['_rewardIds'] or slot[1] != ref['_id']
                    or (item.resource_type, item.id, item.count) !=
                    (ref['_resourceType'], ref['_resourceId'], ref['_resourceCount'])
                    or (item.resource_type, item.id, item.count) !=
                    (row['resourceType'], row['resourceId'], row['resourceCount'])):
                raise ValueError('unmatched achievement reward')
            if table == LOOP:
                interval = positive(raw['_loopEventPoint'])
                loops.append(Repeat(item, nonnegative(raw['_loopStartEventPoint']) + interval, interval))
            else:
                points = positive(raw['_eventPoint'])
                grouped.setdefault(item, []).append(points)
        if expected:
            raise ValueError('incomplete achievements')
    targets, remaining = [], []
    for item, levels in grouped.items():
        target = item.resource_type in (MEMBER, STAMP) or (
            item.resource_type == ITEM and item.id in (1, SR_MEMBER_TICKET))
        (targets if target else remaining).append(Tiers(item, tuple(sorted(levels))))
    return Milestones(tuple(targets), tuple(remaining), tuple(loops))


@dataclass(frozen=True)
class Product:
    id: str
    reward: Reward
    cost: int
    limit: int

    @property
    def subtotal(self):
        return self.cost * self.limit


@dataclass(frozen=True)
class Shop:
    period: Window
    currency: Reward
    products: tuple[Product, ...]
    support_targets: tuple[Tiers, ...]

    @property
    def total_cost(self):
        return sum(row.subtotal for row in self.products)


def limited_shop(exchange, event):
    period = window('exchange', exchange)
    currency = reward(exchange['currency'])
    if (period.start_ms != source_date(event['startAt']) or currency != reward(event['eventItem'])):
        raise ValueError('badge exchange mismatch')
    products, supports = {}, {}
    for row in exchange['products']:
        limit = nonnegative(row['limit'])
        if not limit:
            continue
        key = exact_id(row['id'])
        if (key in products or row['paymentSteps'] or row['paymentStepResourceCounts']
                or row['resetType'] != 1 or source_date(row['startAt']) not in (0, period.start_ms)
                or source_date(row['endAt']) not in (0, period.end_ms)):
            raise ValueError('ambiguous limited product')
        item = reward(row['reward'])
        product = Product(key, item, positive(row['cost']), limit)
        products[key] = product
        if item.resource_type == SUPPORT:
            if item.count != 1 or limit > 100:
                raise ValueError('unsupported support bundle')
            supports.setdefault(item, []).append(product)
    targets = []
    for item, rows in supports.items():
        costs, total = [], 0
        for product in sorted(rows, key=lambda p: p.cost):
            for _ in range(product.limit):
                total += product.cost
                costs.append(total)
        targets.append(Tiers(item, tuple(costs)))
    return Shop(period, currency, tuple(products.values()), tuple(targets))


@dataclass(frozen=True)
class Bonus:
    card_type: int
    target: str
    id: int
    name: str
    image: str
    points: float | None
    item: float | None
    power: float | None


def bonus_levels(effects):
    values = {}
    allowed = {MEMBER: (0, 2), SUPPORT: (1, 2)}
    for effect in effects:
        resource, kind = positive(effect['resourceTypeConstraint']), nonnegative(effect['bonusType'])
        raw, ranks = effect['raw'], effect['perRank']
        if (kind not in allowed[resource] or len(ranks) != 5 or len(effect['targets']) != 1):
            raise ValueError('unknown guide bonus')
        target, ref = next(iter(effect['targets'].items()))
        field = {'memberCard': '_memberCardId', 'supportCard': '_supportCardId',
                 'band': '_bandId', 'attribute': '_cardType'}[target]
        ident = positive(raw[field])
        if target in ('memberCard', 'supportCard'):
            if (target != ('memberCard' if resource == MEMBER else 'supportCard')
                    or ref['resourceId'] != ident or ref['resourceType'] != resource):
                raise ValueError('foreign bonus card')
        elif target == 'attribute' and ident not in ACTIVITY_ATTRIBUTES:
            raise ValueError('unknown attribute')
        key = resource, target, ident, source_name(ref['name']), ref['image']
        group = values.setdefault(key, {})
        if kind in group or [row['rank'] for row in ranks] != [1, 2, 3, 4, 5]:
            raise ValueError('duplicate or incomplete bonus')
        group[kind] = (nonnegative(ranks[0]['value']) / 100, nonnegative(ranks[-1]['value']) / 100)
    return tuple(tuple(Bonus(*key, *(v[k][i] if k in v else None for k in range(3))) for i in (0, 1))
                 for key, v in values.items())



def full_bonus_targets(effects, band_ids, event_id):
    """Return complete unconstrained target sets and their full display curves."""
    groups, invalid = {}, set()
    fields = {'band': '_bandId', 'attribute': '_cardType'}
    selectors = {'_bandId', '_cardType', '_characterId', '_memberCardId', '_supportCardId', '_tagId'}
    ranks = {f'_rank{i}EffectValue' for i in range(1, 6)}
    raw_fields = selectors | ranks | {'_id', '_eventId', '_resourceTypeConstraint', '_eventBonusType'}
    known_bands = frozenset(range(1, 6))
    universes = {'band': known_bands if frozenset(band_ids) == known_bands else frozenset(),
                 'attribute': frozenset(ACTIVITY_ATTRIBUTES)}
    seen_ids = {}
    for effect in effects:
        targets = effect['targets']
        if len(targets) != 1:
            continue
        target, ref = next(iter(targets.items()))
        field = fields.get(target)
        if not field:
            continue
        resource, raw, kind = effect['resourceTypeConstraint'], effect['raw'], effect['bonusType']
        key = resource, target
        ident = raw.get(field)
        allowed = {MEMBER: (0, 2), SUPPORT: (1, 2)}
        try:
            curve = tuple(nonnegative(r['value']) for r in effect['perRank'])
            if (set(raw) != raw_fields or raw['_id'] in seen_ids
                    or type(ident) is not int or ident not in universes[target]
                    or any(raw[k] != 0 for k in selectors - {field})
                    or raw['_eventId'] != int(event_id)
                    or raw['_resourceTypeConstraint'] != resource or kind not in allowed[resource]
                    or raw['_eventBonusType'] != kind
                    or effect['sourceTable'] != 'MasterEventEffect' or effect['sourceId'] != raw['_id']
                    or effect['cardType'] != raw['_cardType']
                    or not source_name(ref['name'])
                    or (target == 'band' and ref.get('href') != f'/catalog/bands?band={ident}')
                    or [r['rank'] for r in effect['perRank']] != [1, 2, 3, 4, 5]
                    or curve != tuple(raw[f'_rank{i}EffectValue'] for i in range(1, 6))):
                raise ValueError('unverified complete target group')
            seen_ids[raw['_id']] = key
        except (KeyError, ValueError, TypeError):
            invalid.add(key)
            if raw.get('_id') in seen_ids:
                invalid.add(seen_ids[raw['_id']])
            continue
        group = groups.setdefault(key, {})
        channels = group.setdefault(ident, {})
        # Member PT and snapshot badge are parallel display channels, power
        # remains independent. Normalize both role-specific gain kinds to 0.
        channel = 2 if kind == 2 else 0
        if channel in channels:
            invalid.add(key)
        channels[channel] = curve
    return {key: tuple(sorted(next(iter(group.values())).items())) for key, group in groups.items()
            if key not in invalid and universes[key[1]] and set(group) == universes[key[1]]
            and all(channels == next(iter(group.values())) for channels in group.values())}


def max_bonuses(effects):
    return tuple(last for _first, last in bonus_levels(effects))


def guide_achievements(event):
    """Aggregate repeat drops of the same item even when the quantity changes.

    Read public event detail independently of the optional scoring master so
    that scoreless previews still have cumulative PT and badge milestones.
    """
    grouped, loops = {}, []
    for row in event['rewards']:
        if row['sourceTable'] not in (FIXED, LOOP):
            continue
        item, raw = row['reward'], row['raw']
        if raw['_eventId'] != int(event['id']):
            raise ValueError('foreign activity achievement')
        if row['sourceTable'] == LOOP:
            start, step = nonnegative(raw['_loopStartEventPoint']), positive(raw['_loopEventPoint'])
            loops.append(Repeat(reward(item), start + step, step))
            continue
        key = positive(item['resourceType']), positive(item['resourceId'])
        _, awards = grouped.setdefault(key, (item, []))
        awards.append((positive(raw['_eventPoint']), positive(item['count'])))
    targets = []
    for item, awards in grouped.values():
        count = sum(n for _, n in awards)
        is_card = item['resourceType'] in (MEMBER, SUPPORT)
        if is_card and count > 100:
            raise ValueError('activity card count limit')
        levels = tuple(sorted(pt for pt, n in awards for _ in range(n if is_card else 1)))
        targets.append((item, count, levels))
    return tuple(targets), tuple(loops)



def _checked_reward(row):
    raw, ref, item = row['raw'], row['resourceRaw'], row['reward']
    reward_id = positive(row['rewardId'])
    key = (positive(ref['_resourceType']), positive(ref['_resourceId']), positive(ref['_resourceCount']))
    if (raw['_id'] != row['sourceId'] or reward_id not in raw['_rewardIds'] or reward_id != ref['_id']
            or (row['resourceType'], row['resourceId'], row['resourceCount']) != key
            or (item['resourceType'], item['resourceId'], item['count']) != key):
        raise ValueError('unmatched event special reward')
    return reward_id


def event_special_rewards(event, *, region=None):
    """Validated global thresholds and PT rank rewards for one game region.

    Haneoka's intl projection uses TW/HK/MO as its raw master baseline.
    Its verified regionalEventPoints mapping carries the other game regions;
    absence or invalid provenance must never substitute the raw TW value.
    """
    global_rows, rank_rows = {}, {}
    regional_complete = True
    for row in event['rewards']:
        table = row['sourceTable']
        if table not in ('MasterEventGlobalAchievementReward', 'MasterEventRankingReward'):
            continue
        raw, item = row['raw'], row['reward']
        # Only the event PT ranking sticker rail is supported here; preserve
        # unrelated rank reward types for their existing consumers.
        if table == 'MasterEventRankingReward' and item.get('resourceType') != STICKER:
            continue
        reward_id = _checked_reward(row)
        if raw['_eventId'] != int(event['id']):
            raise ValueError('foreign event reward')
        if table == 'MasterEventRankingReward' and event.get('rankingDisabled') is True:
            continue
        # A global PT target is a signed 64-bit game counter, not a personal
        # point threshold. Retain exact integer values above the old int32 limit.
        if table == 'MasterEventGlobalAchievementReward':
            threshold = raw['_eventPoint']
            if type(threshold) is not int or not 0 <= threshold < 2**63:
                raise ValueError('invalid global event point target')
            regional = row.get('regionalEventPoints')
            if region in ('en', 'kr'):
                if (not isinstance(regional, dict) or type(regional.get('tw')) is not int
                        or regional['tw'] != threshold
                        or type(regional.get(region)) is not int or not 0 <= regional[region] < 2**63):
                    regional_complete = False
                    continue
                threshold = regional[region]
            elif region == 'tw' and regional is not None and (
                    not isinstance(regional, dict) or ('tw' in regional and
                    (type(regional['tw']) is not int or regional['tw'] != threshold))):
                regional_complete = False
                continue
            key = threshold, reward_id
            if key in global_rows:
                raise ValueError('duplicate global event point reward')
            global_rows[key] = (threshold, reward(item))
        else:
            first, last = positive(raw['_rankStart']), positive(raw['_rankEnd'])
            if last < first:
                raise ValueError('invalid event point rank reward')
            key = first, last, reward_id
            if key in rank_rows:
                raise ValueError('duplicate event point rank reward')
            rank_rows[key] = (first, last, item)
    return (tuple(global_rows[k] for k in sorted(global_rows)) if regional_complete else (),
            tuple(rank_rows[k] for k in sorted(rank_rows)))


def challenge_base_rewards(event):
    """Pair one-unit challenge PT and badges by score grade, not by reward group number."""
    currency = event['eventItem']
    if currency['resourceType'] != ITEM:
        raise ValueError('unsupported challenge reward')
    unit = [r.consumed for r in rates(event['boosts']['challenge']) if r.points == r.rewards == 1]
    if len(unit) != 1:
        raise ValueError('unknown challenge cost')
    grades = {}
    for row in event['rankings']:
        if row['kind'] != 'challenge':
            continue
        grade = positive(row['scoreRank'])
        points = positive(row['pointValue'])
        raw, groups = row['raw'], event['rewardGroups']
        if (grade in grades or grade != raw['_scoreRank'] or raw['_value'] != points
                or raw['_group'] != row['group'] or row['group'] != groups['challengeLiveEventPoint']
                or row['pointSourceId'] != raw['_id'] or len(row['rewards']) != 1):
            raise ValueError('invalid challenge point tier')
        prize = row['rewards'][0]
        fact = prize['raw']
        badges = positive(prize['resourceCount'])
        if (prize['sourceTable'] != 'MasterChallengeLiveEventReward' or prize['sourceId'] != fact['_id']
                or fact['_probability'] != 10000 or fact['_scoreRank'] != grade
                or fact['_eventGroup'] != groups['challengeLiveEventReward']
                or fact['_resourceType'] != ITEM or prize['resourceType'] != ITEM
                or fact['_resourceId'] != currency['resourceId'] or prize['resourceId'] != currency['resourceId']
                or fact['_resourceCount'] != badges):
            raise ValueError('invalid challenge badge tier')
        grades[grade] = (points, badges)
    if sorted(grades) != list(range(2, 8)):
        raise ValueError('incomplete challenge grades')
    return unit[0], tuple(grades[i] for i in sorted(grades))


@dataclass(frozen=True)
class RankingRewards:
    songs: int
    stickers: int
    cutoff: int
    ranks: dict[tuple[int, int], str]
    # Inclusive position range, hope prisms and the corresponding band prisms.
    prisms: tuple[tuple[int, int, int, int], ...]


def _prism_tiers(prizes, band):
    rows = []
    for (first, last), rewards in sorted(prizes.items()):
        items = [item for item in rewards if item['resourceType'] == ITEM]
        if not items:
            continue
        if type(band) is not int or not 1 <= band <= 5 or len(items) != 2:
            return ()
        amounts = {item['resourceId']: item['count'] for item in items}
        if set(amounts) != {33, 27+band}:
            return ()
        counts = amounts[33], amounts[27+band]
        if rows and rows[-1][1]+1 == first and rows[-1][2:] == counts:
            rows[-1] = (rows[-1][0], last, *counts)
        else:
            rows.append((first, last, *counts))
    return tuple(rows)


def ranking_rewards(event, master):
    """Cross-check mixed challenge boards by music reward group, never track order."""
    if event.get('eventType') != CHALLENGE_EVENT or event.get('rankingDisabled') is not False:
        return None
    modes = activity_ranking_modes(event) or ()
    if '挑战歌曲单曲榜' not in modes or '挑战歌曲总榜' not in modes:
        return None
    event_id = int(event['id'])
    single = 'MasterChallengeMusicRankingReward'
    total = 'MasterChallengeMusicTotalRankingReward'
    tables = master['events'][event['id']]['tables']
    songs = {}
    for track in master['challengeMusicTable']['rows']:
        if track['eventId'] == event_id:
            group = positive(track['rankingRewardGroup'])
            music = positive(track['liveMusicId'])
            if group in songs or music in songs.values():
                raise ValueError('ambiguous music ranking group')
            songs[group] = music
    if not songs:
        raise ValueError('missing ranked tracks')
    # A rank interval can pay several rewards. Match the entire set of IDs
    # against the same-release scoring projection before publishing totals.
    expected = {}
    for table in (single, total, 'MasterEventRankingReward'):
        for tier in tables[table]:
            board = songs[tier['group']] if table == single else (0 if table == total else -1)
            if table != single and tier['eventId'] != event_id:
                raise ValueError('foreign ranking interval')
            first, last = positive(tier['rankStart']), positive(tier['rankEnd'])
            for key in tier['rewardIds']:
                identity = table, positive(tier['id']), positive(key)
                if identity in expected or first > last:
                    raise ValueError('invalid reward interval')
                expected[identity] = board, first, last

    boards = {key: {} for key in (*songs.values(), 0, -1)}
    for row in event['rewards']:
        table = row['sourceTable']
        if table not in (single, total, 'MasterEventRankingReward'):
            continue
        raw = row['raw']
        board, first, last = expected.pop((table, row['sourceId'], _checked_reward(row)))
        if ((first, last) != (raw['_rankStart'], raw['_rankEnd'])
                or (table == single and (row['musicId'] != board or songs[raw['_group']] != board))
                or (table != single and raw['_eventId'] != event_id)):
            raise ValueError('mismatched challenge ranking')
        boards[board].setdefault((first, last), []).append(row['reward'])
    if expected:
        raise ValueError('incomplete ranking rewards')

    ranks, cutoffs, stickers, prisms = {}, set(), set(), set()
    for board, tiers in boards.items():
        previous = limit = 0
        for (first, last), prizes in sorted(tiers.items()):
            if first != previous+1:
                raise ValueError('overlapping or missing rank interval')
            previous = last
            for item in prizes:
                if item['resourceType'] != STICKER:
                    continue
                if (limit+1 != first or item['count'] != 1 or item['resourceId'] in stickers
                        or item.get('kind') not in ('Degree', 'Sticker')):
                    raise ValueError('ambiguous ranking sticker')
                limit = last
                stickers.add(item['resourceId'])
                if board >= 0:
                    ranks[board, last] = item.get('image') or ''
        if not limit:
            raise ValueError('missing ranking sticker')
        cutoffs.add(limit)
        if board > 0:
            prisms.add(_prism_tiers(tiers, master['songs'][str(board)]['bandId']))
    return RankingRewards(len(songs), len(stickers), cutoffs.pop() if len(cutoffs) == 1 else 0,
                          ranks, prisms.pop() if len(prisms) == 1 else ())


def event_special_rewards_pending(event, *, region=None):
    # Published New Year challenge event 10 has eight global thresholds and
    # four event PT rank tiers in all four live game regions. No other event
    # inherits these expectations merely because it is a challenge event.
    # The capture contract validates a dictionary before rendering. Keep
    # legacy/optional callers without that projection from inventing a special
    # reward mechanism on ordinary activities.
    if not isinstance(event, dict):
        return False
    new_year = event.get('id') == '10' and event.get('eventType') == 1
    try:
        if not new_year and not any(row.get('sourceTable') in (
                'MasterEventGlobalAchievementReward', 'MasterEventRankingReward')
                for row in event.get('rewards', ())):
            return False
        raw_global, rank_rows = event_special_rewards(event)
        global_rows = (event_special_rewards(event, region=region)[0]
                       if region in ('tw', 'en', 'kr') else raw_global)
    except (KeyError, ValueError, TypeError, AttributeError):
        return True
    # Future events with explicitly present global rows also require the
    # selected region's complete mapping, without an event10-sized assumption.
    if len(global_rows) != len(raw_global):
        return True
    return new_year and (len(global_rows) != 8 or len({points for points, _ in global_rows}) != 8
                         or len(rank_rows) != 4 or len({(first, last) for first, last, _ in rank_rows}) != 4)


@dataclass(frozen=True)
class Rate:
    consumed: int
    points: int
    rewards: int


def rates(rows):
    result = {}
    for row in rows:
        cost = positive(row['consumed'])
        if cost in result:
            raise ValueError('ambiguous boost rate')
        result[cost] = Rate(cost, positive(row['pointRate']), positive(row['rewardRate']))
    if not result:
        raise ValueError('missing boost rates')
    return tuple(result[k] for k in sorted(result))


@dataclass(frozen=True)
class Track:
    id: int
    title: str
    image: str
    attribute: int
    levels: tuple[int, ...]
    display_levels: tuple[int | float, ...] = ()


def guide_tracks(master, event):
    trial = event['eventType'] == TRIAL_EVENT
    rows = master['trialMusic'] if trial else master['challengeMusicTable']['rows']
    tracks = {}
    for row in rows:
        if row['eventId'] != int(event['id']):
            continue
        ident, attr = positive(row['liveMusicId']), positive(row['musicType'])
        song = master['songs'][str(ident)]
        title = source_name(song['musicTitle'])
        if ident in tracks or song['musicId'] != ident or not title or (attr not in ACTIVITY_ATTRIBUTES and (trial or attr != 99)):
            raise ValueError('ambiguous guide song')
        levels, displays = {}, {}
        for level in song['difficulty']:
            index, value = nonnegative(level['difficulty']), level['playLevel']
            if (index in levels or level['scoreId'] != ident * 100 + index
                    or type(value) is not int or not 1 <= value <= 99):
                raise ValueError('invalid chart level')
            display = level.get('displayLevel', value)
            if type(display) not in (int, float) or not 1 <= display <= 99:
                raise ValueError('invalid chart display level')
            levels[index], displays[index] = value, display
        tracks[ident] = Track(ident, title, song.get('jacketThumbUrl') or song['jacketUrl'],
                              attr, tuple(levels[i] for i in range(4)), tuple(displays[i] for i in range(4)))
    if not tracks:
        raise ValueError('missing guide songs')
    return tuple(tracks.values())


@dataclass(frozen=True)
class Simulation:
    member_count: int
    support_count: int
    characters: int
    character_rank: int
    instrument_level: int
    tgw_level: int
    music_memory: int
    character_memory: int
    difficulty: str = 'EXPERT'
    max_training: bool = True


@dataclass(frozen=True)
class SimulatedScore:
    song_id: int
    expert: int
    simulated_score: int
    proven: bool
    skill_positions: tuple[int, ...]


@dataclass(frozen=True)
class Formation:
    members: tuple[int, ...]
    supports: tuple[int, ...]
    songs: tuple[SimulatedScore, ...]
    leader_position: int = 1


def formations(scores, tracks):
    if not scores:
        return ()
    groups = {}
    by_song = {row['songId']: row for row in scores}
    if len(by_song) != len(scores) or by_song.keys() != {song.id for song in tracks}:
        raise ValueError('incomplete guide simulations')
    for track in tracks:
        row = by_song[track.id]
        members, supports = tuple(row['members']), tuple(row['snaps'])
        positions = tuple(members.index(key) + 1 for key in row['order'])
        if (sorted(positions) != [1, 2, 3, 4, 5] or type(row['proven']) is not bool
                or len(members) != 5 or len(supports) != 5 or len(set(supports)) != 5):
            raise ValueError('invalid skill order')
        result = SimulatedScore(track.id, track.levels[3], positive(row['score']), row['proven'], positions)
        groups.setdefault((members, supports), []).append(result)
    return tuple(Formation(tuple(int(key[1:]) for key in members), tuple(int(key[1:]) for key in supports),
                           tuple(songs)) for (members, supports), songs in groups.items())
