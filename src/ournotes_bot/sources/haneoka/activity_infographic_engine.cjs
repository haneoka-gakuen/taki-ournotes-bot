// Drive the public Haneoka engine with local charts. No network, account API or JS evaluation.
'use strict';

const fs = require('node:fs');

async function main() {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'));
  const binary = fs.readFileSync(process.argv[2]);
  const { instance: { exports: wasm } } = await WebAssembly.instantiate(binary, { env: {
    haneoka_now_ms: () => performance.timeOrigin + performance.now(),
    haneoka_progress: () => {},
  } });

  function call(value) {
    const bytes = Buffer.from(JSON.stringify(value) + '\0');
    const pointer = wasm.haneoka_buffer_alloc(bytes.length);
    new Uint8Array(wasm.memory.buffer, pointer, bytes.length).set(bytes);
    let response;
    try {
      response = wasm.haneoka_context_stream_wasm(pointer);
      const memory = Buffer.from(wasm.memory.buffer);
      const end = memory.indexOf(0, response);
      const result = JSON.parse(memory.toString('utf8', response, end));
      if (result.error) throw new Error(result.error);
      return result;
    } finally {
      if (response) wasm.haneoka_string_free(response);
      wasm.haneoka_buffer_free(pointer, bytes.length);
    }
  }

  const { handle } = call({ op: 'create', data: input.master });
  try {
    const base = {
      members: input.members, snaps: input.snaps, player: input.player, unknownPolicy: 'max', k: 1,
      constraints: { requiredMembers: [], excludedMembers: [], requiredSnaps: [], excludedSnaps: [], bindings: [] },
      timeLimitMs: 40_000,
    };
    // Reuse the first layout only when the engine confirms the same score
    // and skill sequence with every member still paired to the same snapshot.
    const layouts = new Map();
    function layout(hit, chart) {
      const current = { members: hit.members, snaps: hit.snaps };
      const pairs = hit.members.map((member, i) => [member, hit.snaps[i]]);
      const key = JSON.stringify([hit.members[0], pairs.sort()]);
      const first = layouts.get(key);
      if (!first) {
        layouts.set(key, current);
        return current;
      }
      if (first.members.every((m, i) => m === hit.members[i])) return current;
      const team = { ...first, leader: first.members[0] };
      const result = call({ op: 'evaluateAll', handle, charts: [chart], request: {
        ...base, team, songs: [chart.song], challengeEventId: input.eventId, play: {}, event: null,
      } });
      const evaluation = result.evaluations?.[0];
      return evaluation?.score?.max === hit.score.max &&
        JSON.stringify(evaluation.score.bestOrder) === JSON.stringify(hit.score.bestOrder)
        ? first : current;
    }
    const scores = input.charts.map(chart => {
      const goal = { kind: 'score', criterion: 'max', play: {}, challengeEventId: input.eventId, songs: [chart.song] };
      const response = call({ op: 'run', handle, charts: [chart], request: { ...base, goal } });
      if (response.unknownCards?.length) throw new Error('unknown cards in engine input');
      const row = response.results?.[0];
      const hit = response.overall?.[0] ?? row?.hits?.[0];
      if (response.results?.length !== 1 || typeof row?.proven !== 'boolean' ||
          [row.song, hit?.song].some(song => song?.songId !== chart.song.songId || song.difficulty !== chart.song.difficulty) ||
          !Array.isArray(hit.score?.orders) || hit.score.orders.length !== 120 ||
          !hit.score.orders.every(Number.isSafeInteger) || Math.max(...hit.score.orders) !== hit.score.max) {
        throw new Error('inconsistent activity score result');
      }
      return { songId: hit.song.songId, score: hit.score.max, order: hit.score.bestOrder,
        ...layout(hit, chart), proven: row.proven };
    });
    process.stdout.write(JSON.stringify(scores));
  } finally {
    call({ op: 'dispose', handle });
  }
}

main().catch(error => {
  process.stderr.write(error.message + '\n');
  process.exitCode = 1;
});
