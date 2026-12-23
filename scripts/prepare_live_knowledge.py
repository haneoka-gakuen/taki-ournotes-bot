"""Prepare a new, unapproved full snapshot for review. Never opens live state."""
import argparse
from dataclasses import asdict
from itertools import groupby
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from ournotes_bot.application.library_admin import changes
from ournotes_bot.domain.knowledge import GAME
from ournotes_bot.query.live_notes import NOTES, timing_title
from ournotes_bot.sources.knowledge_files import eligible, parse_document, scan_directory, validate_delivery

DATA = ROOT / 'docs/knowledge'
GRADES = {'5': 'PERFECT', '4': 'GREAT', '3': 'GOOD', '2': 'BAD', '1': 'MISS', '6': 'JUST'}
ENGINE_REVISION = '00864d0d10ea7ed2496c20d154cb6dbbd40832fa'
ENGINE_NOTE = 'https://github.com/haneoka-gakuen/taki-ournotes-bot/blob/{revision}/docs/knowledge/live-engine.md'


def table_article(table, locator, slug, title, keywords, body, analysis=None):
    return dict(id='on-live-'+slug, title=title, keywords=keywords, body=body,
                locators={'MasterLive'+table: locator}, region='all', analysis=analysis)


def window(pair):
    early, late = pair
    return f'±{early}' if early == late else f'前{early}/后{late}'


def tables(data):
    if (data['timing'].keys() != NOTES.keys() or data['parameters'].keys() != GRADES.keys()
            or data['judgements'] != GRADES or set(data['combo']) != {'0', '1'}):
        raise ValueError('Review new note or judgement types')
    for key, (name, keywords) in NOTES.items():
        rows = data['timing'][key]
        if rows.keys() - GRADES.keys() - {'8'}:
            raise ValueError('Review unrecognized timing grade')
        lines = ['辅助0–5级依次列出，单值六级相同。单位 ms，前/后为早/晚。']
        for grade, label in GRADES.items():
            if grade in rows:
                values = [window(pair) for pair in rows[grade]]
                if len(values) != 6:
                    raise ValueError('Missing assist level')
                if len(set(values)) == 1:
                    text = values[0] + ' ms'
                elif all(early == 0 for early, late in rows[grade]):
                    text = '前均0，后' + '、'.join(str(late) for early, late in rows[grade])
                else:
                    text = '、'.join(values)
                scope = '（仅激奏 JUST 区间基础窗）' if grade == '6' else ''
                lines.append(f'{label}{scope} {text}')
        missing = [label for grade, label in GRADES.items() if grade not in rows]
        if missing:
            lines.append('主表未列' + '、'.join(missing) + '窗口，实际判法未核实。')
        if '8' in rows:
            lines.append('判定8用途未核实。')
        if key == '1':
            keywords = [*keywords, '判定区间', '判定窗口', 'p窗', '判定辅助']
            lines.append(f"辅助0级普通 Tap 的 PERFECT 共宽 {sum(rows['5'][0])} ms。其他音符要另查。")
        lines.append('音符映射参考引擎。边界等号、设备延迟、缺行判法未核实。')
        yield table_article('JudgementTiming', '_noteJudgementType='+key+' × _assistLevel × _noteSimulateJudgement',
                            'timing-'+key, timing_title(name), keywords, '\n'.join(lines), 'timing')

    lines = ['每行依次为判定得分权重、基础 LIFE 扣血量。']
    for key, name in GRADES.items():
        row = data['parameters'][key]
        lines.append(f"{name} {row['scorePercent']}%，扣{row['damage']}。")
    lines.append('JUST 只在对应激奏区间。判定权重不等于整曲得分倍率，实际分数还受音符、技能、连击等影响。')
    yield table_article('JudgementParameter', '_noteSimulateJudgement → _scorePercent, _damage',
                        'grades', '各判定得分与 LIFE 变化', ['掉血', '扣血', '判定分数', '判定倍率'], '\n'.join(lines))

    lines = ['按配队引擎解释主表，达到门槛即累加，不足首档时为零。']
    for kind, title in [('0', '普通连击'), ('1', '激奏连击')]:
        total = 0
        for rate, group in groupby(data['combo'][kind], key=lambda row: row[1]):
            counts = [n for n, _ in group]
            if counts != list(range(total + 10, counts[-1]+1, 10)):
                raise ValueError('Review combo thresholds')
            total = counts[-1]
            lines.append(f'{title} {counts[0]}–{total} 连，每10连加{rate*100:g}个百分点。')
        cap = sum(rate for _, rate in data['combo'][kind])
        lines.append(f'{total} 连及以上累计 +{cap*100:g}%。')
    lines.append('激奏连击因子只在对应机制生效时与通常连击项相乘。区间胜负另看排名条件。')
    yield table_article('ComboScoreBonus', '_comboBonusType 0/1 × _requiredComboCount → _bonusFactor',
                        'combo', 'COMBO 连击加成与分数倍率', ['连击加成', '连击倍率', '多少连', '连击上限'], '\n'.join(lines), 'combo')


