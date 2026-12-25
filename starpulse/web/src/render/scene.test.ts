import { describe, expect, it } from "vitest";
import {
  build,
  SUN_R,
  counted,
  tally,
  curveDist,
  nearestWithin,
  rings,
  stateR,
  terminal,
  type Curve,
  type MState,
  type Pt,
  type Scene,
} from "./scene";
import { boardTies, nameOf } from "./dagTies";
import { pivotTip } from "./dagTieTips";
import { fitLevel } from "./zoom";
import type { Level } from "./levels";
import { merge, Moves } from "./sky";
import { emptyNote } from "../features/level/machineRows";
import type { Cue, Roles, Snapshot } from "../api";
import { dag, machine, laidOut, layoutOf, savedBoardSky } from "../tests/sceneFixtures";
import { RENAMED_ROLES } from "../features/kanban/rolesFixtures";
import { LIFECYCLE_ROLES } from "../tests/lifecycleRoles";

const sky = () => {
  const snap: Snapshot = {
    graphs: ["board", "in-progress", "triaging-cr-reviews", "runs"],
    flows: [
      {
        name: "board",
        agents: [{ id: "PROJ-1", title: "t", state: "ready", model: "", labels: [] }],
        machine: machine(["ready", "in_progress", "review"], {
          transitions: [
            { source: "ready", target: "in_progress", event: "CLAIM" },
            { source: "in_progress", target: "review", event: "REVIEW" },
          ],
          submachines: [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }],
          writers: { CLAIM: [{ actor: "board-scheduler", trigger: "temporal" }] },
        }),
      },
      {
        name: "in-progress",
        agents: [],
        machine: machine(["worktree_ready", "pr_opened"], {
          transitions: [{ source: "worktree_ready", target: "pr_opened", event: "PR_OPENED" }],
          submachines: [
            {
              state: "pr_opened",
              machine: "triaging-cr-reviews",
              exits: {},
              parent: "in-progress",
              when: "a PR is open",
            },
          ],
        }),
      },
      { name: "triaging-cr-reviews", agents: [], machine: machine(["fetch", "reply"]) },
    ],
    dags: [
      dag("board-scheduler", [["claim", []]]),
      dag("worktree-reap", [
        ["list", []],
        ["reap", ["list"]],
      ]),
    ],
    domains: [{ name: "Board", dags: [{ name: "board-scheduler" }, { name: "worktree-reap" }] }],
    settled: {},
    error: null,
    now: 1000,
  };
  const S = merge(laidOut(snap)),
    moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W: 1670, H: 1080, T: 1000 };
};

describe("a terminal state", () => {
  const state = (id: string, final: boolean, flow?: string) => ({ id, final, flow });
  it("is a final state of the Board, where a task's lifecycle ends, and nothing else", () => {
    expect(terminal(state("completed", true))).toBe(true);
    expect(terminal(state("archived", true))).toBe(true);
    // Done is not final: the sweep moves its tasks on to Completed
    expect(terminal(state("done", false))).toBe(false);
    expect(terminal(state("review", false))).toBe(false);
  });
  it("is never a nested machine's final state, which hands its task back to the lifecycle", () => {
    expect(terminal(state("review_recorded", true, "in-progress"))).toBe(false);
    expect(terminal(state("needs_attention", true, "in-progress"))).toBe(false);
  });
});

describe("a machine's final state", () => {
  const st = (final: boolean): MState => ({
    id: "s",
    name: "S",
    final,
    initial: false,
    machine: "f",
    n: 4,
    color: "#fff",
    loops: [],
    x: 0,
    y: 0,
  });
  it("is the size of any other state with as many tasks", () => {
    expect(stateR(st(true))).toBe(stateR(st(false)));
  });
  it("grows with its tasks up to a fixed maximum, so a state with thousands of tasks still fits its level", () => {
    const at = (n: number, final: boolean) => stateR({ ...st(final), n });
    for (const final of [false, true]) {
      expect(at(0, final)).toBeLessThan(at(25, final));
      expect(at(10_000, final)).toBe(at(1_000_000, final));
    }
  });
});

describe("the orbit rings", () => {
  it("adds a ring further out once the last one is full", () => {
    expect(rings(20, 40, 11, 12).radii).toEqual([40]);
    expect(rings(30, 40, 11, 12).radii).toEqual([40, 52]);
  });
});

const boardSky = ({
  writes = {},
  cues = [],
  launches = [],
  free = {},
}: { writes?: Record<string, string[]>; cues?: Cue[]; launches?: string[]; free?: Record<string, string[]> } = {}) => {
  const writers: Record<string, { actor: string; trigger: string }[]> = {};
  for (const [name, events] of Object.entries(writes))
    for (const e of events) (writers[e] ||= []).push({ actor: name, trigger: "temporal" });
  const tied = [...new Set([...Object.keys(writes), ...cues.map((c) => c.dag), ...launches])],
    loose = Object.values(free).flat();
  const snap: Snapshot = {
    graphs: ["board", "in-progress", "runs"],
    flows: [
      {
        name: "board",
        agents: [],
        machine: machine(["new", "ready", "in_progress", "review", "done"], {
          transitions: [
            { source: "ready", target: "in_progress", event: "CLAIM" },
            { source: "in_progress", target: "review", event: "REVIEW" },
            { source: "review", target: "done", event: "MERGED" },
            { source: "in_progress", target: "in_progress", event: "STAY" },
          ],
          submachines: [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }],
          launches: Object.fromEntries(launches.map((d) => [d, { skill: "delivering", machine: "in-progress" }])),
          writers,
          dagActors: Object.keys(writes),
          mainLine: ["new", "ready", "in_progress", "review", "done"],
        }),
      },
      { name: "in-progress", agents: [], machine: machine(["worktree_ready", "pr_opened"]) },
    ],
    dags: [...tied, ...loose].map((n) => dag(n, [["run", []]])),
    domains: [
      { name: "Board", dags: tied.map((name) => ({ name })) },
      ...Object.entries(free).map(([name, dags]) => ({ name, dags: dags.map((d) => ({ name: d })) })),
    ],
    cues,
    settled: {},
    error: null,
    now: 1000,
  };
  const S = merge(laidOut(snap)),
    moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W: 1920, H: 1080, T: 1000 };
};
/** `sky` with `counts[state]` more Board tasks in each named state. */
const withTasks = (sky: ReturnType<typeof boardSky>, counts: Record<string, number>) => {
  for (const [state, n] of Object.entries(counts))
    for (let i = 0; i < n; i++)
      sky.S.flows.board.agents.push({ id: `${state}-${i}`, title: "t", state, model: "", labels: [] });
  return sky;
};
const cue = (dagName: string, event: string, state: string): Cue => ({ dag: dagName, event, state, on: "each merge" });
const edgeOf = (scene: Scene, event: string) => scene.bEdges.find((e) => e.event === event)!;

