import { describe, expect, it } from "vitest";
import {
  activeDag,
  boardTies,
  dagTurn,
  turnDags,
  nameLines,
  nameOf,
  obstacles,
  over,
  touches,
  TURN,
  type Pivot,
} from "./dagTies";
import { held } from "../tests/ledgerOf";
import { build, sample, type Curve, type Scene } from "./scene";
import { fitLevel } from "./zoom";
import { merge, Moves, PULSE, TRAVEL, type Move } from "./sky";
import { laidOut } from "../tests/sceneFixtures";
import { pivotTip, tieStatus, tieTip } from "./dagTieTips";
import type { Cue, Dag, Snapshot } from "../api";
import { LIFECYCLE_ROLES } from "../tests/lifecycleRoles";

// The live Board of 2026-10-07 (doc-111, D7b): ten states, the writers and cues of its tied DAGs, and DAGs that only launch or have no tie.
const STATES = [
  "new",
  "ready",
  "blocked",
  "waiting",
  "in_progress",
  "review",
  "needs_attention",
  "done",
  "completed",
  "archived",
];
const TRANSITIONS: [string, string, string][] = [
  ["new", "in_progress", "CREATE_IN_PROGRESS"],
  ["ready", "in_progress", "CLAIM"],
  ["ready", "waiting", "WAIT_ON_DEPS"],
  ["in_progress", "waiting", "DEFER"],
  ["waiting", "waiting", "DEP_RESOLVED"],
  ["waiting", "ready", "DEPS_DONE"],
  ["in_progress", "review", "CRITERIA_MET"],
  ["review", "done", "MERGED"],
  ["done", "completed", "SWEEP"],
  ["needs_attention", "ready", "RETRY"],
  ["ready", "archived", "ARCHIVE"],
];
const WRITES: Record<string, string[]> = {
  "temporal/board-scheduler": ["CREATE_IN_PROGRESS", "CLAIM", "WAIT_ON_DEPS", "DEFER"],
  "temporal/board-dependency-reconciliation": ["DEP_RESOLVED", "DEPS_DONE", "CRITERIA_MET"],
  "temporal/main-follow": ["MERGED"],
  "temporal/backlog-sweep": ["SWEEP"],
};
const CUES: Cue[] = [
  { dag: "temporal/apply-on-merge", event: "MERGED", on: "each merge", resolves: "forced", state: "done" },
  { dag: "temporal/healthcheck", event: "MERGED", on: "each merge", resolves: "next", state: "done" },
];
const LAUNCH_ONLY = ["temporal/nightly-audit", "temporal/weekly-code-audit"],
  UNTIED = ["temporal/orphan-report"];

const dag = (name: string, status: Dag["status"] = "succeeded"): Dag => ({
  name,
  status,
  runId: "r",
  startedOn: "",
  finishedOn: "",
  schedule: [],
  rerun: null,
  startUrl: "",
  steps: [],
});
const machine = held({
  states: STATES.map((id, i) => ({
    id,
    name: id,
    initial: i === 0,
    final: ["done", "completed", "archived"].includes(id),
  })),
  transitions: TRANSITIONS.map(([source, target, event]) => ({ source, target, event })),
  mainLine: ["new", "ready", "in_progress", "review", "done"],
  writers: Object.fromEntries(
    Object.entries(WRITES).flatMap(([d, evs]) =>
      evs.map((e): [string, { actor: string; trigger: string }[]] => [e, [{ actor: d, trigger: "temporal" }]]),
    ),
  ),
  launches: Object.fromEntries(
    ["temporal/board-scheduler", ...LAUNCH_ONLY].map((d) => [d, { skill: "delivering", machine: null }]),
  ),
  dagActors: Object.keys(WRITES),
});
/** A machine the Board's DAGs launch: `writer` writes its events itself, as dependency-update-investigation does. */
const launched = (writer: string) =>
  held({
    states: [
      { id: "open", name: "open", initial: true, final: false },
      { id: "closed", name: "closed", initial: false, final: true },
    ],
    transitions: [{ source: "open", target: "closed", event: "CLOSE" }],
    mainLine: ["open", "closed"],
    writers: { CLOSE: [{ actor: writer, trigger: "temporal" }] },
  });