def render(article, data):
    region = article['region']
    clients = data['clients']
    versions = {'jp': '日服'+clients['jp'], 'intl': '国际服'+clients['en']}
    servers = ['jp', 'intl'] if region == 'all' else [region]
    sources = []
    for server in servers:
        code = 'jp' if server == 'jp' else 'en'
        for name, locator in article['locators'].items():
            kind = 'official_game_text' if name == 'MasterText' else 'public_masterdata'
            if name in ('MasterLiveJudgementTiming', 'MasterLiveJudgementParameter', 'MasterLiveComboScoreBonus'):
                kind = 'master_data'
                locator = f"资源版本 {data['versions'][server]} {locator}"
            uri = f"{data['source']}/{code}/master/{name}.json?v={data['verified'][code]}"
            sources.append(dict(source_id=f'ref-{len(sources)}', accessed_at='2026-12-23',
                                uri=uri, kind=kind, locator=locator))
    if not sources:
        raise ValueError('Missing source')
    if section := article.get('analysis'):
        revision = article.get('analysis_revision', ENGINE_REVISION)
        if not isinstance(revision, str) or len(revision) != 40 or any(c not in '0123456789abcdef' for c in revision):
            raise ValueError('Pin the reviewed analysis to a full commit')
        sources.append(dict(source_id='engine', accessed_at='2026-12-23', kind='reviewed_analysis',
                            uri=f'{ENGINE_NOTE.format(revision=revision)}#{section}', locator=f'配队引擎复算 · {section}，非官方判定说明'))
    scope = '客户端 ' + '、'.join(versions[s] for s in servers) + '。资源版本号与客户端版本号分开。'
    meta = dict(schema='taki-knowledge/1', id=article['id'], title=article['title'],
                keywords=article['keywords'], aliases=[], game=GAME,
                servers=servers,
                applicability=dict(mode='current', game_version=None, valid_from=None, valid_to=None,
                                   server_versions={s: clients['jp' if s == 'jp' else 'en'] for s in servers},
                                   scope_note=scope),
                sources=sources, evidence_type='reviewed_analysis', review_status='draft',
                reviewed_by=None, reviewed_at=None, limitations=['主数据、帮助与引擎解释须分开引用。'])
    refs = ' '.join('[source:'+s['source_id']+']' for s in sources)
    return f"---\n{json.dumps(meta, ensure_ascii=False, indent=2)}\n---\n# {article['title']}\n\n{article['body']}\n{refs}\n"


def drafts():
    data = json.loads((DATA / 'live-tables.json').read_bytes())
    rules = json.loads((DATA / 'live-rules.json').read_bytes())
    if rules['verified'] != data['verified']:
        raise ValueError('Review game help and settings against the new snapshot')
    for article in [*tables(data), *rules['articles']]:
        yield render(article, data)


def prepare(base, output):
    before = scan_directory(base)
    if before.issues or not eligible(before) or output.resolve().is_relative_to(base.resolve()):
        raise ValueError('Use a complete snapshot and a separate new directory')
    files = dict(before.files)
    ids = {d.id for d in before.documents}
    for text in drafts():
        doc = parse_document(text)
        path = f'advanced/{doc.id}.md'
        if doc.id in ids or path in files:
            raise ValueError('Review existing article '+doc.id)
        ids.add(doc.id)
        files[path] = text
    output.mkdir()
    for name, content in [*files.items(), ('approvals.json', before.manifest_text)]:
        target = output/name
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_text(content, encoding='utf-8', newline='\n')
    after = scan_directory(output)
    if after.issues or before.manifest != after.manifest or eligible(before) != eligible(after):
        raise ValueError('Unexpected authority change or invalid document')
    approval = {a.id:a.confirmation_ref for a in after.manifest.approved}
    items = [dict(id=d.id, file=d.file, content_sha256=d.content_sha256, game=d.game,
                  servers=list(d.servers), applicability=asdict(d.applicability),
                  source_locators=[s.locator for s in d.sources], limitations=list(d.limitations),
                  confirmation_ref=approval.get(d.id), status='confirmed' if d.review_status=='approved' else 'draft')
             for d in after.documents]
    delivery = dict(schema='taki-knowledge-delivery/1', delivery_id='advanced-'+after.fingerprint[:16],
                    prepared_by='Taki', items=items, missing_materials=['客户端边界等号与输入延迟未核实'])
    validate_delivery(after, delivery)
    delta = changes(dict(before.files), dict(after.files))
    if delta['removed'] or delta['modified'] or delta['total_changes'] != len(files)-len(before.files):
        raise ValueError('Unexpected snapshot delta')
    print(json.dumps(dict(base=before.fingerprint, candidate=after.fingerprint, added=delta['added'],
                          delivery=delivery), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    prepare(args.base, args.output)