describe("the Board's open suns", () => {
  it("are the lanes the snapshot lists, beside its starting and terminal States", () => {
    const sky = boardSky();
    sky.S.flows.board.machine.states.find((s) => s.id === "done")!.final = true;
    sky.S.roles = { ...sky.S.roles, lanes: ["ready", "done"] };
    const scene = build(sky, { kind: "board" });

    expect(Object.keys(scene.galaxies)).toContain("ready");
    expect(Object.keys(scene.galaxies)).not.toContain("review");
  });
});

describe("a Board sun's colour", () => {
  const colors = (roles: Roles) => {
    const ids = (["initial", "ready", "waiting", "working", "review", "attention", "done", "final"] as const).map(
      (point) => roles[point]!,
    );
    const board = machine(ids);
    for (const st of board.states) {
      st.final = st.id === roles.done || st.id === roles.final;
      // done rests there, so the server types it final
      st.role = st.final
        ? "final"
        : (["initial", "ready", "waiting", "working", "review", "attention"] as const).find(
            (type) => roles[type] === st.id,
          );
    }
    const S = merge(
      laidOut({
        graphs: ["board"],
        flows: [{ name: "board", agents: [], machine: board }],
        dags: [],
        domains: [],
        settled: {},
        error: null,
        now: 1000,
        roles,
      }),
    );
    const scene = build({ S, moves: new Moves(), W: 1920, H: 1080, T: 1000 }, { kind: "board" });
    return ids.map((id) => scene.galaxies[id].color);
  };
  it("comes from the point its state holds, so a renamed board is coloured as the native one is", () => {
    const native = colors(LIFECYCLE_ROLES);

    expect(new Set(native).size).toBe(8);
    expect(colors(RENAMED_ROLES)).toEqual(native);
  });
});

describe("a starting or terminal Board state", () => {
  const today = () => {
    const sky = boardSky();
    sky.S.flows.board.machine.states.find((s) => s.id === "done")!.final = true;
    const dot = (id: string, state: string) => ({ id, title: id, state, model: "", today: true });
    sky.S.today = {
      new: [dot("PROJ-1", "new"), dot("PROJ-2", "new")],
      done: [dot("PROJ-3", "done"), dot("PROJ-4", "done"), dot("PROJ-5", "done")],
    };
    return sky;
  };
  it("counts the day's arrivals on the Board and says so, orbiting those that settled on a terminal state", () => {
    const scene = build(today(), { kind: "board" }),
      on = (id: string) => scene.tasks.filter((k) => k.today && k.host === scene.galaxies[id]).map((k) => k.id);

    expect([scene.galaxies.new.n, scene.galaxies.done.n, scene.galaxies.review.n]).toEqual([2, 3, 0]);
    expect([scene.galaxies.new.today, scene.galaxies.done.today, scene.galaxies.review.today]).toEqual([
      2,
      3,
      undefined,
    ]);
    expect(on("done")).toEqual(["PROJ-3", "PROJ-4", "PROJ-5"]);
  });
  it("orbits no arrival on a starting state, since each is drawn where it is now, yet counts them", () => {
    const sky = today(),
      scene = build(sky, { kind: "board" }),
      sun = build(sky, { kind: "state", id: "new" });

    expect([scene.tasks.filter((k) => k.host === scene.galaxies.new).length, sun.tasks.length]).toEqual([0, 0]);
    expect([sun.sun!.n, sun.sun!.today]).toEqual([2, 2]);
  });
  it("draws no task on a starting state, not even one in its lane, and counts only the day's arrivals; a terminal state keeps its tasks and adds the day's", () => {
    const sky = today();
    sky.S.flows.board.agents.push(
      { id: "PROJ-1", title: "PROJ-1", state: "new", model: "" },
      { id: "PROJ-7", title: "PROJ-7", state: "new", model: "" }, // in the lane, not created today
      { id: "PROJ-6", title: "PROJ-6", state: "done", model: "" },
    );
    const board = build(sky, { kind: "board" }),
      sun = build(sky, { kind: "state", id: "new" });
    const on = (id: string) =>
      board.tasks
        .filter((k) => k.host === board.galaxies[id])
        .map((k) => k.id)
        .sort();

    expect([on("new"), on("done")]).toEqual([[], ["PROJ-3", "PROJ-4", "PROJ-5", "PROJ-6"]]);
    expect([board.galaxies.new.n, board.galaxies.new.today, board.galaxies.done.n, board.galaxies.done.today]).toEqual([
      2, 2, 4, 3,
    ]);
    expect([sun.sun!.n, sun.sun!.today, sun.tasks.map((k) => k.id)]).toEqual([2, 2, []]);
  });
  it("keeps a task on a terminal state until midnight in America/Phoenix after it entered it, and one the server gave no time for", () => {
    // noon in America/Phoenix (UTC-7): 13 hours back is yesterday, inside a rolling day
    const sky = today(),
      now = Date.UTC(2026, 9, 10, 19) / 1000;
    sky.S.now = now;
    sky.S.keeps = { starmap: { keep: "midnight", hours: 24 }, kanban: { keep: "midnight", hours: 24 } };
    sky.S.flows.board.agents.push(
      { id: "PROJ-6", title: "PROJ-6", state: "done", model: "", entered: now - 13 * 3600 },
      { id: "PROJ-8", title: "PROJ-8", state: "done", model: "", entered: now - 11 * 3600 },
      { id: "PROJ-9", title: "PROJ-9", state: "done", model: "" },
      { id: "PROJ-10", title: "PROJ-10", state: "review", model: "", entered: now - 13 * 3600 },
    );
    const board = build(sky, { kind: "board" }),
      sun = build(sky, { kind: "state", id: "done" });
    const on = (id: string) =>
      board.tasks
        .filter((k) => k.host === board.galaxies[id])
        .map((k) => k.id)
        .sort();
    const kept = ["PROJ-3", "PROJ-4", "PROJ-5", "PROJ-8", "PROJ-9"];

    expect([on("done"), on("review")]).toEqual([kept, ["PROJ-10"]]);
    expect([board.galaxies.done.n, board.galaxies.done.today, sun.sun!.n]).toEqual([5, 3, 5]);
    expect(sun.tasks.map((k) => k.id).sort()).toEqual(kept);
  });
  it("counts and orbits them on a terminal state's own level too", () => {
    const sun = build(today(), { kind: "state", id: "done" });

    expect([sun.sun!.n, sun.sun!.today, sun.tasks.map((k) => k.id)]).toEqual([3, 3, ["PROJ-3", "PROJ-4", "PROJ-5"]]);
  });
});