const liveSky = (status: Record<string, Dag["status"]> = {}, sub: Record<string, string> = {}, tiers?: string[][]) => {
  const names = [...Object.keys(WRITES), ...CUES.map((c) => c.dag), ...LAUNCH_ONLY, ...UNTIED];
  const snap: Snapshot = {
    graphs: ["board"],
    flows: [
      {
        name: "board",
        agents: [],
        machine: {
          ...machine,
          tiers,
          launches: {
            ...machine.launches,
            ...Object.fromEntries(Object.keys(sub).map((d) => [d, { skill: "investigating", machine: sub[d] }])),
          },
        },
      },
      ...new Set(Object.values(sub)),
    ].map((f) =>
      typeof f === "string"
        ? { name: f, agents: [], machine: launched(Object.keys(sub).find((d) => sub[d] === f)!) }
        : f,
    ),
    dags: names.map((n) => dag(n, status[n])),
    domains: [],
    cues: CUES,
    roles: LIFECYCLE_ROLES,
    settled: {},
    error: null,
    now: 1000,
  };
  const S = merge(laidOut(snap)),
    moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W: 1920, H: 1080, T: 1000 };
};
/** World units a screen pixel at the Board's fit, as the renderer reads it. */
const unitOf = (sc: Scene) => 1 / fitLevel(sc, 1920, 1080).k;

describe("the tied DAGs of the Board level", () => {
  const ctx = liveSky(),
    sc = build(ctx, { kind: "board" }),
    ties = boardTies(sc, ctx.S, unitOf(sc));
  const pivotOf = (state: string) => ties.pivots.find((h) => h.state === state);

  it("puts each DAG in the hangar of the state most of its ties act on", () => {
    // board-scheduler writes from new (1), ready (2) and in_progress (1); reconciliation's four ties each act on another state, so the first wins
    expect(pivotOf("ready")?.orbs.map((o) => o.dag)).toEqual(["temporal/board-scheduler"]);
    expect(pivotOf("waiting")?.orbs.map((o) => o.dag)).toEqual(["temporal/board-dependency-reconciliation"]);
    expect(pivotOf("review")?.orbs.map((o) => o.dag)).toEqual(["temporal/main-follow"]);
    // a cue belongs to the state its event lands in, beside the DAG that writes that state's transition
    expect(
      pivotOf("done")
        ?.orbs.map((o) => o.dag)
        .sort(),
    ).toEqual(["temporal/apply-on-merge", "temporal/backlog-sweep", "temporal/healthcheck"]);
    expect(ties.pivots).toHaveLength(4);
  });

  it("draws an orbiter for every DAG that writes or is cued, each hangar with its name and room to hover it", () => {
    expect(ties.pivots.flatMap((h) => h.orbs.map((o) => o.dag)).sort()).toEqual(
      [...Object.keys(WRITES), ...CUES.map((c) => c.dag)].sort(),
    );
    expect(ties.pivots.map((h) => [h.state, nameOf(h.orbs)]).sort()).toEqual([
      ["done", "3 DAGs"],
      ["ready", "board-scheduler"],
      ["review", "main-follow"],
      ["waiting", "board-dependency-reconciliation"],
    ]);
    for (const {
      box: [x0, y0, x1, y1],
    } of ties.pivots)
      expect([x1 > x0, y1 > y0]).toEqual([true, true]);
  });

  it("draws the Board link of a tied DAG the jobs list leaves out for having no run in the last 24 hours", () => {
    const quiet = { ...ctx.S.dagBy["temporal/main-follow"], finishedOn: "2026-10-01T00:00:00Z" };
    const S = merge(
      laidOut({
        graphs: ["board"],
        flows: [{ name: "board", agents: [], machine }],
        dags: [],
        tied: [quiet],
        domains: [],
        cues: [],
        roles: LIFECYCLE_ROLES,
        settled: {},
        error: null,
        now: 1000,
      }),
    );
    const scene = build({ ...ctx, S }, { kind: "board" });
    const drawn = boardTies(scene, S, unitOf(scene)).pivots.flatMap((h) =>
      h.orbs.map((o) => [o.dag, h.state, o.primary?.event]),
    );
    expect(drawn).toEqual([["temporal/main-follow", "review", "MERGED"]]);
  });

  it("names each DAG's status in its orbiter's hover card and its hangar's", () => {
    const busy = liveSky({ "temporal/main-follow": "running", "temporal/healthcheck": "failed" }),
      says = { sky: busy.S, stateName: (id: string) => id };
    const { pivots } = boardTies(build(busy, { kind: "board" }), busy.S, unitOf(sc));

    for (const h of pivots)
      for (const o of h.orbs) {
        const status = tieStatus(busy.S.dagBy[o.dag]);
        expect(tieTip(o, { ...says, last: () => "" })).toContain(`DAG tied to the Board · ${status}`);
        expect(pivotTip(h, says)).toContain(`· ${status}</span>`);
      }
    expect(new Set(pivots.flatMap((h) => h.orbs.map((o) => tieStatus(busy.S.dagBy[o.dag]))))).toEqual(
      new Set(["running", "failed · unresolved", "succeeded"]),
    );
  });

  it("leaves launch-only and untied DAGs out", () => {
    const drawn = ties.pivots.flatMap((h) => h.orbs.map((o) => o.dag));
    for (const d of [...LAUNCH_ONLY, ...UNTIED]) expect(drawn).not.toContain(d);
    expect(new Set(drawn).size).toBe(drawn.length);
  });

  it("docks each orbiter by a transition of its state, on its ring", () => {
    for (const h of ties.pivots)
      for (const o of h.orbs) {
        expect(o.primary?.state).toBe(h.state);
        expect(Math.hypot(o.x - h.c.x, o.y - h.c.y)).toBeCloseTo(h.orbit, 6);
      }
  });
});

