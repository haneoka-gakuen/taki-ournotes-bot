# L3: captured character and stage views -> data for the reviewed HTML templates.
"""The query layer selects the people and rounds. Templates never read the clock."""
import re
from html import escape
from itertools import groupby

from ..domain.regions import REGIONS
from .arena_stage import attribute_requests
from .html_sheet import HtmlSheet, register_artwork
from .night_assets import icon
from .ranking_html_assets import resolve

_BANDS = {1: '#3388BB', 2: '#881144', 3: '#FF7788', 4: '#AA22EE', 5: '#FFAA33'}
_PROFILE = ('nickname', 'constellation', 'height', 'school', 'schoolClass', 'hobby',
            'favoriteFood', 'hatedFood', 'catchCopy', 'description')


def _person(person, locale):
    def field(key):
        values = person.fields.get(key, {})
        return values.get(locale) or values.get('zh') or values.get('ja') or values.get('en') or ''

    full_name = person.names.get(locale) or person.name
    stage, _, name = full_name.rpartition(' / ')
    color = person.color.lstrip('#')
    month, day = person.birthday or (None, None)
    return {
        'id': person.id, 'band': person.band_id, 'name': escape(name), 'stage': escape(stage),
        'color': '#' + color if re.fullmatch('[A-Fa-f0-9]{6}', color) else _BANDS[person.band_id],
        'part': escape(field('bandPart')), 'english': escape(field('englishName').split(' / ')[-1]),
        'voiceActor': escape(re.sub(r'^CV[.．]?\s*', '', field('voiceActor'))),
        'birth': {'month': month, 'day': day},
        **{key: escape(field(key)) for key in _PROFILE},
    }


def build_character(view, locale='zh'):
    records = view.characters
    if not records or any(p.id not in range(1, 26) or p.band_id not in _BANDS or p.non_playable for p in records):
        # This set of portraits is calibrated for the five original bands.
        return None
    if view.layout == 'character':
        kind = 'profile'
    elif view.layout == 'directory':
        kind = 'band' if len({p.band_id for p in records}) == 1 else 'directory'
    else:
        kind = 'candidates' if view.title.startswith('角色候选') else 'part'
    bands = {p.band_id: {'name': escape(p.band_names.get(locale) or p.band), 'color': _BANDS[p.band_id]}
             for p in records}
    groups = []
    for _, members in groupby(records, key=lambda p: p.band_id):
        ids = [p.id for p in members]
        groups.extend(ids[i:i + 5] for i in range(0, len(ids), 5))
    model = dict(view=kind, people=[_person(p, locale) for p in records],
                 groups=groups, bands=bands)
    return HtmlSheet('character', model, {}, 1440)


def _round(entry, attributes, all_attribute):
    if entry is None:
        return None
    return dict(startAt=entry.start, endAt=entry.end, musicType=entry.attribute, missions=entry.missions,
                attributeImage=attributes.get(entry.attribute_url) or (all_attribute if entry.attribute == 99 else None))


def build_stage(arena, load=None):
    region = REGIONS[arena.region]
    if not any(b.current or b.upcoming for b in arena.bands) or arena.status == '已结束':
        return None
    files = {}
    attributes = resolve(files, attribute_requests(arena), load, synchronous=True)
    # The existing reviewed song asset is the official ALL mark as well. Do not
    # substitute a card type, five separate colours or the original-song rule.
    all_attribute = None
    if any(round.attribute == 99 and not attributes.get(round.attribute_url)
           for b in arena.bands for round in (b.current, *b.upcoming) if round):
        mark = icon('song/assets/attr99.png', (120, 120))
        if mark is not None:
            with mark:
                all_attribute = register_artwork(files, mark, source='stage')
    bands = [dict(id=b.band, name=escape(b.name), current=_round(b.current, attributes, all_attribute),
                  next=[_round(item, attributes, all_attribute) for item in b.upcoming], hasRules=b.has_rules)
             for b in arena.bands]
    return HtmlSheet('stage', {
        'region': region.code, 'label': region.label, 'zone': region.zone_label,
        'offset': region.tz.utcoffset(None).total_seconds() / 3600,
        'solo': arena.solo, 'status': arena.status, 'bands': bands,
        'season': dict(season=arena.season, startAt=arena.start, endAt=arena.end),
    }, files, 1080, 2)