describe("a Board state's task rings", () => {
  const withDone = (n: number) => {
    const sky = boardSky();
    sky.S.flows.board.machine.states.find((s) => s.id === "done")!.final = true;
    sky.S.today = {
      done: Array.from({ length: n }, (_, i) => ({
        id: `PROJ-${i}`,
        title: "t",
        state: "done",
        model: "",
        today: true,
      })),
    };
    return build(sky, { kind: "board" });
  };
  it("packs a crowded state's tasks into its band, dots and rings no closer than 2.5 apart, whatever the count", () => {
    const scene = withDone(376),
      done = scene.tasks.filter((k) => k.host === scene.galaxies.done),
      radii = scene.galaxies.done.rings!,
      r = scene.galaxies.done.r;
    const perRing = radii.map((R) => done.filter((k) => k.R === R).length);

    expect(done).toHaveLength(376);
    expect(radii[0]).toBe(r + 14);
    expect(radii[radii.length - 1]).toBeLessThanOrEqual(r + 38 + 1e-6);
    radii.slice(1).forEach((R, i) => expect(R - radii[i]).toBeGreaterThanOrEqual(2.5 - 1e-9));
    radii.forEach((R, i) => expect((2 * Math.PI * R) / perRing[i]).toBeGreaterThanOrEqual(2.5 - 1e-9));
  });
  it("keeps one footprint for a quiet state and a busy one", () => {
    const quiet = withDone(5),
      busy = withDone(376),
      r = quiet.galaxies.done.r;

    expect(quiet.galaxies.done.rings).toEqual([r + 14]);
    expect(quiet.galaxies.done.R).toBe(r + 44);
    expect(busy.galaxies.done.R).toBe(quiet.galaxies.done.R);
  });
});

describe("a Board state's sun", () => {
  it("carries the state's final flag, so a terminal state's level draws a black hole rather than a sun", () => {
    const sky = boardSky();
    sky.S.flows.board.machine.states.find((s) => s.id === "done")!.final = true;
    expect(build(sky, { kind: "state", id: "done" }).sun!.final).toBe(true);
    expect(build(sky, { kind: "state", id: "review" }).sun!.final).toBe(false);
  });
});

describe("a Board laid out at the values it shows", () => {
  it("lays a Board out the same whichever Board was laid before it, and whatever its tasks count", () => {
    const quiet = withTasks(boardSky(), { ready: 2 }),
      busy = withTasks(boardSky(), { ready: 150, done: 400 });
    const at = (s: Scene) => ({
      w: s.w,
      px: s.px,
      places: Object.fromEntries(Object.entries(s.galaxies).map(([id, g]) => [id, [g.x, g.y, g.r, g.R]])),
    });
    const first = at(build(busy, { kind: "board" })),
      other = at(build(quiet, { kind: "board" }));

    expect(at(build(busy, { kind: "board" }))).toEqual(first);
    expect(at(build(quiet, { kind: "board" }))).toEqual(other);
    expect(other).toEqual(first);
  });
  it("lays a Board out the same at every Admin text size, the names kept clear at the largest", () => {
    const at = (scale: number) => {
      const s = build({ ...boardSky(), scale }, { kind: "board" });
      return {
        w: s.w,
        places: Object.fromEntries(Object.entries(s.galaxies).map(([id, g]) => [id, [g.x, g.y, g.r, g.R]])),
      };
    };

    expect(at(85)).toEqual(at(150));
    expect(at(100)).toEqual(at(150));
  });
  it("carries each state's place, and the sky's width, as the renderer eases them", () => {
    const sky = withTasks(boardSky(), { ready: 150, done: 400 }),
      full = build(sky, { kind: "board" });
    const shown = build(
      {
        ...sky,
        ease: (key: string, v: number) =>
          key.endsWith(".r") ? v / 2 : key === "done.x" ? v + 100 : key === "sky.w" ? v + 50 : v,
      },
      { kind: "board" },
    );

    expect(shown.galaxies.done.x).toBeCloseTo(full.galaxies.done.x + 100);
    expect(shown.w).toBeCloseTo(full.w + 50);
  });
  it("eases each state's footprint and where its paths end, so a new ring of tasks moves the ends instead of snapping them", () => {
    const sky = withTasks(boardSky(), { ready: 150, done: 400 }),
      full = build(sky, { kind: "board" });
    const shown = build(
      { ...sky, ease: (key: string, v: number) => (key.endsWith(".R") || key.endsWith(".edge") ? v + 30 : v) },
      { kind: "board" },
    );

    for (const id of Object.keys(full.galaxies)) expect(shown.galaxies[id].R).toBeCloseTo(full.galaxies[id].R + 30);
    for (const id of Object.keys(full.galaxies))
      expect(shown.galaxies[id].edge).toBeCloseTo(full.galaxies[id].edge + 30);
  });
  it("places its states from their true sizes, so an eased radius never moves another state's target", () => {
    const sky = withTasks(boardSky(), { ready: 150, done: 400 }),
      full = build(sky, { kind: "board" });
    const shrunk = build(
      { ...sky, ease: (key: string, v: number) => (key.endsWith(".r") ? v / 2 : v) },
      { kind: "board" },
    );

    for (const id of Object.keys(full.galaxies))
      expect([shrunk.galaxies[id].x, shrunk.galaxies[id].y]).toEqual([full.galaxies[id].x, full.galaxies[id].y]);
    expect(shrunk.w).toBe(full.w);
  });
  it("eases each path's bend in its two states' own frame, so the path rides its states and its ends stay on their rims", () => {
    const sky = withTasks(boardSky(), { ready: 150, done: 400 }),
      full = build(sky, { kind: "board" });
    const bent = build(
      { ...sky, ease: (key: string, v: number) => (key.endsWith(".v") ? v + 0.2 : v) },
      { kind: "board" },
    );
    const paths = (s: typeof full) =>
      s.bEdges.filter((e) => !e.loop) as unknown as (Curve & { source: string; target: string })[];

    for (const [e, f] of paths(bent).map((e, i) => [e, paths(full)[i]] as const)) {
      const a = bent.galaxies[e.source],
        b = bent.galaxies[e.target],
        dx = b.x - a.x,
        dy = b.y - a.y;
      expect([e.c.x, e.c.y]).toEqual([expect.closeTo(f.c.x - 0.2 * dy, 6), expect.closeTo(f.c.y + 0.2 * dx, 6)]);
      expect(Math.hypot(e.p0.x - a.x, e.p0.y - a.y)).toBeCloseTo(a.edge, 6);
      expect(Math.hypot(e.p1.x - b.x, e.p1.y - b.y)).toBeCloseTo(b.edge, 6);
    }
  });
});