describe("the hangar names, placed round the ring", () => {
  const ctx = liveSky(),
    sc = build(ctx, { kind: "board" }),
    u = unitOf(sc);

  for (const ts of [1, 1.25, 1.5]) {
    // the renderer draws every name at the page's text size times the Board's own type scale
    const ties = boardTies(sc, ctx.S, u, ts * (sc.labelScale ?? 1));

    it(`keep every name box clear of moon labels and other orbiters at ${ts * 100}% text`, () => {
      expect(ties.pivots.length).toBeGreaterThan(0);
      for (const h of ties.pivots) {
        const others = ties.pivots.filter((x) => x !== h);
        // every moon and its label, and the other hangars' name boxes and orbiters. A state's disc (each state's first box) is left out: the
        // Board's fixed footprints reserve no room for a hangar's chain, a gap TASK-3839 accepts, so a hangar beside a tightly packed
        // neighbour may touch it
        const keep = obstacles(sc, others, u).slice(Object.keys(sc.galaxies).length);
        for (const k of keep) expect(over([...h.box, 1], k), `${h.state} at ${ts}`).toBe(0);
      }
    });

    it(`break the ring arc where it would cross the name at ${ts * 100}% text`, () => {
      for (const h of ties.pivots) {
        expect(h.arcs.length).toBeGreaterThan(0);
        for (const [a0, a1] of h.arcs)
          for (let a = a0; a <= a1; a += 0.01) {
            const x = h.c.x + Math.cos(a) * h.orbit,
              y = h.c.y + Math.sin(a) * h.orbit;
            expect(x > h.box[0] && x < h.box[2] && y > h.box[1] && y < h.box[3], `${h.state} arc at ${a}`).toBe(false);
          }
      }
    });
  }
});

