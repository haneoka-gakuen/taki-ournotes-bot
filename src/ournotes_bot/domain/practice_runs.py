"""Conservative same-position tap runs on the 24-unit SS playfield."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass

RULE = "tap-v2"
MIN_MS, MAX_MS = 70, 200


@dataclass(frozen=True)
class Run:
    start: int
    end: int
    count: int
    left: int
    right: int
    shortest: int
    longest: int
    mixed: bool

    @property
    def kind(self):
        return '短纵' if self.count < 5 else '长纵'

    @property
    def rank(self):
        return (self.mixed, -self.count, self.longest, self.start)

    def valid(self):
        return (type(self.mixed) is bool and
                all(type(v) is int for k, v in vars(self).items() if k != 'mixed') and
                0 <= self.start < self.end <= 3_600_000 and 2 <= self.count <= 20_000 and
                0 <= self.left < self.right <= 24 and
                MIN_MS <= self.shortest <= self.longest <= MAX_MS and
                self.longest - self.shortest <= max(3, self.shortest // 10) and
                self.shortest * (self.count - 1) <= self.end - self.start <= self.longest * (self.count - 1))


def tap_runs(events):
    """Intersect every hit in a run, ignoring chord multiplicity at a single time.

    Only ordinary taps count. Other operations overlapping a lane interrupt that
    lane. Reject intervening operations and flag simultaneous notes.
    """
    lanes = [{} for _ in range(24)]
    times = []
    for ms, op, left, width in sorted(events):
        if op in (21, 63):
            # Curve control points can legitimately leave the playfield.
            times.append(ms)
            continue
        if op in (20, 22) and width > 0:
            # Some hold endpoints extend past an edge (e.g. -1..5). Only
            # interrupt the intersecting lanes. Never count a hold as a tap.
            right = min(24, left + width)
            left = max(0, left)
            width = right - left
        if not (0 <= ms <= 3_600_000 and 0 <= left < left + width <= 24):
            raise ValueError('Invalid judgment geometry')
        times.append(ms)
        for lane in lanes[left:left + width]:
            lane[ms] = (ms, left, left + width) if op == 1 and ms not in lane else None

    distinct = sorted(set(times))
    found = set()

    def finish(seq):
        if len(seq) < 2:
            return
        start, end = seq[0][0], seq[-1][0]
        gaps = [b[0] - a[0] for a, b in zip(seq, seq[1:])]
        left, right = max(a for _, a, _ in seq), min(b for _, _, b in seq)
        # Edge-only overlaps in alternating or drifting chords are ambiguous.
        if 3 * (right - left) < 2 * max(b - a for _, a, b in seq):
            return
        if bisect_right(distinct, end) - bisect_left(distinct, start) != len(seq):
            return
        extra = bisect_right(times, end) - bisect_left(times, start) > len(seq)
        run = Run(start, end, len(seq), left, right, min(gaps), max(gaps), extra)
        if run.valid():
            found.add(run)

    for lane in lanes:
        seq = []
        for hit in lane.values():
            if hit is None or (seq and hit[0] - seq[-1][0] > MAX_MS):
                finish(seq)
                seq = []
            if hit is not None:
                seq.append(hit)
        finish(seq)

    # A changing width can create shorter subruns on outer lanes.
    longest = {}
    for run in sorted(found, key=lambda r: (r.start, -r.end, r.left, r.right)):
        if any(longest.get(i, -1) >= run.end for i in range(run.left, run.right)):
            continue
        yield run
        for i in range(run.left, run.right):
            longest[i] = max(run.end, longest.get(i, -1))