describe("a Board with DAGs in its snapshot", () => {
  const loaded = () => {
    const sky = boardSky({
      writes: { alpha: ["CLAIM"], beta: ["CLAIM", "MERGED"] },
      cues: [cue("healthcheck", "MERGED", "done")],
      launches: ["pr-launcher"],
      free: { Ops: ["free-a", "free-b"] },
    });
    sky.S.writers.REVIEW = [{ actor: "operator", trigger: "ui" }];
    return sky;
  };

  it("ties an orbiter and a named hangar to the Board for each DAG that writes or is cued, and none for one that only launches or has no tie", () => {
    const sky = loaded(),
      scene = build(sky, { kind: "board" }),
      { pivots } = boardTies(scene, sky.S, 1 / fitLevel(scene, sky.W, sky.H).k);

    expect(pivots.flatMap((h) => h.orbs.map((o) => o.dag)).sort()).toEqual(["alpha", "beta", "healthcheck"]);
    for (const h of pivots) expect(nameOf(h.orbs)).toBe(h.orbs.length > 1 ? `${h.orbs.length} DAGs` : h.orbs[0].dag);
    // the hover card of each hangar lists its DAGs with their status
    const cards = pivots.map((h) => pivotTip(h, { sky: sky.S, stateName: (id) => id })).join();
    for (const d of ["alpha", "beta", "healthcheck"]) expect(cards).toContain(`${d} <span class="k">`);
  });

  it("lays the Board out as it does with no DAG at all", () => {
    const at = (scene: Scene) => Object.values(scene.galaxies).map((g) => [g.id, g.x, g.y, g.r]);

    expect(at(build(loaded(), { kind: "board" }))).toEqual(at(build(boardSky(), { kind: "board" })));
  });

  it("keeps the states and the paths between them, and carries on them only the writers that are no DAG", () => {
    const scene = build(loaded(), { kind: "board" }),
      writers = (event: string) => edgeOf(scene, event).writers;

    expect(scene.bEdges.map((e) => e.event)).toEqual(build(boardSky(), { kind: "board" }).bEdges.map((e) => e.event));
    expect([writers("CLAIM"), writers("MERGED")]).toEqual([[], []]);
    expect(writers("REVIEW")).toEqual([{ actor: "operator", trigger: "ui", event: "REVIEW" }]);
  });
});

