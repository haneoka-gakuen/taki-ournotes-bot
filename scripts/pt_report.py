"""Compare the PT log with an independently supplied, confirmed final ranking."""
from argparse import ArgumentParser
import json
from pathlib import Path
from statistics import mean
import time
from types import SimpleNamespace

from ournotes_bot.domain.point_forecasting import MODELS, VERSION
from ournotes_bot.query.ranking_positions import PT_POSITIONS
from ournotes_bot.sources.point_experiment import PointExperiment

HORIZONS = (72, 24, 6, 1)
COLUMNS = (*MODELS, '自动')


def report(store, data):
    event = SimpleNamespace(**data)
    if event.kind not in ('synthetic', 'verified_final'):
        raise ValueError('请先核对终榜')
    if event.kind == 'verified_final' and time.time()*1000 < event.end_ms:
        raise ValueError('活动尚未结束')
    final = event.final
    if (not isinstance(final, dict) or set(final)-set(map(str, PT_POSITIONS))
            or any(type(s) is not int or s < 0 for s in final.values())):
        raise ValueError('档位或终榜 PT 无效')
    scores = [final[str(p)] for p in PT_POSITIONS if str(p) in final]
    if scores != sorted(scores, reverse=True):
        raise ValueError('终榜档位顺序异常')
    rows = []
    for h, p, at, issued, values, choice in store.checkpoints(event, PT_POSITIONS, HORIZONS):
        actual = final.get(str(p))
        if actual and set(values) == set(MODELS):
            rows.append((h, p, actual, choice, dict(values, 自动=values[choice])))
    title = '整期模拟　合成数据' if event.kind == 'synthetic' else '实测　人工核实终榜'
    lines = [f'# PT 预测对照　{title}', '',
             f'{event.server.upper()} #{event.event_id}　{VERSION}　有效对照 {len(rows)} / {len(PT_POSITIONS)*len(HORIZONS)}', '',
             'A 近一天均速　B 中段回归　C 同时段增量　D 同时段加近期变速', '',
             '## 平均绝对百分比误差', '',
             '每个档位和时间点权重相同，越小越准。自动列使用当时选中的算法。', '',
             '| 距截止 | 样本 | A | B | C | D | 自动 |', '|---|---:|---:|---:|---:|---:|---:|']
    for hours in (*HORIZONS, None):
        group = [r for r in rows if hours is None or r[0] == hours]
        label = f'{hours} 小时' if hours else '合计'
        metrics = [mean(abs(values[m]-actual)/actual for _, _, actual, _, values in group)
                   for m in COLUMNS] if group else []
        cells = [f'{v:.3%}' for v in metrics] if metrics else ['—']*len(COLUMNS)
        lines.append(f'| {label} | {len(group)} | ' + ' | '.join(cells)+' |')
    lines.extend(['', '只取检查点之前已生成、且观测距检查点不超过 15 分钟的最后一份完整预测。'
                  '缺少终榜、终榜为零或四种算法未齐的样本不计入比较。', '',
                  '## 各档终榜预测（PT）', '',
                  '| 剩余 | 档位 | 终榜 | A | B | C | D | 选用 | 自动偏差 |',
                  '|---:|---:|---:|---:|---:|---:|---:|---|---:|'])
    for hours, position, actual, model, values in rows:
        estimates = ' | '.join(f'{values[m]:,}' for m in MODELS)
        lines.append(f'| {hours}h | T{position} | {actual:,} | {estimates} | {model} | '
                     f'{values[model]-actual:+,} |')
    return '\n'.join(lines)+'\n'


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('db', type=Path)
    parser.add_argument('final', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.resolve() in (args.db.resolve(), args.final.resolve()):
        parser.error('报告路径不能覆盖输入数据')
    text = report(PointExperiment(args.db), json.loads(args.final.read_text(encoding='utf-8-sig')))
    args.output.write_text(text, encoding='utf-8')
    print(text.split('## 各档')[0])