describe("the hangar names beside the Board's paths", () => {
  // the Board in the demo's tiers, with the two states of this live Board the demo does not have each in a tier after them
  const tiered = () =>
    liveSky({}, {}, [
      ["new"],
      ["ready", "waiting"],
      ["needs_attention"],
      ["in_progress"],
      ["review"],
      ["done", "archived"],
      ["blocked"],
      ["completed"],
    ]);
  const crossed = (sc: Scene, h: Pivot) =>
    sc.bEdges
      .filter(
        (e) =>
          e.p0 &&
          sample(e as Curve, 200).some((p) => p.x > h.box[0] && p.x < h.box[2] && p.y > h.box[1] && p.y < h.box[3]),
      )
      .map((e) => `${e.source}>${e.target}`);

  it("keep every name off the paths where a side of its DAGs is clear of them", () => {
    // on a 2560x1440 screen each hangar has a spot clear of every path within a quarter turn, at each text size
    const ctx = tiered(),
      sc = build(ctx, { kind: "board" }),
      u = 1 / fitLevel(sc, 2560, 1440).k;
    for (const ts of [1, 1.25, 1.5])
      for (const h of boardTies(sc, ctx.S, u, ts * (sc.labelScale ?? 1)).pivots)
        expect(crossed(sc, h), `${h.state} name at ${ts}`).toEqual([]);
  });

  it("keep every name off every sun and its hub ring", () => {
    // 460x1080 is the map's canvas in a 960 px window; the others are full screens
    const covered: string[] = [];
    for (const [W, H] of [
      [460, 1080],
      [640, 800],
      [1420, 1080],
      [1920, 1080],
      [2560, 1440],
    ])
      for (const [tiers, sky] of [
        ["tiered", tiered()],
        ["plain", liveSky()],
      ] as const) {
        const ctx = { ...sky, W, H },
          sc = build(ctx, { kind: "board" }),
          u = 1 / fitLevel(sc, W, H).k;
        for (const ts of [1, 1.25, 1.5])
          for (const h of boardTies(sc, ctx.S, u, ts * (sc.labelScale ?? 1)).pivots)
            for (const g of Object.values(sc.galaxies)) {
              const [x0, y0, x1, y1] = h.box,
                d = Math.hypot(g.x - Math.max(x0, Math.min(g.x, x1)), g.y - Math.max(y0, Math.min(g.y, y1)));
              if (d < Math.max(g.r, g.edge)) covered.push(`${h.state} name on ${g.id} at ${W}x${H} ${tiers} ${ts}`);
            }
      }
    expect(covered).toEqual([]);
  });

  it("turn a hangar past a quarter turn when every nearer spot for its name is under a path", () => {
    // on a 1920x1080 screen Ready's paths to In Progress run under every spot within a quarter turn of its DAG's transition
    const ctx = tiered(),
      sc = build(ctx, { kind: "board" }),
      u = 1 / fitLevel(sc, 1920, 1080).k;
    for (const ts of [1, 1.25, 1.5])
      for (const h of boardTies(sc, ctx.S, u, ts * (sc.labelScale ?? 1)).pivots)
        expect(crossed(sc, h), `${h.state} name at ${ts}`).toEqual([]);
  });
});

describe("a hangar's name", () => {
  const orbs = (...labels: string[]) => labels.map((label) => ({ label })) as Pivot["orbs"];

  it("is its one DAG's name, or how many DAGs it holds", () => {
    expect(nameOf(orbs("main-follow"))).toBe("main-follow");
    expect(nameOf(orbs("a", "b", "c"))).toBe("3 DAGs");
  });

  it("breaks a lone long name after the hyphen nearest the middle", () => {
    expect(nameLines(orbs("board-scheduler"))).toEqual(["board-", "scheduler"]);
    expect(nameLines(orbs("board-dependency-reconciliation"))).toEqual(["board-dependency-", "reconciliation"]);
  });

  it("keeps a name of 12 characters or fewer, a name with no hyphen and a count whole", () => {
    expect(nameLines(orbs("main-follow"))).toEqual(["main-follow"]);
    expect(nameLines(orbs("graphrefreshing"))).toEqual(["graphrefreshing"]);
    expect(nameLines(orbs("board-scheduler", "main-follow"))).toEqual(["2 DAGs"]);
  });
});