describe("Board paths", () => {
  /** The Board's layout, as the server sends it, with every state a set distance from the next: a canvas picks the line count that fits it. */
  const levels = (snap: Snapshot): Snapshot["layout"] => {
    const [one] = layoutOf(snap),
      tall = { ...one, lines: 2, width: one.width / 2, height: one.height * 2, zoom: one.zoom * 2 };
    return [
      one,
      {
        ...tall,
        states: one.states.map((p, i) => ({ ...p, x: 100 + (i % 2) * 300, y: 100 + Math.floor(i / 2) * 200 })),
        paths: [],
      },
    ];
  };
  const place = (W: number, H: number) =>
    build(
      savedBoardSky(W, H, (snap) => {
        snap.layout = levels(snap);
      }),
      { kind: "board" },
    );

  it("places each state, sun and path on the layout the server sent, with no search of its own", () => {
    const sky = savedBoardSky(1920, 1080),
      [level] = sky.S.layout,
      scene = build(sky, { kind: "board" }),
      g = scene.galaxies,
      [a, b] = level.states;

    expect(Object.keys(g).sort()).toEqual(level.states.map((p) => p.id).sort());
    // the layout is moved as a whole to the middle of the sky, so what lies between two states is the layout's
    expect([g[b.id].x - g[a.id].x, g[b.id].y - g[a.id].y]).toEqual([
      expect.closeTo(b.x - a.x, 6),
      expect.closeTo(b.y - a.y, 6),
    ]);
    for (const p of level.states) expect([g[p.id].r, g[p.id].R]).toEqual([p.r, p.R]);
    // a line starts at the rings its states draw now, and still runs through the middle of the path the layout cleared
    const middle = (p0: Pt, c: Pt, p1: Pt, from: Pt) => ({
      x: (p0.x + 2 * c.x + p1.x) / 4 - from.x,
      y: (p0.y + 2 * c.y + p1.y) / 4 - from.y,
    });
    for (const e of scene.bEdges) {
      const from = level.states.find((p) => p.id === e.source)!,
        [p0, c, p1] = level.paths.find((q) => q.source === e.source && q.target === e.target)!.bends,
        held = middle(p0, c, p1, from),
        drawn = middle(e.p0!, e.c!, e.p1!, g[e.source]);
      expect(Math.hypot(drawn.x - held.x, drawn.y - held.y)).toBeLessThan(3);
    }
  });

  it("takes the line count whose zoom best fits its canvas: a wide canvas the one line, a tall one the two", () => {
    // the two-line level holds no paths, so which was taken shows in the paths drawn
    expect(place(1920, 1080).bEdges.length).toBeGreaterThan(0);
    expect(place(600, 1400).bEdges).toHaveLength(0);
  });

  it("takes the layout made for the canvas shape nearest its own", () => {
    // the square layout holds no paths, so which shape was taken shows in the paths drawn
    const shaped = (W: number, H: number) =>
      build(
        savedBoardSky(W, H, (snap) => {
          const [one] = layoutOf(snap);
          snap.layout = [one, { ...one, shape: 1, paths: [] }];
        }),
        { kind: "board" },
      );
    expect(shaped(1920, 1080).bEdges.length).toBeGreaterThan(0);
    expect(shaped(1000, 900).bEdges).toHaveLength(0);
  });

  describe("on an ultrawide canvas", () => {
    // the sizes the server lays the eight-state board machine out at, on one line, for its two ultrawide shapes
    const EIGHT = [
        { shape: 32 / 9, width: 1511.85, height: 425 },
        { shape: 9 / 4, width: 960.51, height: 427 },
      ],
      zoomAt = (W: number, H: number, sizes = EIGHT) => {
        const sky = savedBoardSky(W, H, (snap) => {
          const [one] = layoutOf(snap);
          snap.layout = sizes.map((size) => ({ ...one, ...size }));
        });
        return (0.94 * W) / build(sky, { kind: "board" }).w;
      };

    it("never changes size by more than 5% for 5 px of height", () => {
      const zooms = Array.from({ length: 129 }, (_, i) => zoomAt(3190, 800 + 5 * i)),
        steps = zooms.slice(1).map((k, i) => Math.max(k, zooms[i]) / Math.min(k, zooms[i]));
      expect(Math.max(...steps)).toBeLessThanOrEqual(1.05);
    });

    it("keeps the widest layout at 32:9, where a narrower one draws about as large", () => {
      expect(zoomAt(4870, 1440)).toBeCloseTo((0.94 * 4870) / 1511.85, 6);
    });

    it("never yields to a 16:9 layout, though it draws larger: that one leaves the sides empty", () => {
      // a ten-state machine's sizes, whose 16:9 layout draws 7% larger here
      const ten = [
        { shape: 9 / 4, width: 1796, height: 798 },
        { shape: 16 / 9, width: 1465, height: 824 },
      ];
      expect(zoomAt(2940, 1440, ten)).toBeCloseTo((0.94 * 2940) / 1796, 6);
    });
  });

  it("prints each state's name from the layout and its count as it stands", () => {
    const sky = savedBoardSky(1920, 1080),
      scene = build(sky, { kind: "board" });

    for (const g of Object.values(scene.galaxies)) {
      const lines = sky.S.layout[0].states.find((p) => p.id === g.id)!.lines;
      expect(g.text.map((l) => l.text)).toEqual(lines.map((l) => (l.sub ? tally(g) : l.text)));
    }
  });

  it("draws no Board before the server has laid it out", () => {
    expect(
      Object.keys(
        build(
          savedBoardSky(1920, 1080, (snap) => {
            snap.layout = [];
          }),
          { kind: "board" },
        ).galaxies,
      ),
    ).toEqual([]);
  });

  it("merge every event between two states into one path per direction, carrying each event's writers", () => {
    const sky = savedBoardSky(1920, 1080, (snap) => {
        const m = snap.flows[0].machine;
        m.transitions.push({ source: "new", target: "waiting", event: "new_waiting_deps" });
        m.writers = {
          new_waiting: [{ actor: "a", trigger: "temporal" }],
          new_waiting_deps: [{ actor: "b", trigger: "temporal" }],
        };
      }),
      scene = build(sky, { kind: "board" });
    const pair = (s: string, t: string) => scene.bEdges.filter((e) => e.source === s && e.target === t);

    expect(pair("new", "waiting")).toHaveLength(1);
    expect(pair("new", "waiting")[0].events).toEqual(["new_waiting", "new_waiting_deps"]);
    expect(pair("new", "waiting")[0].event).toBe("new_waiting · new_waiting_deps");
    expect(pair("new", "waiting")[0].writers).toEqual([
      { actor: "a", trigger: "temporal", event: "new_waiting" },
      { actor: "b", trigger: "temporal", event: "new_waiting_deps" },
    ]);
    expect([pair("ready", "waiting").length, pair("waiting", "ready").length]).toEqual([1, 1]);
  });
});

describe("the room between Board states", () => {
  const apart = (scene: ReturnType<typeof build>) => {
    const gs = Object.values(scene.galaxies),
      short: string[] = [];
    const px = scene.w / (0.94 * 1920);
    for (const a of gs)
      for (const b of gs)
        if (a.x < b.x && Math.abs(a.y - b.y) < a.R + b.R + 16 * px && b.x - b.R - (a.x + a.R) < 16 * px - 1e-6)
          short.push(`${a.id}/${b.id}`);
    return short;
  };
  const busy = (patch: (snap: Snapshot) => void = () => {}) =>
    savedBoardSky(1920, 1080, (snap) => {
      snap.flows[0].agents = Object.entries({ ready: 90, waiting: 60, in_progress: 40, done: 90, review: 20 }).flatMap(
        ([state, n]) =>
          Array.from({ length: n }, (_, i) => ({ id: `${state}-${i}`, title: "t", state, model: "", labels: [] })),
      );
      patch(snap);
    });

  it("holds 16 px between a state's tasks and the next state beside it", () => {
    expect(apart(build(busy(), { kind: "board" }))).toEqual([]);
  });

  it("widens the sky to keep the canvas's shape when the states need more room", () => {
    const scene = build(busy(), { kind: "board" });

    expect(scene.w / scene.h).toBeCloseTo(1920 / 1080, 1);
  });
});

describe("the edge hit band", () => {
  const line = (y: number): Curve => ({ p0: { x: 0, y }, c: { x: 50, y }, p1: { x: 100, y } });
  const edges = [line(0), line(10)];
  const near = (x: number, y: number, band = 14) => nearestWithin(edges, (e) => curveDist(e, x, y), band);

  it("picks the nearest of two parallel edges within the band and none above it", () => {
    expect(near(50, 3)).toBe(edges[0]);
    expect(near(50, 8)).toBe(edges[1]);
    expect(near(50, -15)).toBeNull();
  });

  it("picks an edge from a point beside its end and none from one further along", () => {
    expect(near(110, 0)).toBe(edges[0]);
    expect(near(150, 0)).toBeNull();
  });

  it("measures to the line's end, not past it", () => {
    expect(curveDist(edges[0], 103, 4)).toBe(5);
  });
});

