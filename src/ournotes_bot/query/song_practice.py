"""Read a bounded, edition-specific public practice index. Never load scores here."""
from __future__ import annotations

import hashlib
import json
import re

from ..config import runtime_data_dir
from ..data import DataError
from ..domain.meta_query import DIFFICULTIES, MetaError
from ..domain.practice_runs import RULE, Run

MAX_BYTES = 2_000_000


def index_path(server, release, source, difficulty):
    key = json.dumps([RULE, server, release, source, difficulty]).encode()
    return runtime_data_dir() / "song-practice" / (hashlib.sha256(key).hexdigest() + ".json")


def encode(rows):
    return json.dumps(rows, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def read_index(path):
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return {}
        doc = json.loads(raw)
        rows = doc["rows"]
        if not isinstance(rows, dict) or hashlib.sha256(path.stem.encode() + encode(rows)).hexdigest() != doc["sha256"]:
            return {}
        for key, row in rows.items():
            if (not key.isdecimal() or not re.fullmatch('[a-f0-9]{64}', row["sha256"])
                    or any(type(row[k]) is not int or row[k] <= 0 for k in ("score", "level", "notes"))
                    or not isinstance(row["runs"], list) or len(row["runs"]) > 2
                    or any(not Run(**r).valid() for r in row["runs"])):
                return {}
        return rows
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return {}


def _describe(run, song, level, difficulty):
    gap = str(run.shortest) if run.shortest == run.longest else f'{run.shortest}～{run.longest}'
    target = '练快速回弹' if run.kind == '短纵' else '练连续稳拍'
    if run.mixed:
        target += '，同拍还有其他判定'
    return (f'{run.kind}《{song.title}》{difficulty} {level}，'
            f'{run.start/1000:.3f}～{run.end/1000:.3f} 秒，'
            f'左起第 {run.left+1}～{run.right} 格连点 {run.count} 下，间隔 {gap} 毫秒。{target}。')


def practice_answer(question: str, repository, *, server: str, difficulty: str,
                    low: int, high: int, band_ids: tuple[int, ...], stats=None) -> str:
    if stats is None:
        stats = {}
    stats.pop('release', None)
    stats.update(visible_count=0, matched_count=0, analyzed_count=0, displayed_count=0)
    if server not in ('jp', 'intl') or difficulty.lower() not in DIFFICULTIES or not 1 <= low <= high <= 40:
        stats['status'] = 'invalid_argument'
        return '请确认区服、难度和等级范围。'
    question = question.translate(str.maketrans('長縱連', '长纵连'))
    if not any(word in question for word in ('短纵', '长纵', '纵连')):
        stats['status'] = 'invalid_argument'
        return '目前只核对了短纵、长纵，其他专项还缺少片段验证。'
    try:
        snapshot = repository.song_metrics.current(server)
    except (MetaError, DataError, OSError) as exc:
        stats['status'] = exc.status if isinstance(exc, MetaError) else 'source_unavailable'
        return '当前公开曲库版本未核实，暂时无法推荐纵连片段。'
    source = snapshot.source
    if source.server != server:
        stats['status'] = 'source_incomplete'
        return '谱面区服不符，暂时无法推荐。'
    stats.update(visible_count=len(snapshot.songs), release=source.release_id)
    difficulty = difficulty.upper()
    rows = read_index(index_path(server, source.release_id, source.source_id, difficulty))
    index = DIFFICULTIES.index(difficulty.lower())
    kinds = [k for k in ('短纵', '长纵') if k in question]
    kinds = kinds or ['短纵', '长纵']
    choices = {k: [] for k in kinds}
    total = checked = unknown = 0
    for song in snapshot.songs:
        if band_ids and not set(band_ids).intersection(song.band_ids or ()):
            continue
        chart = dict(song.charts[index])
        level = chart.get('play_level', chart.get('level'))
        if level is None:
            unknown += 1
            continue
        if not low <= level <= high:
            continue
        total += 1
        row = rows.get(song.song_id)
        if not row or row['level'] != level or row['notes'] != chart.get('notes'):
            continue
        checked += 1
        for data in row['runs']:
            run = Run(**data)
            if run.kind in choices:
                choices[run.kind].append((run.rank, song.song_id, _describe(run, song, level, difficulty)))
    region = '日服' if server == 'jp' else '国际服'
    summary = f'{region} {difficulty} {low}～{high} 级，已核对 {checked}/{total} 张谱面。'
    if unknown:
        summary += f'另有 {unknown} 张标级不明。'
    shown = sum(bool(picks) for picks in choices.values())
    status = 'partial' if unknown or checked < total else ('ok' if shown else 'empty')
    stats.update(status=status, matched_count=total, analyzed_count=checked, displayed_count=shown)
    if not checked:
        return summary + ('缺少同版键位证据，暂时无法推荐纵连片段。' if total else '没查到符合条件的谱面。')
    lines = [summary]
    if shown:
        lines.append('按谱面横向 24 格估算，普通点击 2～4 下算短纵，5 下起算长纵。')
    for kind, picks in choices.items():
        lines.append(min(picks)[2] if picks else f'已核对的谱面里暂未确认{kind}片段。')
    lines.append(f'Haneoka · {source.release_id}')
    return '\n'.join(lines)