describe("the comet a tied DAG's Board transition runs", () => {
  const ctx = liveSky(),
    sc = build(ctx, { kind: "board" }),
    ties = boardTies(sc, ctx.S, unitOf(sc));
  const merged: Move = { machine: "board", task: "TASK-1", at: 1000, event: "MERGED", from: "review", to: "done" };
  const ran: (dag: string, at: number) => boolean = () => true;
  const dags = (now: number, moves: Move[] = [merged], did: (d: string, at: number) => boolean = ran) =>
    touches(ties, moves, did, now)
      .map((t) => `${t.orbiter.dag}:${t.anchor.kind}`)
      .sort();

  it("draws nothing on a tied transition's line while no Board move plays", () => {
    expect(dags(1001, [])).toEqual([]);
    expect(dags(1001, [{ ...merged, event: "ARCHIVE" }])).toEqual([]);
    expect(dags(1001, [{ ...merged, machine: "in-progress" }])).toEqual([]);
  });

  it("runs the comet for the DAG that wrote the move and the DAGs the event cues", () => {
    expect(dags(1001)).toEqual([
      "temporal/apply-on-merge:cue",
      "temporal/healthcheck:cue",
      "temporal/main-follow:write",
    ]);
  });

  it("leaves a writer that did not run out, and still wakes the cued DAGs", () => {
    expect(dags(1001, [merged], (d) => d !== "temporal/main-follow")).toEqual([
      "temporal/apply-on-merge:cue",
      "temporal/healthcheck:cue",
    ]);
  });

  it("starts at the move and ends once the comet has landed and its ring has faded", () => {
    expect(dags(999.9)).toEqual([]);
    expect(dags(1000 + TRAVEL + PULSE - 0.01)).toHaveLength(3);
    expect(dags(1000 + TRAVEL + PULSE + 0.01)).toEqual([]);
  });

  it("runs along the edge of the transition into its state", () => {
    const [t] = touches(ties, [merged], ran, 1001).filter((x) => x.orbiter.dag === "temporal/main-follow");
    expect(t.anchor.edge).toMatchObject({ source: "review", target: "done" });
    expect(t.u).toBeCloseTo(1 / TRAVEL, 6);
  });
});

describe("the sub-machine a tied DAG writes", () => {
  const ctx = liveSky({}, { "temporal/main-follow": "investigating" }),
    sc = build(ctx, { kind: "board" }),
    ties = boardTies(sc, ctx.S, unitOf(sc));
  const orb = (dag: string) => ties.pivots.flatMap((h) => h.orbs).find((o) => o.dag === dag)!;

  it("anchors a tied DAG that writes its launched machine's events at that machine", () => {
    expect(orb("temporal/main-follow").subs.map((a) => a.flow)).toEqual(["investigating"]);
    for (const a of orb("temporal/main-follow").subs) expect([a.x, a.y].every(Number.isFinite)).toBe(true);
  });

  it("leaves a launcher that does not write the machine's events, and a DAG with no launch, unanchored", () => {
    expect(orb("temporal/board-scheduler").subs).toEqual([]);
    expect(orb("temporal/backlog-sweep").subs).toEqual([]);
  });

  it("keeps the sub-machine writer's Board ties and hangar as they were", () => {
    expect(orb("temporal/main-follow").primary?.event).toBe("MERGED");
    expect(ties.pivots).toHaveLength(4);
  });
});

describe("each Board DAG's turn on the map", () => {
  const dags = ["a", "b", "c"];
  it("rotates every 12 s over every DAG, round and round", () => {
    expect(TURN).toBe(12);
    const at = (t: number) => dagTurn(dags, t)!.dag;
    expect([0, 6, 12, 18, 24, 30, 36, 42, 71].map(at)).toEqual(["a", "a", "b", "b", "c", "c", "a", "a", "c"]);
    expect(dagTurn([], 5)).toBeNull();
  });
  it("fades a DAG in and out at its window's edges and holds it between", () => {
    const alpha = (t: number) => dagTurn(dags, t)!.alpha;
    expect(alpha(12)).toBe(0);
    expect(alpha(12.3)).toBeCloseTo(0.5);
    expect(alpha(18)).toBe(1);
    expect(alpha(23.7)).toBeCloseTo(0.5);
    expect(alpha(24)).toBe(0);
  });
  it("gives every idle hangar DAG a window and leaves an active one out, which shows out of turn", () => {
    const ctx = liveSky({ "temporal/main-follow": "running", "temporal/healthcheck": "failed" }),
      sc = build(ctx, { kind: "board" }),
      ties = boardTies(sc, ctx.S, unitOf(sc));
    const list = turnDags(ties, (d) => activeDag(ctx.S.dagBy[d]?.status));
    const hangared = ties.pivots.flatMap((h) => h.orbs.map((o) => o.dag));
    expect(list).toEqual(hangared.filter((d) => d !== "temporal/main-follow" && d !== "temporal/healthcheck"));
    expect(new Set(list.map((_, i) => dagTurn(list, i * TURN)!.dag))).toEqual(new Set(list));
  });
});