// PROJ-1 sits in In Progress; machine:events placed it on the in-progress machine at 800, on triaging-cr-reviews at 900 and back on in-progress at 980.
// `opened` steps, when given, reach the page after it loaded: they open triaging-cr-reviews again, and the sky is read at 1010.
// The Board's In Progress state declares the exits the real board_links does: `review_recorded` fires REVIEW and `needs_attention` fires DEFER.
// `returned`, when given, is a step back into in-progress taken while the stream was down, read after the resync.
const inProgressSky = (opened: [event: string, at: number][] = [], returned?: number) => {
  const placed = (state: string, steps: [event: string, at: number][]) => ({
    id: "PROJ-1",
    title: "t",
    state,
    model: "",
    task: "PROJ-1",
    active: steps.at(-1)![1],
    trail: steps.map(([event, at]) => ({ state, event, at })),
  });
  const snap: Snapshot = {
    graphs: ["board", "in-progress", "triaging-cr-reviews"],
    flows: [
      {
        name: "board",
        agents: [{ id: "PROJ-1", title: "t", state: "in_progress", model: "", labels: [] }],
        machine: machine(["ready", "in_progress", "review", "needs_attention"], {
          transitions: [
            { source: "ready", target: "in_progress", event: "CLAIM" },
            { source: "in_progress", target: "review", event: "REVIEW" },
            { source: "in_progress", target: "needs_attention", event: "DEFER" },
          ],
          submachines: [
            {
              state: "in_progress",
              machine: "in-progress",
              exits: { review_recorded: "REVIEW", needs_attention: "DEFER" },
              parent: "board",
              when: "",
            },
          ],
        }),
      },
      {
        name: "in-progress",
        agents: [
          placed("worktree_ready", [
            ["WORKTREE", 800],
            ["BACK", 980],
          ]),
        ],
        machine: machine(["worktree_ready", "pr_opened"]),
      },
      { name: "triaging-cr-reviews", agents: [placed("fetch", [["OPEN", 900]])], machine: machine(["fetch", "reply"]) },
    ],
    dags: [],
    domains: [],
    settled: {},
    error: null,
    now: 1000,
  };
  const moves = new Moves();
  moves.observe(merge(laidOut(snap)), 1000);
  if (!opened.length) return { S: merge(laidOut(snap)), moves, W: 1920, H: 1080, T: 1000 };
  const flows = snap.flows.map((f) =>
    f.name === "triaging-cr-reviews" ? { ...f, agents: [placed("fetch", [["OPEN", 900], ...opened])] } : f,
  );
  const S = merge(laidOut({ ...snap, flows }));
  moves.observe(S, 1010);
  if (returned === undefined) return { S, moves, W: 1920, H: 1080, T: 1010 };
  moves.resync();
  const back = merge(
    laidOut({
      ...snap,
      flows: flows.map((f) =>
        f.name === "in-progress"
          ? {
              ...f,
              agents: [
                placed("worktree_ready", [
                  ["WORKTREE", 800],
                  ["BACK", 980],
                  ["RETURN", returned],
                ]),
              ],
            }
          : f,
      ),
    }),
  );
  moves.observe(back, 1030);
  return { S: back, moves, W: 1920, H: 1080, T: 1030 };
};

describe("the In Progress state level's machine ledger top", () => {
  const at = (W: number, H: number, scale = 100) =>
    build({ ...inProgressSky(), W, H, scale }, { kind: "state", id: "in_progress" });

  it("draws the in-progress machine across the top, its states, flow lines and tasks placed in the canvas", () => {
    const { top, mStates, mEdges, machineTasks } = at(1350, 900);
    expect([top?.machine, Object.keys(mStates)]).toEqual(["in-progress", ["worktree_ready", "pr_opened"]]);
    expect(machineTasks.map((t) => [t.id, t.machine])).toEqual([["PROJ-1", "in-progress"]]);
    expect(mEdges).toEqual([]);
    for (const s of Object.values(mStates))
      expect([s.x > 0 && s.x < 1350, s.y > 0 && s.y < top!.hdrB]).toEqual([true, true]);
  });

  it("is half again its natural height, under 60% of the view", () => {
    const { top } = at(1350, 900);
    expect(top!.hdrB).toBeCloseTo(top!.natural * 1.5);
    expect(top!.hdrB).toBeLessThan(0.6 * 900);
  });

  it("stops at 60% of a short view", () => {
    const { top } = at(1350, Math.round(at(1350, 900).top!.natural / 0.48));
    expect(top!.hdrB).toBeLessThan(top!.natural * 1.5);
    expect(top!.hdrB).toBeGreaterThan(top!.natural);
  });

  it("is not on the Board", () => {
    expect(build(inProgressSky(), { kind: "board" }).top).toBeUndefined();
  });
});

// In Progress has a branch (so it is the taller top); audit is entered from it, scan from audit, lint from scan, and `lonely` from nothing but In Progress.
const nestedSky = () => {
  const derived = (
    name: string,
    parent: string | null,
    chain: string[],
    m: ReturnType<typeof machine>,
    agents: Snapshot["flows"][number]["agents"] = [],
  ): Snapshot["flows"][number] => ({
    name,
    agents,
    machine: m,
    parent,
    chain,
    depth: parent === null ? 0 : chain.length + 1,
    nested: [],
    ties: [],
    last: null,
    stuck: null,
  });
  const chain = (ids: string[]) =>
    machine(ids, { transitions: ids.slice(1).map((t, i) => ({ source: ids[i], target: t, event: t.toUpperCase() })) });
  const branched = machine(["a", "b", "c", "d"], {
    transitions: [
      ["a", "b"],
      ["a", "c"],
      ["b", "d"],
      ["c", "d"],
    ].map(([source, target]) => ({ source, target, event: target.toUpperCase() })),
  });
  const snap: Snapshot = {
    graphs: ["board", "in-progress", "audit", "scan", "lint", "lonely", "runs"],
    flows: [
      {
        name: "board",
        agents: [],
        machine: machine(["ready", "in_progress"], {
          submachines: [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }],
        }),
      },
      derived("in-progress", null, [], branched),
      derived("audit", "in-progress", [], chain(["x", "y"])),
      derived("scan", "audit", ["audit"], chain(["x", "y"])),
      derived("lint", "scan", ["audit", "scan"], chain(["x", "y"])),
      derived("lonely", "in-progress", [], chain(["x", "y"])),
    ],
    dags: [],
    domains: [],
    settled: {},
    error: null,
    now: 1000,
  };
  const S = merge(laidOut(snap)),
    moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W: 1350, H: 900, T: 1000, host: "in_progress" };
};

