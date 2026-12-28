"""Run an entire synthetic event on the real five-minute sampler, offline."""
from argparse import ArgumentParser
from bisect import bisect_left
import json
from math import cos, pi
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from contextlib import nullcontext
import time
from ournotes_bot.commands import resolve_command
from ournotes_bot.sources.haneoka.event_cutoffs import decode_event
from PIL import Image

from ournotes_bot.application.point_sampling import PointSampler
from ournotes_bot.domain.point_forecasting import HOUR
from ournotes_bot.query.ranking_positions import PT_POSITIONS
from ournotes_bot.rendering.cutoff_html import cutoff_sheets
from ournotes_bot.rendering.ranking_layout import render_sheet
from ournotes_bot.sources.haneoka.public_queries import PublicQueries
from ournotes_bot.sources.point_experiment import PointExperiment

START = 1798524000000
END = START + 216*3600000 - 1000


def sizes(path):
    with Image.open(path) as image:
        image.resize((360, round(image.height*360/image.width)), Image.Resampling.LANCZOS).save(path.with_name(path.stem+'-360.png'))
        image.thumbnail((240, 320), Image.Resampling.LANCZOS)
        image.save(path.with_name(path.stem+'-thumb.png'))

class Simulation:
    source = 'haneoka'
    history = None
    foreground = staticmethod(nullcontext)
    monotonic = staticmethod(time.monotonic)

    def event(self, region, deadline):
        assert region == 'jp'
        return self.current

    def deadline(self):
        return time.monotonic()+15

    def __init__(self, path):
        self.calls = []
        self.event_cutoffs = self
        self.current = decode_event(dict(
            id='9001', startAtMs=START, endAtMs=END, status='nowOn', title='新春挑战演出',
            pointRankingEnabled=True, pointRankingStatus='collecting',
            totalRankingEnabled=False, challenges=[]), 'jp', 'official')
        self.now = START
        self.scores = [0.0]*len(PT_POSITIONS)
        self.public_queries = PublicQueries(fetch=self.fetch, clock=self.clock)
        self.point_experiment = PointExperiment(path, clock=self.clock)

    def clock(self):
        return (self.now+2000)/1000

    def advance(self, at):
        hour = (at-START)/HOUR
        left = (END-at)/HOUR
        duration = (at-self.now)/HOUR
        # Different day/night rhythms, slow changes of pace and last-day pushes.
        for i, _ in enumerate(PT_POSITIONS):
            rhythm = 1 + (i%3)*0.24*cos(2*pi*(hour-6)/24)
            rise = 1 + (i%4)*0.10*hour/216
            rush = 1 + (i%5)*0.35*max(0, 1-left/18)**2
            self.scores[i] += 44000*0.72**i*duration*rhythm*rise*rush
        self.now = at
        assert self.scores == sorted(self.scores, reverse=True)

    def fetch(self, url, limit, timeout):
        u = urlsplit(url)
        assert u.path == '/api/v1/game/records/jp/events/9001/points/ranking'
        first = int(parse_qs(u.query)['start'][0])
        self.calls.append(first)
        rows = []
        for p in range(first, first+100):
            i = bisect_left(PT_POSITIONS, p)
            rows.append(dict(rank=p, point=round(self.scores[i]), profileId=str(900000000+p), name=f'玩家{p}'))
        data = dict(region='jp', eventId='9001', start=first, end=first+99,
                    provider='official', stale=False, serverTimeMs=self.now+1000,
                    observedAtMs=self.now, fetchedAtMs=self.now+1000, rows=rows)
        return 200, json.dumps(data).encode(), {}


def simulate(out):
    out.mkdir(parents=True, exist_ok=True)
    path = out/'synthetic.sqlite3'
    if path.exists():
        raise FileExistsError('请使用新的模拟目录，保留原始预测记录')
    repo = Simulation(path)
    worker = PointSampler(repo, repo.point_experiment)
    step = worker.interval*1000
    ticks = 0
    for at in range(START, END, step):
        repo.advance(at)
        previous = len(repo.calls)
        result = worker.sample_points()
        assert result['written'] == (0 if ticks % 3 else 8) and len(repo.calls)-previous == 4, result
        ticks += 1
        if (at-START) % (24*HOUR) == 0:
            print('hours', (at-START)//HOUR, 'ticks', ticks, flush=True)
        if at == START+210*HOUR:
            for key, command in (('overview', '/查榜线'), ('trend', '/查榜线 PT 单档 5000')):
                answer = resolve_command(command, repo).cutoff
                assert all(line.forecast and line.model for line in answer.point_board.lines)
                sheet, = cutoff_sheets(answer, assets={}, load=lambda *a: None, server_label='日服')
                image = out/f'{key}.jpg'
                image.write_bytes(render_sheet(sheet))
                sizes(image)
                print(key, [(line.position, line.model, line.forecast) for line in answer.point_board.lines])
    repo.advance(END)
    assert worker.sample_points()['code'] == 'empty'
    data = dict(kind='synthetic', server='jp', event_id='9001', start_ms=START, end_ms=END,
                final={str(p): round(s) for p, s in zip(PT_POSITIONS, repo.scores)})
    (out/'final.json').write_text(json.dumps(data, indent=2), encoding='utf8')
    print(ticks, 'ticks,', 8*(ticks//3), 'observations')


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('out', type=Path)
    simulate(parser.parse_args().out)