describe("a machine opened from a row", () => {
  const at = (flow: string) => build(nestedSky(), { kind: "machine", flow });

  it("takes the top, drawn at the height of the In Progress machine whatever its own flow", () => {
    const ip = build(nestedSky(), { kind: "state", id: "in_progress" }).top!,
      audit = at("audit").top!;

    expect([audit.machine, audit.nodes.map((n) => n.id)]).toEqual(["audit", ["x", "y"]]);
    expect(audit.hdrB).toBe(ip.hdrB);
    expect(at("lint").top!.hdrB).toBe(ip.hdrB);
  });

  it("makes the machines entered from it the rows, and a machine with none has no rows", () => {
    expect([at("audit"), at("scan"), at("lint"), at("lonely")].map((sc) => sc.top!.rows.map((r) => r.name))).toEqual([
      ["scan"],
      ["lint"],
      [],
      [],
    ]);
  });

  it("states what an empty lane means, naming the machine", () => {
    expect(emptyNote("lint")).toBe("nothing is entered from lint · Esc steps back out");
  });

  it("puts the machine's own states, flow lines and tasks on the level for the hover and panels", () => {
    const sc = at("audit");
    expect(Object.keys(sc.mStates)).toEqual(["x", "y"]);
    expect(sc.mEdges.map((e) => [e.source, e.target])).toEqual([["x", "y"]]);
  });
});

describe("a state's self-transitions", () => {
  const stays = () => {
    const S = sky();
    S.S.flows["in-progress"].machine.transitions.push(
      { source: "pr_opened", target: "pr_opened", event: "PR_UPDATED" },
      { source: "pr_opened", target: "pr_opened", event: "REVIEWED" },
    );
    return S;
  };

  it("lists each on the state instead of drawing a loop, on a machine level and a state level", () => {
    const inMachine = build(stays(), { kind: "machine", flow: "in-progress" }),
      inState = build(stays(), { kind: "state", id: "in_progress" });
    expect(inMachine.mStates.pr_opened.loops).toEqual(["PR_UPDATED", "REVIEWED"]);
    expect(inState.mStates.pr_opened.loops).toEqual(["PR_UPDATED", "REVIEWED"]);
    expect(inMachine.mStates.worktree_ready.loops).toEqual([]);
  });
});

// In Progress opens into its primary machine and `skills` more. The primary's pr_opened and every third skill's `reading` hold a sub-state that opens
// a child machine. PROJ-1 sits in pr_opened, PROJ-2 works skill-00, PROJ-3 is in the primary outside any sub-state, PROJ-4 is in Ready.
const moonSky = (
  skills = 2,
  W = 1920,
  H = 1080,
  ties: { writes?: Record<string, string[]>; cues?: Cue[]; launches?: Record<string, string>; busy?: number } = {},
) => {
  const { writes = {}, cues = [], launches = {}, busy = 0 } = ties,
    writers: Record<string, { actor: string; trigger: string }[]> = {};
  for (const [name, events] of Object.entries(writes))
    for (const e of events) (writers[e] ||= []).push({ actor: name, trigger: "temporal" });
  const tied = [...new Set([...Object.keys(writes), ...cues.map((c) => c.dag), ...Object.keys(launches)])];
  const names = Array.from({ length: skills }, (_, i) => `skill-${String(i).padStart(2, "0")}`);
  const session = (task: string, state: string, active: number) => ({
    id: `${task}-${state}`,
    title: "t",
    state,
    model: "",
    task,
    active,
  });
  const link = (state: string, parent: string) => ({
    state,
    machine: "running-skill-evals",
    exits: {},
    parent,
    when: "it reads",
  });
  // `busy` more tasks work the first twelve skills, dealt round in turn
  const extra = Array.from({ length: busy }, (_, i) => `TASK-${10 + i}`);
  const snap: Snapshot = {
    graphs: ["board", "in-progress", "triaging-cr-reviews", "running-skill-evals", ...names, "runs"],
    flows: [
      {
        name: "board",
        agents: ["PROJ-1", "PROJ-2", "PROJ-3", ...extra]
          .map((id) => ({ id, title: "t", state: "in_progress", model: "", labels: [] }))
          .concat([{ id: "PROJ-4", title: "t", state: "review", model: "", labels: [] }]),
        machine: machine(["ready", "in_progress", "review"], {
          transitions: [
            { source: "ready", target: "in_progress", event: "CLAIM" },
            { source: "in_progress", target: "review", event: "REVIEW" },
          ],
          submachines: [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }],
          writers,
          launches: Object.fromEntries(
            Object.entries(launches).map(([d, flow]) => [d, { skill: "delivering", machine: flow }]),
          ),
        }),
      },
      {
        name: "in-progress",
        agents: [session("PROJ-1", "pr_opened", 900), session("PROJ-3", "worktree_ready", 950)],
        machine: machine(["worktree_ready", "pr_opened"], {
          submachines: [
            {
              state: "pr_opened",
              machine: "triaging-cr-reviews",
              exits: {},
              parent: "in-progress",
              when: "a PR is open",
            },
          ],
        }),
      },
      { name: "triaging-cr-reviews", agents: [], machine: machine(["fetch", "reply"]) },
      { name: "running-skill-evals", agents: [], machine: machine(["run", "score"]) },
      ...names.map((name, i) => ({
        name,
        agents: [
          ...(i ? [] : [session("PROJ-2", "writing", 980)]),
          ...extra.filter((_, j) => j % 12 === i).map((t) => session(t, "writing", 980)),
        ],
        machine: machine(["reading", "writing"], { submachines: i % 3 === 0 ? [link("reading", name)] : [] }),
      })),
    ],
    dags: tied.map((n) => dag(n, [["run", []]])),
    domains: [{ name: "Board", dags: tied.map((name) => ({ name })) }],
    cues,
    settled: {},
    error: null,
    now: 1000,
  };
  const S = merge(laidOut(snap)),
    moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W, H, T: 1000 };
};

describe("a Board state's machines", () => {
  const board = (skills: number) => build(moonSky(skills), { kind: "board" });

  it("holds the state at one size, whether it opens into two machines or twenty", () => {
    const base = board(2).galaxies.in_progress,
      stress = board(20).galaxies.in_progress;

    // twenty machines may crowd the zoom down and the sun up to hold its name: what stands past the sun stays
    expect(stress.R - stress.r).toBeCloseTo(base.R - base.r);
    expect(stress.edge - stress.r).toBeCloseTo(base.edge - base.r);
  });

  it("counts every task of a state on the state, wherever it orbits", () => {
    expect(board(4).galaxies.in_progress.n).toBe(3);
  });
});

describe("a Board drawn again", () => {
  const geom = (s: Scene) => ({
    edges: s.bEdges.map((e) => [e.event, e.p0, e.c, e.p1]),
  });
  const routedSky = () => savedBoardSky(1920, 1080),
    dagSky = () => boardSky({ writes: { alpha: ["CLAIM"], beta: ["CLAIM"], solo: ["MERGED"], chain: ["REVIEW"] } });

  it.each([
    ["routed paths", routedSky, dagSky],
    ["DAG-written paths", dagSky, routedSky],
  ])(
    "lays out its %s exactly as it would afresh, whatever was drawn between and however the last scene was changed",
    (_, sky, other) => {
      const fresh = geom(build(sky(), { kind: "board" }));
      build(other(), { kind: "board" });
      const again = build(sky(), { kind: "board" });
      expect(geom(again)).toEqual(fresh);
      for (const e of again.bEdges) if (e.c) e.c.x += 500;
      expect(geom(build(sky(), { kind: "board" }))).toEqual(fresh);
    },
  );
});

describe("a Board state's self-transitions", () => {
  it("lists each on the state instead of drawing a loop over it, as a machine level does", () => {
    const scene = build(boardSky(), { kind: "board" });

    expect(scene.bEdges.filter((e) => e.source === e.target)).toEqual([]);
    expect(scene.galaxies.in_progress.loops).toEqual(["STAY"]);
    expect(scene.galaxies.ready.loops).toEqual([]);
  });
});

describe("a state with no machines", () => {
  it("draws its sun, its tasks ringed round it and the Board paths in and out", () => {
    const scene = build(withTasks(boardSky(), { review: 3 }), { kind: "state", id: "review" }),
      sun = scene.sun!;

    expect([sun.id, scene.top]).toEqual(["review", undefined]);
    expect(scene.tasks.map((t) => [t.host === sun, t.R])).toEqual(Array(3).fill([true, sun.r + 30]));
    expect([sun.rings, sun.R, sun.rim]).toEqual([[sun.r + 30], sun.r + 30, sun.r + 38]);
    expect([scene.entries.map((e) => e.source), scene.exits.map((e) => e.target)]).toEqual([["in_progress"], ["done"]]);
  });

  it("is also how a state reads until its first machine's read lands, so its level is never blank", () => {
    const sky = boardSky();
    sky.S.subs.review = ["unread"];
    const scene = build(sky, { kind: "state", id: "review" });

    expect([scene.sun?.id, scene.top]).toEqual(["review", undefined]);
  });

  it("is the only kind with a sun: a state with machines draws their ledger and no ring of bodies", () => {
    const scene = build(inProgressSky(), { kind: "state", id: "in_progress" });

    expect([scene.top?.machine, scene.sun, scene.tasks]).toEqual(["in-progress", null, []]);
  });
});

describe("a Board state's sun", () => {
  it("is the least size on the state's own level, whatever the Board's suns grew to hold their names", () => {
    const sky = withTasks(boardSky(), { done: 400 });

    expect(build(sky, { kind: "state", id: "done" }).sun!.r).toBe(SUN_R);
    expect(build(sky, { kind: "board" }).galaxies.done.r).toBeGreaterThanOrEqual(SUN_R);
  });
});

describe("a flow shared by two Board states", () => {
  // `ci` opens under In Progress and under Review; each machine task names the Board task it works.
  const shared = () => {
    const snap: Snapshot = {
      graphs: ["board", "ci", "runs"],
      flows: [
        {
          name: "board",
          machine: machine(["ready", "in_progress", "review"], {
            submachines: [
              { state: "in_progress", machine: "ci", exits: {}, parent: "board", when: "a PR is open" },
              { state: "review", machine: "ci", exits: {}, parent: "board", when: "a PR is open" },
            ],
          }),
          agents: [
            { id: "T-1", title: "a", state: "in_progress", model: "", labels: [] },
            { id: "T-2", title: "b", state: "review", model: "", labels: [] },
            { id: "T-3", title: "c", state: "review", model: "", labels: [] },
          ],
        },
        {
          name: "ci",
          machine: machine(["opened", "running"]),
          agents: [
            { id: "ci-1", task: "T-1", title: "a", state: "running", model: "", labels: [] },
            { id: "ci-2", task: "T-2", title: "b", state: "running", model: "", labels: [] },
            { id: "ci-3", task: "T-3", title: "c", state: "opened", model: "", labels: [] },
          ],
        },
      ],
      dags: [],
      settled: {},
      error: null,
      now: 1000,
    };
    const S = merge(laidOut(snap)),
      moves = new Moves();
    moves.observe(S, 1000);
    return { S, moves, W: 1670, H: 1080, T: 1000 };
  };
  const level: Level = { kind: "machine", flow: "ci" };
  const ids = (host?: string) =>
    build({ ...shared(), host }, level)
      .machineTasks.map((t) => t.task)
      .sort();

  it("draws at each host only the tasks that sit in that Board state", () => {
    expect(ids("in_progress")).toEqual(["T-1"]);
    expect(ids("review")).toEqual(["T-2", "T-3"]);
  });

  it("counts a machine state's tasks from the host's tasks alone", () => {
    const at = (host: string) =>
      Object.fromEntries(Object.values(build({ ...shared(), host }, level).mStates).map((s) => [s.id, s.n]));
    expect(at("in_progress")).toEqual({ opened: 0, running: 1 });
    expect(at("review")).toEqual({ opened: 1, running: 1 });
  });

  it("draws every task when no host is named", () => {
    expect(ids()).toEqual(["T-1", "T-2", "T-3"]);
  });
});

describe("tally", () => {
  it("counts one lifecycle in the singular and more in the plural", () => {
    expect(tally({ n: 3, subs: ["a"] })).toMatch(/ · 1 lifecycle$/);
    expect(tally({ n: 3, subs: ["a", "b"] })).toMatch(/ · 2 lifecycles$/);
  });

  it("names the hover card's lifecycle machines the same way", () => {
    expect(counted(1, "lifecycle machine")).toBe("1 lifecycle machine");
    expect(counted(2, "lifecycle machine")).toBe("2 lifecycle machines");
  });
});
