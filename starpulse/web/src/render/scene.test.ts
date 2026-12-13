import { describe, expect, it } from "vitest";
import { build, SUN_R, counted, tally, curveDist, glyph, nearestWithin, paged, rings, stateR, terminal, textW, turnPage, type Curve, type MState, type Pt, type Scene } from "./scene";
import { openLedger } from "../api/ledgerStream";
import { ledgerLevel, type Level } from "./levels";
import { merge, Moves } from "./sky";
import { emptyNote } from "../features/level/machineRows";
import type { Cue, LedgerRow, Machine, Snapshot } from "../api";
import { dag, machine, laidOut, layoutOf, savedBoardSky } from "../tests/sceneFixtures";

const sky = () => {
  const snap: Snapshot = {
    graphs: ["board", "in-progress", "triaging-cr-reviews", "runs"],
    flows: [
      { name: "board", agents: [{ id: "PROJ-1", title: "t", state: "ready", model: "", labels: [] }], machine: machine(["ready", "in_progress", "review"], {
        transitions: [{ source: "ready", target: "in_progress", event: "CLAIM" }, { source: "in_progress", target: "review", event: "REVIEW" }],
        submachines: [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }],
        writers: { CLAIM: [{ actor: "board-scheduler", trigger: "temporal" }] },
      }) },
      { name: "in-progress", agents: [], machine: machine(["worktree_ready", "pr_opened"], {
        transitions: [{ source: "worktree_ready", target: "pr_opened", event: "PR_OPENED" }],
        submachines: [{ state: "pr_opened", machine: "triaging-cr-reviews", exits: {}, parent: "in-progress", when: "a PR is open" }],
      }) },
      { name: "triaging-cr-reviews", agents: [], machine: machine(["fetch", "reply"]) },
    ],
    dags: [dag("board-scheduler", [["claim", []]]), dag("worktree-reap", [["list", []], ["reap", ["list"]]])],
    domains: [{ name: "Board", dags: [{ name: "board-scheduler" }, { name: "worktree-reap" }] }],
    settled: {}, error: null, now: 1000,
  };
  const S = merge(laidOut(snap)), moves = new Moves();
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
  const st = (final: boolean, mini?: boolean): MState => ({ id: "s", name: "S", final, initial: false, machine: "f", n: 4, color: "#fff", mini, loops: [], x: 0, y: 0 });
  it("is the size of any other state with as many tasks, at the machine level and inside a machine planet", () => {
    expect(stateR(st(true))).toBe(stateR(st(false)));
    expect(stateR(st(true, true))).toBe(stateR(st(false, true)));
  });
  it("grows with its tasks up to a fixed maximum, so a state with thousands of tasks still fits its level", () => {
    const at = (n: number, final: boolean, mini?: boolean) => stateR({ ...st(final, mini), n });
    for (const [final, mini] of [[false, false], [true, false], [false, true], [true, true]] as const) {
      expect(at(0, final, mini)).toBeLessThan(at(25, final, mini));
      expect(at(10_000, final, mini)).toBe(at(1_000_000, final, mini));
    }
  });
});

describe("a DAG's glyph", () => {
  it("lays its steps out by dependency depth", () => {
    const g = glyph(dag("d", [["a", []], ["b", ["a"]], ["c", ["a"]]]));

    expect(g.nodes.map((n) => [n.name, n.x, n.y])).toEqual([["a", -14, 0], ["b", 14, -9], ["c", 14, 9]]);
    expect([g.w, g.h, g.links.length]).toEqual([28, 18, 2]);
  });

  it("draws steps that wait on each other in a cycle instead of hanging the page", () => {
    expect(glyph(dag("d", [["a", ["b"]], ["b", ["a"]]])).nodes).toHaveLength(2);
  });
});

describe("the orbit rings", () => {
  it("adds a ring further out once the last one is full", () => {
    expect(rings(20, 40, 11, 12).radii).toEqual([40]);
    expect(rings(30, 40, 11, 12).radii).toEqual([40, 52]);
  });
});

describe("machine paging", () => {
  const machines = Array.from({ length: 25 }, (_, i) => `skill-${i}`);

  it("wraps back from page one to the last page and forward from the last page to page one", () => {
    const [back] = paged("in_progress", machines, 0).pagers, [, forward] = paged("in_progress", machines, -1).pagers;

    expect([turnPage(back), turnPage(forward)]).toEqual([2, 0]);
  });

  it("splits the hidden machines between a back and a forward node, each holding those its turn reaches sooner", () => {
    const [back, forward] = paged("in_progress", machines, 0).pagers;

    expect([back.d, back.title, back.hidden]).toEqual([-1, "‹ 3/3", ["skill-24"]]);
    expect([forward.d, forward.title, forward.hidden]).toEqual([1, "2/3 ›", machines.slice(12, 24)]);
  });
});

/**
 * A Board with its axis (New to Done), three events and a self-transition, and one DAG per case. `writes` names the events each DAG writes,
 * `cues` the DAGs that run beside an event, `launches` DAGs that launch a machine inside In Progress and `free` the DAGs of other domains.
 */
const boardSky = ({ writes = {}, cues = [], launches = [], free = {}, ledgers, mergePins }: { writes?: Record<string, string[]>; cues?: Cue[]; launches?: string[]; free?: Record<string, string[]>; ledgers?: Record<string, LedgerRow[]>; mergePins?: LedgerRow[] } = {}) => {
  const writers: Record<string, { actor: string; trigger: string }[]> = {};
  for (const [name, events] of Object.entries(writes)) for (const e of events) (writers[e] ||= []).push({ actor: name, trigger: "temporal" });
  const tied = [...new Set([...Object.keys(writes), ...cues.map((c) => c.dag), ...launches])], loose = Object.values(free).flat();
  const snap: Snapshot = {
    graphs: ["board", "in-progress", "runs"],
    flows: [
      { name: "board", agents: [], machine: machine(["new", "ready", "in_progress", "review", "done"], {
        transitions: [
          { source: "ready", target: "in_progress", event: "CLAIM" }, { source: "in_progress", target: "review", event: "REVIEW" },
          { source: "review", target: "done", event: "MERGED" }, { source: "in_progress", target: "in_progress", event: "STAY" },
        ],
        submachines: [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }],
        launches: Object.fromEntries(launches.map((d) => [d, { skill: "delivering", machine: "in-progress" }])),
        writers, dagActors: Object.keys(writes), mainLine: ["new", "ready", "in_progress", "review", "done"],
      }) },
      { name: "in-progress", agents: [], machine: machine(["worktree_ready", "pr_opened"]) },
    ],
    dags: [...tied, ...loose].map((n) => dag(n, [["run", []]])),
    domains: [{ name: "Board", dags: tied.map((name) => ({ name })) }, ...Object.entries(free).map(([name, dags]) => ({ name, dags: dags.map((d) => ({ name: d })) }))],
    cues, mergePins, settled: {}, error: null, now: 1000,
  };
  const S = { ...merge(laidOut(snap)), ledgers: ledgers ?? {} }, moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W: 1920, H: 1080, T: 1000 };
};
/** `sky` with `counts[state]` more Board tasks in each named state. */
const withTasks = (sky: ReturnType<typeof boardSky>, counts: Record<string, number>) => {
  for (const [state, n] of Object.entries(counts))
    for (let i = 0; i < n; i++) sky.S.flows.board.agents.push({ id: `${state}-${i}`, title: "t", state, model: "", labels: [] });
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

describe("a starting or terminal Board state", () => {
  const today = () => {
    const sky = boardSky();
    sky.S.flows.board.machine.states.find((s) => s.id === "done")!.final = true;
    const dot = (id: string, state: string) => ({ id, title: id, state, model: "", today: true });
    sky.S.today = { new: [dot("PROJ-1", "new"), dot("PROJ-2", "new")], done: [dot("PROJ-3", "done"), dot("PROJ-4", "done"), dot("PROJ-5", "done")] };
    return sky;
  };
  it("counts the day's arrivals on the Board and says so, orbiting those that settled on a terminal state", () => {
    const scene = build(today(), { kind: "board" }), on = (id: string) => scene.tasks.filter((k) => k.today && k.host === scene.galaxies[id]).map((k) => k.id);

    expect([scene.galaxies.new.n, scene.galaxies.done.n, scene.galaxies.review.n]).toEqual([2, 3, 0]);
    expect([scene.galaxies.new.today, scene.galaxies.done.today, scene.galaxies.review.today]).toEqual([2, 3, undefined]);
    expect(on("done")).toEqual(["PROJ-3", "PROJ-4", "PROJ-5"]);
  });
  it("orbits no arrival on a starting state, since each is drawn where it is now, yet counts them", () => {
    const sky = today(), scene = build(sky, { kind: "board" }), sun = build(sky, { kind: "state", id: "new" });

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
    const board = build(sky, { kind: "board" }), sun = build(sky, { kind: "state", id: "new" });
    const on = (id: string) => board.tasks.filter((k) => k.host === board.galaxies[id]).map((k) => k.id).sort();

    expect([on("new"), on("done")]).toEqual([[], ["PROJ-3", "PROJ-4", "PROJ-5", "PROJ-6"]]);
    expect([board.galaxies.new.n, board.galaxies.new.today, board.galaxies.done.n, board.galaxies.done.today]).toEqual([2, 2, 4, 3]);
    expect([sun.sun!.n, sun.sun!.today, sun.tasks.map((k) => k.id)]).toEqual([2, 2, []]);
  });
  it("keeps a task on a terminal state until midnight in America/Phoenix after it entered it, and one the server gave no time for", () => {
    // noon in America/Phoenix (UTC-7): 13 hours back is yesterday, inside a rolling day
    const sky = today(), now = Date.UTC(2026, 9, 10, 19) / 1000;
    sky.S.now = now;
    sky.S.keeps = { starmap: { keep: "midnight", hours: 24 }, kanban: { keep: "midnight", hours: 24 } };
    sky.S.flows.board.agents.push(
      { id: "PROJ-6", title: "PROJ-6", state: "done", model: "", entered: now - 13 * 3600 },
      { id: "PROJ-8", title: "PROJ-8", state: "done", model: "", entered: now - 11 * 3600 },
      { id: "PROJ-9", title: "PROJ-9", state: "done", model: "" },
      { id: "PROJ-10", title: "PROJ-10", state: "review", model: "", entered: now - 13 * 3600 },
    );
    const board = build(sky, { kind: "board" }), sun = build(sky, { kind: "state", id: "done" });
    const on = (id: string) => board.tasks.filter((k) => k.host === board.galaxies[id]).map((k) => k.id).sort();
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
    sky.S.today = { done: Array.from({ length: n }, (_, i) => ({ id: `PROJ-${i}`, title: "t", state: "done", model: "", today: true })) };
    return build(sky, { kind: "board" });
  };
  it("packs a crowded state's tasks into its band, dots and rings no closer than 2.5 apart, whatever the count", () => {
    const scene = withDone(376), done = scene.tasks.filter((k) => k.host === scene.galaxies.done), radii = scene.galaxies.done.rings!, r = scene.galaxies.done.r;
    const perRing = radii.map((R) => done.filter((k) => k.R === R).length);

    expect(done).toHaveLength(376);
    expect(radii[0]).toBe(r + 14);
    expect(radii[radii.length - 1]).toBeLessThanOrEqual(r + 38 + 1e-6);
    radii.slice(1).forEach((R, i) => expect(R - radii[i]).toBeGreaterThanOrEqual(2.5 - 1e-9));
    radii.forEach((R, i) => expect((2 * Math.PI * R) / perRing[i]).toBeGreaterThanOrEqual(2.5 - 1e-9));
  });
  it("keeps one footprint for a quiet state and a busy one", () => {
    const quiet = withDone(5), busy = withDone(376), r = quiet.galaxies.done.r;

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
    const quiet = withTasks(boardSky(), { ready: 2 }), busy = withTasks(boardSky(), { ready: 150, done: 400 });
    const at = (s: Scene) => ({ w: s.w, px: s.px, places: Object.fromEntries(Object.entries(s.galaxies).map(([id, g]) => [id, [g.x, g.y, g.r, g.R]])) });
    const first = at(build(busy, { kind: "board" })), other = at(build(quiet, { kind: "board" }));

    expect(at(build(busy, { kind: "board" }))).toEqual(first);
    expect(at(build(quiet, { kind: "board" }))).toEqual(other);
    expect(other).toEqual(first);
  });
  it("lays a Board out the same at every Admin text size, the names kept clear at the largest", () => {
    const at = (scale: number) => {
      const s = build({ ...boardSky(), scale }, { kind: "board" });
      return { w: s.w, places: Object.fromEntries(Object.entries(s.galaxies).map(([id, g]) => [id, [g.x, g.y, g.r, g.R]])) };
    };

    expect(at(85)).toEqual(at(150));
    expect(at(100)).toEqual(at(150));
  });
  it("carries each state's place, and the sky's width, as the renderer eases them", () => {
    const sky = withTasks(boardSky(), { ready: 150, done: 400 }), full = build(sky, { kind: "board" });
    const shown = build({ ...sky, ease: (key: string, v: number) => (key.endsWith(".r") ? v / 2 : key === "done.x" ? v + 100 : key === "sky.w" ? v + 50 : v) }, { kind: "board" });

    expect(shown.galaxies.done.x).toBeCloseTo(full.galaxies.done.x + 100);
    expect(shown.w).toBeCloseTo(full.w + 50);
  });
  it("eases each state's footprint and where its paths end, so a new ring of tasks moves the ends instead of snapping them", () => {
    const sky = withTasks(boardSky(), { ready: 150, done: 400 }), full = build(sky, { kind: "board" });
    const shown = build({ ...sky, ease: (key: string, v: number) => (key.endsWith(".R") || key.endsWith(".edge") ? v + 30 : v) }, { kind: "board" });

    for (const id of Object.keys(full.galaxies)) expect(shown.galaxies[id].R).toBeCloseTo(full.galaxies[id].R + 30);
    for (const id of Object.keys(full.galaxies)) expect(shown.galaxies[id].edge).toBeCloseTo(full.galaxies[id].edge + 30);
  });
  it("places its states from their true sizes, so an eased radius never moves another state's target", () => {
    const sky = withTasks(boardSky(), { ready: 150, done: 400 }), full = build(sky, { kind: "board" });
    const shrunk = build({ ...sky, ease: (key: string, v: number) => (key.endsWith(".r") ? v / 2 : v) }, { kind: "board" });

    for (const id of Object.keys(full.galaxies)) expect([shrunk.galaxies[id].x, shrunk.galaxies[id].y]).toEqual([full.galaxies[id].x, full.galaxies[id].y]);
    expect(shrunk.w).toBe(full.w);
  });
  it("eases each path's bend in its two states' own frame, so the path rides its states and its ends stay on their rims", () => {
    const sky = withTasks(boardSky(), { ready: 150, done: 400 }), full = build(sky, { kind: "board" });
    const bent = build({ ...sky, ease: (key: string, v: number) => (key.endsWith(".v") ? v + 0.2 : v) }, { kind: "board" });
    const paths = (s: typeof full) => s.bEdges.filter((e) => !e.loop) as unknown as (Curve & { source: string; target: string })[];

    for (const [e, f] of paths(bent).map((e, i) => [e, paths(full)[i]] as const)) {
      const a = bent.galaxies[e.source], b = bent.galaxies[e.target], dx = b.x - a.x, dy = b.y - a.y;
      expect([e.c.x, e.c.y]).toEqual([expect.closeTo(f.c.x - 0.2 * dy, 6), expect.closeTo(f.c.y + 0.2 * dx, 6)]);
      expect(Math.hypot(e.p0.x - a.x, e.p0.y - a.y)).toBeCloseTo(a.edge, 6);
      expect(Math.hypot(e.p1.x - b.x, e.p1.y - b.y)).toBeCloseTo(b.edge, 6);
    }
  });
});

describe("a Board with DAGs in its snapshot", () => {
  const loaded = () => {
    const sky = boardSky({ writes: { alpha: ["CLAIM"], beta: ["CLAIM", "MERGED"] }, cues: [cue("healthcheck", "MERGED", "done")], launches: ["pr-launcher"], free: { Ops: ["free-a", "free-b"] } });
    sky.S.writers.REVIEW = [{ actor: "operator", trigger: "ui" }];
    return sky;
  };

  it("draws no DAG body, fold, tether or group, whatever the DAGs write, are cued by or launch", () => {
    const scene = build(loaded(), { kind: "board" });

    expect([Object.keys(scene.stars), scene.groups]).toEqual([[], []]);
  });

  it("lays the Board out as it does with no DAG at all", () => {
    const at = (scene: Scene) => Object.values(scene.galaxies).map((g) => [g.id, g.x, g.y, g.r]);

    expect(at(build(loaded(), { kind: "board" }))).toEqual(at(build(boardSky(), { kind: "board" })));
  });

  it("keeps the states and the paths between them, and carries on them only the writers that are no DAG", () => {
    const scene = build(loaded(), { kind: "board" }), writers = (event: string) => edgeOf(scene, event).writers;

    expect(scene.bEdges.map((e) => e.event)).toEqual(build(boardSky(), { kind: "board" }).bEdges.map((e) => e.event));
    expect([writers("CLAIM"), writers("MERGED")]).toEqual([[], []]);
    expect(writers("REVIEW")).toEqual([{ actor: "operator", trigger: "ui", event: "REVIEW" }]);
  });
});

describe("Board paths", () => {
  /** The Board's layout, as the server sends it, with every state a set distance from the next: a canvas picks the line count that fits it. */
  const levels = (snap: Snapshot): Snapshot["layout"] => {
    const [one] = layoutOf(snap), tall = { ...one, lines: 2, width: one.width / 2, height: one.height * 2, zoom: one.zoom * 2 };
    return [one, { ...tall, states: one.states.map((p, i) => ({ ...p, x: 100 + (i % 2) * 300, y: 100 + Math.floor(i / 2) * 200 })), paths: [] }];
  };
  const place = (W: number, H: number) => build(savedBoardSky(W, H, (snap) => { snap.layout = levels(snap); }), { kind: "board" });

  it("places each state, sun and path on the layout the server sent, with no search of its own", () => {
    const sky = savedBoardSky(1920, 1080), [level] = sky.S.layout, scene = build(sky, { kind: "board" }), g = scene.galaxies, [a, b] = level.states;

    expect(Object.keys(g).sort()).toEqual(level.states.map((p) => p.id).sort());
    // the layout is moved as a whole to the middle of the sky, so what lies between two states is the layout's
    expect([g[b.id].x - g[a.id].x, g[b.id].y - g[a.id].y]).toEqual([expect.closeTo(b.x - a.x, 6), expect.closeTo(b.y - a.y, 6)]);
    for (const p of level.states) expect([g[p.id].r, g[p.id].R]).toEqual([p.r, p.R]);
    for (const e of scene.bEdges) {
      const [from, bend] = [level.states.find((p) => p.id === e.source)!, level.paths.find((q) => q.source === e.source && q.target === e.target)!.bends[1]];
      expect([e.c!.x - g[e.source].x, e.c!.y - g[e.source].y]).toEqual([expect.closeTo(bend.x - from.x, 6), expect.closeTo(bend.y - from.y, 6)]);
    }
  });

  it("takes the line count whose zoom best fits its canvas: a wide canvas the one line, a tall one the two", () => {
    // the two-line level holds no paths, so which was taken shows in the paths drawn
    expect(place(1920, 1080).bEdges.length).toBeGreaterThan(0);
    expect(place(600, 1400).bEdges).toHaveLength(0);
  });

  it("takes the layout made for the canvas shape nearest its own", () => {
    // the square layout holds no paths, so which shape was taken shows in the paths drawn
    const shaped = (W: number, H: number) => build(savedBoardSky(W, H, (snap) => { const [one] = layoutOf(snap); snap.layout = [one, { ...one, shape: 1, paths: [] }]; }), { kind: "board" });
    expect(shaped(1920, 1080).bEdges.length).toBeGreaterThan(0);
    expect(shaped(1000, 900).bEdges).toHaveLength(0);
  });

  it("prints each state's name from the layout and its count as it stands", () => {
    const sky = savedBoardSky(1920, 1080), scene = build(sky, { kind: "board" });

    for (const g of Object.values(scene.galaxies)) {
      const lines = sky.S.layout[0].states.find((p) => p.id === g.id)!.lines;
      expect(g.text.map((l) => l.text)).toEqual(lines.map((l) => (l.sub ? tally(g) : l.text)));
    }
  });

  it("draws no Board before the server has laid it out", () => {
    expect(Object.keys(build(savedBoardSky(1920, 1080, (snap) => { snap.layout = []; }), { kind: "board" }).galaxies)).toEqual([]);
  });

  it("merge every event between two states into one path per direction, carrying each event's writers", () => {
    const sky = savedBoardSky(1920, 1080, (snap) => {
      const m = snap.flows[0].machine;
      m.transitions.push({ source: "new", target: "waiting", event: "new_waiting_deps" });
      m.writers = { new_waiting: [{ actor: "a", trigger: "temporal" }], new_waiting_deps: [{ actor: "b", trigger: "temporal" }] };
    }), scene = build(sky, { kind: "board" });
    const pair = (s: string, t: string) => scene.bEdges.filter((e) => e.source === s && e.target === t);

    expect(pair("new", "waiting")).toHaveLength(1);
    expect(pair("new", "waiting")[0].events).toEqual(["new_waiting", "new_waiting_deps"]);
    expect(pair("new", "waiting")[0].event).toBe("new_waiting · new_waiting_deps");
    expect(pair("new", "waiting")[0].writers).toEqual([{ actor: "a", trigger: "temporal", event: "new_waiting" }, { actor: "b", trigger: "temporal", event: "new_waiting_deps" }]);
    expect([pair("ready", "waiting").length, pair("waiting", "ready").length]).toEqual([1, 1]);
  });
});

describe("the room between Board states", () => {
  const apart = (scene: ReturnType<typeof build>) => {
    const gs = Object.values(scene.galaxies), short: string[] = [];
    const px = scene.w / (0.94 * 1920);
    for (const a of gs) for (const b of gs) if (a.x < b.x && Math.abs(a.y - b.y) < a.R + b.R + 16 * px && b.x - b.R - (a.x + a.R) < 16 * px - 1e-6) short.push(`${a.id}/${b.id}`);
    return short;
  };
  const busy = (patch: (snap: Snapshot) => void = () => {}) => savedBoardSky(1920, 1080, (snap) => {
    snap.flows[0].agents = Object.entries({ ready: 90, waiting: 60, in_progress: 40, done: 90, review: 20 }).flatMap(([state, n]) => Array.from({ length: n }, (_, i) => ({ id: `${state}-${i}`, title: "t", state, model: "", labels: [] })));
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
  const placed = (state: string, steps: [event: string, at: number][]) => ({ id: "PROJ-1", title: "t", state, model: "", task: "PROJ-1", active: steps.at(-1)![1], trail: steps.map(([event, at]) => ({ state, event, at })) });
  const snap: Snapshot = {
    graphs: ["board", "in-progress", "triaging-cr-reviews"],
    flows: [
      { name: "board", agents: [{ id: "PROJ-1", title: "t", state: "in_progress", model: "", labels: [] }], machine: machine(["ready", "in_progress", "review", "needs_attention"], {
        transitions: [
          { source: "ready", target: "in_progress", event: "CLAIM" },
          { source: "in_progress", target: "review", event: "REVIEW" },
          { source: "in_progress", target: "needs_attention", event: "DEFER" },
        ],
        submachines: [{ state: "in_progress", machine: "in-progress", exits: { review_recorded: "REVIEW", needs_attention: "DEFER" }, parent: "board", when: "" }],
      }) },
      { name: "in-progress", agents: [placed("worktree_ready", [["WORKTREE", 800], ["BACK", 980]])], machine: machine(["worktree_ready", "pr_opened"]) },
      { name: "triaging-cr-reviews", agents: [placed("fetch", [["OPEN", 900]])], machine: machine(["fetch", "reply"]) },
    ],
    dags: [], domains: [], settled: {}, error: null, now: 1000,
  };
  const moves = new Moves();
  moves.observe(merge(laidOut(snap)), 1000);
  if (!opened.length) return { S: merge(laidOut(snap)), moves, W: 1920, H: 1080, T: 1000 };
  const flows = snap.flows.map((f) => (f.name === "triaging-cr-reviews" ? { ...f, agents: [placed("fetch", [["OPEN", 900], ...opened])] } : f));
  const S = merge(laidOut({ ...snap, flows }));
  moves.observe(S, 1010);
  if (returned === undefined) return { S, moves, W: 1920, H: 1080, T: 1010 };
  moves.resync();
  const back = merge(laidOut({ ...snap, flows: flows.map((f) => (f.name === "in-progress" ? { ...f, agents: [placed("worktree_ready", [["WORKTREE", 800], ["BACK", 980], ["RETURN", returned]])] } : f)) }));
  moves.observe(back, 1030);
  return { S: back, moves, W: 1920, H: 1080, T: 1030 };
};

describe("the In Progress state level's machine ledger top", () => {
  const at = (W: number, H: number, scale = 100) => build({ ...inProgressSky(), W, H, scale }, { kind: "state", id: "in_progress" });

  it("draws the in-progress machine across the top, its states, flow lines and tasks placed in the canvas", () => {
    const { top, mStates, mEdges, machineTasks } = at(1350, 900);
    expect([top?.machine, Object.keys(mStates)]).toEqual(["in-progress", ["worktree_ready", "pr_opened"]]);
    expect(machineTasks.map((t) => [t.id, t.machine])).toEqual([["PROJ-1", "in-progress"]]);
    expect(mEdges).toEqual([]);
    for (const s of Object.values(mStates)) expect([s.x > 0 && s.x < 1350, s.y > 0 && s.y < top!.hdrB]).toEqual([true, true]);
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

describe("the In Progress state level", () => {
  const sky = inProgressSky(), scene = build(sky, { kind: "state", id: "in_progress" });

  it("puts a task where the page found it until it moves, then on the machine it moved in", () => {
    const moved = build(inProgressSky([["OPEN", 1005]]), { kind: "state", id: "in_progress" });

    expect([700, 1000].map((t) => scene.hostAt!("PROJ-1", t))).toEqual(["in-progress", "in-progress"]);
    expect([1000, 1010].map((t) => moved.hostAt!("PROJ-1", t))).toEqual(["in-progress", "triaging-cr-reviews"]);
  });

  it("after a resync, puts a task where the new read finds it, not where a step played before it put it", () => {
    const back = build(inProgressSky([["OPEN", 1005]], 1020), { kind: "state", id: "in_progress" });

    expect(back.hostAt!("PROJ-1", 1030)).toBe("in-progress");
  });

  it("joins the primary and a skill machine by one path each way, rim to rim", () => {
    const [pivot, skill] = scene.planets, dist = (a: Pt, b: { x: number; y: number }) => Math.hypot(a.x - b.x, a.y - b.y);
    const [out, back] = scene.hops;

    expect([pivot.name, skill.name]).toEqual(["in-progress", "triaging-cr-reviews"]);
    expect([out.from, out.to, out.back, back.from, back.to, back.back]).toEqual(["in-progress", "triaging-cr-reviews", false, "triaging-cr-reviews", "in-progress", true]);
    expect(dist(out.p0, pivot)).toBeCloseTo(pivot.rim!);
    expect(dist(out.p1, skill)).toBeCloseTo(skill.rim!);
    expect([back.p0, back.p1]).toEqual([out.p1, out.p0]);
  });

  it("sends each exit its SUBFLOW declares to the Board state its event moves to, and enters from the state that claims it", () => {
    const declared = Object.values(sky.S.board.machine.submachines![0].exits), target = (event: string) => scene.exits.find((x) => x.event === event)?.target;

    expect(declared.map(target)).toEqual(["review", "needs_attention"]);
    expect(scene.entries.map((x) => x.source)).toEqual(["ready"]);
  });
});

// In Progress has a branch (so it is the taller top); audit is entered from it, scan from audit, lint from scan, and `lonely` from nothing but In Progress.
const nestedSky = () => {
  const derived = (name: string, parent: string | null, chain: string[], m: Machine, agents: Snapshot["flows"][number]["agents"] = []): Snapshot["flows"][number] => ({
    name, agents, machine: m, parent, chain, depth: parent === null ? 0 : chain.length + 1, nested: [], ties: [], last: null, stuck: null,
  });
  const chain = (ids: string[]) => machine(ids, { transitions: ids.slice(1).map((t, i) => ({ source: ids[i], target: t, event: t.toUpperCase() })) });
  const branched = machine(["a", "b", "c", "d"], { transitions: [["a", "b"], ["a", "c"], ["b", "d"], ["c", "d"]].map(([source, target]) => ({ source, target, event: target.toUpperCase() })) });
  const snap: Snapshot = {
    graphs: ["board", "in-progress", "audit", "scan", "lint", "lonely", "runs"],
    flows: [
      { name: "board", agents: [], machine: machine(["ready", "in_progress"], { submachines: [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }] }) },
      derived("in-progress", null, [], branched),
      derived("audit", "in-progress", [], chain(["x", "y"])),
      derived("scan", "audit", ["audit"], chain(["x", "y"])),
      derived("lint", "scan", ["audit", "scan"], chain(["x", "y"])),
      derived("lonely", "in-progress", [], chain(["x", "y"])),
    ],
    dags: [], domains: [], settled: {}, error: null, now: 1000,
  };
  const S = merge(laidOut(snap)), moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W: 1350, H: 900, T: 1000, host: "in_progress" };
};

describe("a machine opened from a row", () => {
  const at = (flow: string) => build(nestedSky(), { kind: "machine", flow });

  it("takes the top, drawn at the height of the In Progress machine whatever its own flow", () => {
    const ip = build(nestedSky(), { kind: "state", id: "in_progress" }).top!, audit = at("audit").top!;

    expect([audit.machine, audit.nodes.map((n) => n.id)]).toEqual(["audit", ["x", "y"]]);
    expect(audit.hdrB).toBe(ip.hdrB);
    expect(at("lint").top!.hdrB).toBe(ip.hdrB);
  });

  it("makes the machines entered from it the rows, and a machine with none has no rows", () => {
    expect([at("audit"), at("scan"), at("lint"), at("lonely")].map((sc) => sc.top!.rows.map((r) => r.name))).toEqual([["scan"], ["lint"], [], []]);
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
    S.S.flows["in-progress"].machine.transitions.push({ source: "pr_opened", target: "pr_opened", event: "PR_UPDATED" }, { source: "pr_opened", target: "pr_opened", event: "REVIEWED" });
    return S;
  };

  it("lists each on the state instead of drawing a loop, on a machine level and a state level", () => {
    const inMachine = build(stays(), { kind: "machine", flow: "in-progress" }), inState = build(stays(), { kind: "state", id: "in_progress" });
    const primary = inState.planets.find((p) => p.primary)!;

    expect(inMachine.mStates.pr_opened.loops).toEqual(["PR_UPDATED", "REVIEWED"]);
    expect(primary.states.pr_opened.loops).toEqual(["PR_UPDATED", "REVIEWED"]);
    expect(inMachine.mStates.worktree_ready.loops).toEqual([]);
  });
});

// In Progress opens into its primary machine and `skills` more. The primary's pr_opened and every third skill's `reading` hold a sub-state that opens
// a child machine. PROJ-1 sits in pr_opened, PROJ-2 works skill-00, PROJ-3 is in the primary outside any sub-state, PROJ-4 is in Ready.
const moonSky = (skills = 2, W = 1920, H = 1080, ties: { writes?: Record<string, string[]>; cues?: Cue[]; launches?: Record<string, string>; busy?: number } = {}) => {
  const { writes = {}, cues = [], launches = {}, busy = 0 } = ties, writers: Record<string, { actor: string; trigger: string }[]> = {};
  for (const [name, events] of Object.entries(writes)) for (const e of events) (writers[e] ||= []).push({ actor: name, trigger: "temporal" });
  const tied = [...new Set([...Object.keys(writes), ...cues.map((c) => c.dag), ...Object.keys(launches)])];
  const names = Array.from({ length: skills }, (_, i) => `skill-${String(i).padStart(2, "0")}`);
  const session = (task: string, state: string, active: number) => ({ id: `${task}-${state}`, title: "t", state, model: "", task, active });
  const link = (state: string, parent: string) => ({ state, machine: "running-skill-evals", exits: {}, parent, when: "it reads" });
  // `busy` more tasks work the first twelve skills, dealt round in turn
  const extra = Array.from({ length: busy }, (_, i) => `TASK-${10 + i}`);
  const snap: Snapshot = {
    graphs: ["board", "in-progress", "triaging-cr-reviews", "running-skill-evals", ...names, "runs"],
    flows: [
      { name: "board", agents: ["PROJ-1", "PROJ-2", "PROJ-3", ...extra].map((id) => ({ id, title: "t", state: "in_progress", model: "", labels: [] })).concat([{ id: "PROJ-4", title: "t", state: "review", model: "", labels: [] }]),
        machine: machine(["ready", "in_progress", "review"], {
          transitions: [{ source: "ready", target: "in_progress", event: "CLAIM" }, { source: "in_progress", target: "review", event: "REVIEW" }],
          submachines: [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }],
          writers, launches: Object.fromEntries(Object.entries(launches).map(([d, flow]) => [d, { skill: "delivering", machine: flow }])),
        }) },
      { name: "in-progress", agents: [session("PROJ-1", "pr_opened", 900), session("PROJ-3", "worktree_ready", 950)], machine: machine(["worktree_ready", "pr_opened"], {
        submachines: [{ state: "pr_opened", machine: "triaging-cr-reviews", exits: {}, parent: "in-progress", when: "a PR is open" }],
      }) },
      { name: "triaging-cr-reviews", agents: [], machine: machine(["fetch", "reply"]) },
      { name: "running-skill-evals", agents: [], machine: machine(["run", "score"]) },
      ...names.map((name, i) => ({ name, agents: [...(i ? [] : [session("PROJ-2", "writing", 980)]), ...extra.filter((_, j) => j % 12 === i).map((t) => session(t, "writing", 980))], machine: machine(["reading", "writing"], { submachines: i % 3 === 0 ? [link("reading", name)] : [] }) })),
    ],
    dags: tied.map((n) => dag(n, [["run", []]])), domains: [{ name: "Board", dags: tied.map((name) => ({ name })) }], cues, settled: {}, error: null, now: 1000,
  };
  const S = merge(laidOut(snap)), moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W, H, T: 1000 };
};

describe("a Board state's machines", () => {
  const board = (skills: number) => build(moonSky(skills), { kind: "board" });

  it("holds the state at one size, whether it opens into two machines or twenty", () => {
    const base = board(2).galaxies.in_progress, stress = board(20).galaxies.in_progress;

    // twenty machines may crowd the zoom down and the sun up to hold its name: what stands past the sun stays
    expect(stress.R - stress.r).toBeCloseTo(base.R - base.r);
    expect(stress.edge - stress.r).toBeCloseTo(base.edge - base.r);
  });

  it("counts every task of a state on the state, wherever it orbits", () => {
    expect(board(4).galaxies.in_progress.n).toBe(3);
  });
});

describe("the state level's lifecycle moons", () => {
  const level = (skills: number) => build(moonSky(skills), { kind: "state", id: "in_progress" });
  const moonsOf = (scene: Scene) => scene.planets.filter((p) => p.moon && !p.pager);
  /** The quarter of the ring a moon sits in, from the primary: right or left, upper or lower. */
  const quarter = (scene: Scene, m: Pt) => [Math.sign(m.x - scene.pivot!.x), Math.sign(m.y - scene.pivot!.y)];

  it("sets the skill machines round the primary, alternating right and left, then upper and lower", () => {
    const scene = level(6);

    expect(scene.planets[0]).toBe(scene.pivot);
    expect(moonsOf(scene).map((m) => [m.name, ...quarter(scene, m)])).toEqual([
      ["skill-00", 1, -1], ["skill-01", -1, -1], ["skill-02", 1, 1], ["skill-03", -1, 1], ["skill-04", 1, -1], ["skill-05", -1, -1],
    ]);
  });

  it("stacks each quarter's rows from the band beside the primary out to four-fifths of one ring, however many machines there are", () => {
    for (const n of [2, 20]) {
      const scene = level(n), pivot = scene.pivot!, moons = moonsOf(scene), ring = Math.hypot(moons[0].x - pivot.x, moons[0].y - pivot.y);

      for (const m of moons) {
        expect(Math.hypot(m.x - pivot.x, m.y - pivot.y)).toBeCloseTo(ring);
        expect(Math.abs(m.y - pivot.y)).toBeGreaterThan(pivot.rim! + 70);
        expect(Math.abs(m.y - pivot.y)).toBeLessThanOrEqual(0.8 * ring + 1);
      }
      for (const q of [[1, -1], [-1, -1], [1, 1], [-1, 1]]) {
        const rows = moons.filter((m) => quarter(scene, m).join() === q.join()).sort((a, b) => Math.abs(a.y - pivot.y) - Math.abs(b.y - pivot.y));
        rows.forEach((m, i) => { if (i) expect(Math.abs(m.y - rows[i - 1].y)).toBeGreaterThanOrEqual(m.rim! + rows[i - 1].rim!); });
      }
    }
  });

  it("grows the ring until every quarter's rows fit", () => {
    const ring = (n: number) => { const s = level(n), m = moonsOf(s)[0]; return Math.hypot(m.x - s.pivot!.x, m.y - s.pivot!.y); };

    expect(ring(20)).toBeGreaterThan(ring(2));
  });

  // the view fits the level's frame on every snapshot, so a frame that changed with the page would move the primary on screen
  it("keeps the primary, related DAGs and the level's frame fixed while its stressed machine page changes", () => {
    const fixture = moonSky(20, 1920, 1080, { writes: { claimer: ["CLAIM"], reviewer: ["REVIEW"] } });
    const page = (at: number) => build({ ...fixture, pages: { in_progress: at } }, { kind: "state", id: "in_progress" });
    const first = page(0), second = page(1), at = (scene: Scene) => ({
      box: scene.box,
      pivot: [scene.pivot!.x, scene.pivot!.y],
      dags: Object.fromEntries(Object.entries(scene.stars).map(([id, s]) => [id, [s.x, s.y]])),
    });

    expect(second.planets.filter((p) => p.moon).map((p) => p.name)).not.toEqual(first.planets.filter((p) => p.moon).map((p) => p.name));
    expect(first.planets.filter((p) => p.pager).map((p) => p.name)).toEqual(["‹ 2/2", "2/2 ›"]);
    expect(second.planets.filter((p) => p.pager).map((p) => p.name)).toEqual(["‹ 1/2", "1/2 ›"]);
    expect(at(second)).toEqual(at(first));
  });

  it("frames the level to what it draws, the pager nodes included, with no margin of its own", () => {
    for (const n of [2, 20]) {
      const scene = level(n), pivot = scene.pivot!, ring = Math.hypot(moonsOf(scene)[0].x - pivot.x, moonsOf(scene)[0].y - pivot.y);

      expect(scene.box![2] - pivot.x).toBeLessThan(ring + 260);
      for (const p of scene.planets.filter((p) => p.pager)) expect(scene.box![3]).toBeGreaterThanOrEqual(p.y + p.rim!);
    }
  });

  it("pages with two machine nodes on the bottom of the ring, back on the left and forward on the right", () => {
    const scene = level(20), pivot = scene.pivot!, ring = Math.hypot(moonsOf(scene)[0].x - pivot.x, moonsOf(scene)[0].y - pivot.y), [back, forward] = scene.planets.filter((p) => p.pager);

    expect([back.pager!.d, forward.pager!.d, back.R, forward.R]).toEqual([-1, 1, 9, 9]);
    for (const p of [back, forward]) {
      expect(Math.hypot(p.x - pivot.x, p.y - pivot.y)).toBeCloseTo(ring);
      expect(p.y).toBeGreaterThan(Math.max(...moonsOf(scene).map((o) => o.y)));
    }
    expect([back.x - pivot.x, back.y]).toEqual([pivot.x - forward.x, forward.y]);
    expect(forward.x - back.x).toBeGreaterThanOrEqual(back.rim! + forward.rim!);
  });
});

describe("the state level's sub-state chains", () => {
  const scene = build(moonSky(4), { kind: "state", id: "in_progress" }), pivot = scene.pivot!;
  const moon = (name: string) => scene.planets.find((p) => p.name === name)!;
  const chainOf = (name: string) => scene.planets.filter((p) => p.subState && p.machine === name);

  it("chains a skill machine's sub-states outward from its moon along its row, and names the chain past it", () => {
    const m = moon("skill-00"), [b] = chainOf("skill-00"), out = Math.sign(m.x - pivot.x);

    expect([b.state, b.flow, b.y, (b.x - m.x) * out > 0]).toEqual(["reading", "running-skill-evals", m.y, true]);
    expect(Math.abs(b.x - m.x)).toBeGreaterThanOrEqual(m.rim! + b.rim!);
    expect(m.chain).toEqual([b]);
    expect(m.label).toBe("skill-00 › reading");
  });

  it("gives a machine with no sub-state no chain and no label, and draws the primary's own sub-state as no chain", () => {
    expect([chainOf("skill-01"), moon("skill-01").label, chainOf("in-progress")]).toEqual([[], undefined, []]);
  });

  it("boxes the level past the end of the longest chain label, so no label reaches the Board paths drawn at the screen edge", () => {
    const m = moon("skill-00"), [b] = chainOf("skill-00"), [x0, , x1] = scene.box!, out = Math.sign(m.x - pivot.x);
    const labelEnd = b.x + out * (b.rim! + (textW(m.label!, 11.5) * scene.moonLH!) / 17);

    expect(out > 0 ? x1 : -x0).toBeGreaterThanOrEqual(out * labelEnd);
  });

  it("keeps a sub-state off the hops between machines", () => {
    expect(scene.hops.flatMap((h) => [h.from, h.to]).filter((n) => n.includes(">"))).toEqual([]);
  });
});

describe("the state level's tasks", () => {
  // PROJ-1 holds the primary's pr_opened (no body drawn for it), PROJ-2 reads skill-00 (a sub-state) and PROJ-3 writes skill-01 (no sub-state).
  const level = () => {
    const sky = moonSky(4), move = (task: string, flow: string, to: string, at: number) => ({ machine: flow, task, at, event: "MOVE", to, from: null });
    sky.moves.events.push(move("PROJ-1", "in-progress", "pr_opened", 900), move("PROJ-2", "skill-00", "reading", 920), move("PROJ-3", "skill-01", "writing", 940));
    return build(sky, { kind: "state", id: "in_progress" });
  };
  const hostsOf = (scene: Scene, id: string) => scene.tasks.filter((t) => t.id === id).map((t) => t.host.name);

  it("orbit the deepest body drawn: a sub-state, else the machine's moon, else the primary, with a place where the page found them and on each body visited since", () => {
    const scene = level();

    expect(["PROJ-1", "PROJ-2", "PROJ-3"].map((id) => scene.hostAt!(id, 1000))).toEqual(["in-progress", "skill-00>reading", "skill-01"]);
    expect([hostsOf(scene, "PROJ-1"), hostsOf(scene, "PROJ-2"), hostsOf(scene, "PROJ-3")]).toEqual([["in-progress"], ["skill-00", "skill-00>reading"], ["in-progress", "skill-01"]]);
  });

  it("widen a row to the orbits of the body they sit on", () => {
    const scene = level(), body = scene.planets.find((p) => p.name === "skill-00>reading")!;

    expect(body.rim).toBeGreaterThan(13);
    expect(scene.planets.find((p) => p.name === "skill-00")!.chain![0]).toBe(body);
  });
});

describe("a fold's level", () => {
  const fold = (path: [string, string] | null, event?: string): Level => ({ kind: "fold", event, dags: ["alpha", "beta", "delta"], crit: [], path });
  const cues: Cue[] = [
    { dag: "beta", event: "CLAIM", state: "in_progress", on: "each merge", resolves: "next" },
    { dag: "delta", event: "CLAIM", state: "in_progress", on: "each claim", resolves: "forced" },
    { dag: "beta", event: "MERGED", state: "done", on: "push to main", resolves: "next" },
  ];
  const sky = () => boardSky({ writes: { alpha: ["CLAIM"] }, cues, free: { Other: ["loose"] } });
  const ledger = (level = fold(["ready", "in_progress"], "CLAIM"), scale?: number) => build({ ...sky(), scale }, level);

  it("lays the event's DAGs as templates in one row, the DAG that writes it first and each cue after it", () => {
    const { stars } = ledger();

    expect(Object.keys(stars)).toEqual(["alpha", "beta", "delta"]);
    expect(stars.alpha.x).toBeLessThan(stars.beta.x);
    expect(stars.beta.x).toBeLessThan(stars.delta.x);
    expect(new Set(Object.values(stars).map((s) => s.y)).size).toBe(1);
  });

  it("runs the path between its two states with the event marked above the DAG that writes it", () => {
    const f = ledger().fold!, l = f.ledger!, alpha = ledger().stars.alpha;

    expect([f.a!.id, f.b!.id, f.a!.y === f.b!.y]).toEqual(["ready", "in_progress", true]);
    expect([l.event, l.mark.x, l.mark.y]).toEqual(["CLAIM", alpha.x, f.a!.y]);
    expect(l.mark.x).toBeGreaterThan(f.p0!.x);
    expect(l.mark.x).toBeLessThan(f.p1!.x);
  });

  it("marks the event mid-path when no DAG writes it, only cues", () => {
    const f = ledger(fold(["review", "done"], "MERGED")).fold!;

    expect(f.ledger!.mark.x).toBeCloseTo((f.p0!.x + f.p1!.x) / 2);
  });

  it("hangs the junction under the path's first state, level with the templates, and a cue bus below them", () => {
    const scene = ledger(), f = scene.fold!, l = f.ledger!, row = scene.stars.alpha;

    expect([l.J.x, l.J.y]).toEqual([f.a!.x, row.y]);
    expect(l.J.y).toBeGreaterThan(f.a!.y + f.a!.r);
    expect(l.bus).toBeGreaterThan(row.y + row.glyph.h / 2);
  });

  it("gives each template a caption cell that names its role and contract, side by side without overlap", () => {
    const scene = ledger(), cols = scene.fold!.ledger!.cols;

    expect(cols.map((c) => [c.dag, c.role, c.on, c.resolves])).toEqual([["alpha", "writer", "temporal", null], ["beta", "cue", "each merge", "next"], ["delta", "cue", "each claim", "forced"]]);
    cols.forEach((c, i) => {
      expect([c.x0 < scene.stars[c.dag].x, scene.stars[c.dag].x < c.x1]).toEqual([true, true]);
      if (i) expect(c.x0).toBeGreaterThanOrEqual(cols[i - 1].x1);
    });
  });

  it("opens from every Board transition a DAG writes or is cued by, MERGED or not", () => {
    const sk = sky(), src = { flows: [sk.S.board], cues: sk.S.cues };

    for (const [event, rows] of [["CLAIM", "task"], ["MERGED", "merge"]] as const) expect(build(sk, ledgerLevel(src, event)!).fold!.ledger).toMatchObject({ event, rows });
  });

  describe("a merge Ledger's rows", () => {
    const row = (key: string, at: number, over: Partial<LedgerRow> = {}): LedgerRow => ({ key, at, tasks: [`TASK-${at}`], sha: key.repeat(7), runs: {}, fails: {}, pinned: false, ...over });
    const rows = [row("c", 300), row("b", 200, { appliedBy: "c" }), row("a", 100, { appliedBy: "gone" }), row("z", 50, { appliedBy: null })];
    const merged = (list: LedgerRow[] = rows, scale?: number, mergePins?: LedgerRow[]) => {
      const sk = boardSky({ writes: { alpha: ["MERGED"] }, cues: cues.filter((c) => c.event === "MERGED"), ledgers: { MERGED: list }, mergePins });
      return build({ ...sk, scale }, fold(["review", "done"], "MERGED"));
    };

    it("hang a viewport under the cue bus, whole rows tall, and one cell template in each template's column", () => {
      const scene = merged(), l = scene.fold!.ledger!, g = l.grid!;

      expect(g.top).toBeGreaterThan(l.bus);
      expect([g.view / g.rh, g.view % g.rh]).toEqual([rows.length + 1, 0]);
      expect(g.cells.map((c) => c.dag)).toEqual(l.cols.map((c) => c.dag));
      g.cells.forEach((c, i) => expect([c.gx > l.cols[i].x0, c.tx < l.cols[i].x1, c.room > 0]).toEqual([true, true, true]));
    });

    it("draw the panel from the rows the occurrences subscription holds, a pin bump's row keeping its null appliedBy", async () => {
      const occurrence = (r: LedgerRow) => ({ ...r, sha: r.sha ?? null, pr: null, child: "appliedBy" in r, appliedBy: r.appliedBy ?? null, applies: null });
      const frame = (change: object) => `event: next\ndata: ${JSON.stringify({ data: { occurrences: change } })}\n\n`;
      const held = new TextEncoder().encode(`: ping\n\n${frame({ head: true, more: false, rows: rows.map(occurrence), mergeStrip: null, mergePins: [] })}`);
      const sent: { url: string; body: string }[] = [];
      const fetcher = async (url: string, init?: RequestInit) => {
        sent.push({ url, body: String(init?.body) });
        return new Response(new ReadableStream({ start: (c) => { c.enqueue(held); c.close(); } }));
      };
      const got = await new Promise<LedgerRow[]>((resolve) => {
        const { close } = openLedger("MERGED", { head: (page) => { close(); resolve(page.rows); }, rows: () => {} }, fetcher);
      });

      const g = merged(got).fold!.ledger!.grid!;

      expect(sent.map((r) => [r.url, JSON.parse(r.body).variables])).toEqual([["/graphql", { event: "MERGED" }]]);
      expect(got).toEqual(rows);
      expect(g.view / g.rh).toBe(rows.length + 1);
    });

    it("keep the left gutter wide enough for a row's time, task and title before the spine", () => {
      const g = merged().fold!.ledger!.grid!, bare = merged([]).fold!.ledger!;

      expect(g.label.w).toBeGreaterThan(150);
      expect(g.label.x + g.label.w).toBeLessThan(merged().fold!.ledger!.J.x);
      expect(bare.grid).toBeUndefined();
    });

    it("put the cross lane just past the spine", () => {
      expect(merged().fold!.ledger!.grid!.lane).toBeGreaterThan(merged().fold!.ledger!.J.x);
    });

    it("size the viewport to the rows that fit the level, however many are loaded, and grow the fit box to hold it", () => {
      const many = Array.from({ length: 80 }, (_, i) => row(`m${i}`, 1000 - i)), scene = merged(many), g = scene.fold!.ledger!.grid!;

      expect(g.view / g.rh).toBeLessThan(80);
      expect(g.view / g.rh).toBeGreaterThanOrEqual(1);
      expect(g.top + g.view + g.rh / 2).toBeLessThanOrEqual(scene.box![3]);
      expect(scene.box![3]).toBeLessThanOrEqual(scene.h);
    });

    it("reserve the 24-hour strip under the viewport, spine to the right margin, inside the fit box", () => {
      const scene = merged(), g = scene.fold!.ledger!.grid!, { u, F } = px(scene);

      expect([g.strip.x0, g.strip.x1]).toEqual([scene.fold!.ledger!.J.x, scene.w - 70 * u]);
      expect(g.strip.y).toBeCloseTo(g.top + g.view + 44 * F);
      expect(g.strip.y + g.strip.h / 2).toBeLessThanOrEqual(scene.box![3]);
    });

    describe("with merges pinned by an open failure", () => {
      const open = { runId: "r", step: "apply", startedAt: "", finishedAt: "", resolves: "forced" as const, resolved: null };
      const pin = (key: string, at: number) => row(key, at, { pinned: true, fails: { alpha: open } });

      it("add the band's pins and a gap to the viewport, which still holds every row and the footer", () => {
        const none = merged().fold!.ledger!.grid!, g = merged([row("c", 300), pin("b", 200), pin("a", 100), row("z", 50)]).fold!.ledger!.grid!;

        expect([none.pins, g.pins]).toEqual([0, 2]);
        expect(g.view).toBeCloseTo(none.view + g.gap);
        expect(g.gap).toBeGreaterThan(0);
      });

      it("count a pin the head left out, and show no more than half the viewport's rows", () => {
        const out = merged(rows, undefined, [pin("old", 10)]).fold!.ledger!.grid!;
        const many = Array.from({ length: 80 }, (_, i) => pin(`m${i}`, 1000 - i)), full = merged(many).fold!.ledger!.grid!;

        expect(out.pins).toBe(1);
        expect(out.view).toBeCloseTo(merged().fold!.ledger!.grid!.view + out.rh + out.gap);
        expect(full.pins).toBe(full.cap);
        expect(full.cap).toBeLessThanOrEqual(Math.max(1, Math.floor(full.view / full.rh / 2)));
      });
    });

    // the approved mockup (starpulse#95, view C) lays the Ledger out in screen pixels: u world units a pixel, F one at the reader's text size
    const px = (scene: Scene, scale = 100) => ({ u: scene.w / 1920, F: (scene.w / 1920) * (scale / 100) });

    it("lay the path, the gutter and the columns out in the mockup's proportions", () => {
      for (const scale of [100, 150]) {
        const scene = merged(rows, scale), f = scene.fold!, l = f.ledger!, g = l.grid!, { u, F } = px(scene, scale), lt = Math.min(340 * F, 0.26 * scene.w);

        expect([f.a!.x, l.J.x, f.a!.y, f.a!.r]).toEqual([64 * u + lt, 64 * u + lt, 62 * F, 22 * u]);
        expect(f.b!.x).toBeCloseTo(scene.w - 40 * u - 60 * F);
        expect(l.cols[0].x0).toBeCloseTo(l.J.x + 46 * F);
        expect(l.cols.at(-1)!.x1).toBeCloseTo(scene.w - 70 * u);
        expect([g.label.x, g.label.w]).toEqual([64 * u, lt - 10 * u]);
        // a one-step template is a single node 5 px in radius, so the tallest template here is 10 px
        expect(l.J.y).toBeCloseTo(f.a!.y + 64 * F + 5 * u);
      }
    });

    it("hang each row's mini graph under its template, rows the mockup's 60 px tall at least", () => {
      for (const scale of [100, 200]) {
        const scene = merged(rows, scale), l = scene.fold!.ledger!, g = l.grid!, { u, F } = px(scene, scale);

        expect(g.cells.map((c) => c.gx)).toEqual(l.cols.map((c) => scene.stars[c.dag].x));
        expect(g.rh).toBeCloseTo(Math.max(60 * u, 34 * F));
      }
    });

    it("scale a wide fan's template and mini graph to the mockup's apply-on-merge, and grow the rows to hold the mini", () => {
      const sk = boardSky({ writes: { alpha: ["MERGED"] }, cues: cues.filter((c) => c.event === "MERGED"), ledgers: { MERGED: rows } });
      sk.S.dagBy.beta.steps = [{ name: "r", depends: [], status: "succeeded", kind: null, precondition: null, lock: null, last: [] as [] }, ...Array.from({ length: 9 }, (_, i) => ({ name: `s${i}`, depends: ["r"], status: "succeeded" as const, kind: null, precondition: null, lock: null, last: [] as [] })), { name: "z", depends: Array.from({ length: 9 }, (_, i) => `s${i}`), status: "succeeded", kind: null, precondition: null, lock: null, last: [] as [] }];
      const scene = build(sk, fold(["review", "done"], "MERGED")), g = scene.fold!.ledger!.grid!, { u } = px(scene), fan = glyph(sk.S.dagBy.beta), cell = g.cells[1];

      expect([fan.w, fan.h]).toEqual([56, 144]);
      expect(scene.stars.beta.glyph.h).toBeCloseTo(104 * u);
      expect(scene.stars.beta.glyph.h * cell.ms).toBeCloseTo(43 * u);
      expect(g.rh).toBeCloseTo(43 * u + 2 * g.nr + 12 * u);
    });

    it("is loading, with no grid, until the stream's first page arrives, and not once an empty page has", () => {
      const sky = (ledgers: Record<string, LedgerRow[]>) => boardSky({ writes: { alpha: ["MERGED"] }, cues: cues.filter((c) => c.event === "MERGED"), ledgers });
      const led = (ledgers: Record<string, LedgerRow[]>) => build(sky(ledgers), fold(["review", "done"], "MERGED")).fold!.ledger!;

      expect([led({}).loading, led({}).grid]).toEqual([true, undefined]);
      expect([led({ MERGED: [] }).loading, led({ MERGED: rows }).loading]).toEqual([false, false]);
    });

    it("never loads for a task event's Ledger, which holds no merge rows", () => {
      const sk = boardSky({ writes: { alpha: ["CLAIM"] }, cues });

      expect(build(sk, fold(["ready", "in_progress"], "CLAIM")).fold!.ledger!.loading).toBe(false);
    });

    it("draws a task event's Ledger with no rows even when merges are loaded", () => {
      const sk = boardSky({ writes: { alpha: ["CLAIM"] }, cues, ledgers: { MERGED: rows } });

      expect(build(sk, fold(["ready", "in_progress"], "CLAIM")).fold!.ledger!.grid).toBeUndefined();
    });
  });

  it("gives a merge's Ledger rows of merges and any other event's rows of tasks", () => {
    expect([ledger().fold!.ledger!.rows, ledger(fold(["review", "done"], "MERGED")).fold!.ledger!.rows]).toEqual(["task", "merge"]);
  });

  it("frames the path ends and every template", () => {
    const scene = ledger(), [x0, y0, x1, y1] = scene.box!, f = scene.fold!;

    for (const s of Object.values(scene.stars)) expect([s.x > x0, s.x < x1, s.y > y0, s.y < y1]).toEqual([true, true, true, true]);
    expect([f.a!.x - f.a!.r > x0, f.b!.x + f.b!.r < x1, f.ledger!.bus < y1]).toEqual([true, true, true]);
  });

  it("leaves the gutter its junction's label needs, wider as the text scale grows, and still keeps the cells apart", () => {
    const at = (scale: number) => ledger(undefined, scale).fold!;

    expect(at(150).a!.x).toBeGreaterThan(at(100).a!.x);
    at(150).ledger!.cols.forEach((c, i, cols) => i && expect(c.x0).toBeGreaterThanOrEqual(cols[i - 1].x1));
  });

  it("lays DAGs that sit beside one state in a row, with no path or Ledger drawn", () => {
    const scene = ledger(fold(null)), f = scene.fold!;

    expect([f.a, f.b, f.ledger]).toEqual([undefined, undefined, undefined]);
    expect(Object.keys(scene.stars)).toEqual(["alpha", "beta", "delta"]);
  });
});

describe("a Board drawn again", () => {
  const geom = (s: Scene) => ({
    edges: s.bEdges.map((e) => [e.event, e.p0, e.c, e.p1]),
    stars: Object.values(s.stars).map((q) => [q.name, q.x, q.y, q.tether?.x, q.tether?.y]),
  });
  const routedSky = () => savedBoardSky(1920, 1080), dagSky = () => boardSky({ writes: { alpha: ["CLAIM"], beta: ["CLAIM"], solo: ["MERGED"], chain: ["REVIEW"] } });

  it.each([["routed paths", routedSky, dagSky], ["settled DAG bodies", dagSky, routedSky]])(
    "lays out its %s exactly as it would afresh, whatever was drawn between and however the last scene was changed",
    (_, sky, other) => {
      const fresh = geom(build(sky(), { kind: "board" }));
      build(other(), { kind: "board" });
      const again = build(sky(), { kind: "board" });
      expect(geom(again)).toEqual(fresh);
      for (const e of again.bEdges) if (e.c) e.c.x += 500;
      for (const q of Object.values(again.stars)) q.x += 500;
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

describe("a sun's size", () => {
  const withTasks = (counts: Record<string, number>) => {
    const s = boardSky();
    s.S.board.agents = Object.entries(counts).flatMap(([state, n]) => Array.from({ length: n }, (_, i) => ({ id: `${state}-${i}`, title: "t", state, model: "", labels: [] })));
    return s;
  };

  it("grows the primary on a state level with machines so every task circles it in one ring", () => {
    const pivot = build(withTasks({ in_progress: 200 }), { kind: "state", id: "in_progress" }).pivot!;

    expect([pivot.R > 104, pivot.rings?.length]).toEqual([true, 1]);
  });
});

describe("a task's trail on a state level", () => {
  it("lists each body the task moved to while the page was open, in order, and none from before it loaded", () => {
    expect(build(inProgressSky(), { kind: "state", id: "in_progress" }).hostTrail!("PROJ-1")).toEqual([]);

    const scene = build(inProgressSky([["OPEN", 1005]]), { kind: "state", id: "in_progress" });

    expect(scene.hostTrail!("PROJ-1")).toEqual([{ at: 1010, host: "triaging-cr-reviews" }]);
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
        { name: "board", machine: machine(["ready", "in_progress", "review"], { submachines: [
          { state: "in_progress", machine: "ci", exits: {}, parent: "board", when: "a PR is open" },
          { state: "review", machine: "ci", exits: {}, parent: "board", when: "a PR is open" },
        ] }), agents: [
          { id: "T-1", title: "a", state: "in_progress", model: "", labels: [] },
          { id: "T-2", title: "b", state: "review", model: "", labels: [] },
          { id: "T-3", title: "c", state: "review", model: "", labels: [] },
        ] },
        { name: "ci", machine: machine(["opened", "running"]), agents: [
          { id: "ci-1", task: "T-1", title: "a", state: "running", model: "", labels: [] },
          { id: "ci-2", task: "T-2", title: "b", state: "running", model: "", labels: [] },
          { id: "ci-3", task: "T-3", title: "c", state: "opened", model: "", labels: [] },
        ] },
      ],
      dags: [], settled: {}, error: null, now: 1000,
    };
    const S = merge(laidOut(snap)), moves = new Moves();
    moves.observe(S, 1000);
    return { S, moves, W: 1670, H: 1080, T: 1000 };
  };
  const level: Level = { kind: "machine", flow: "ci" };
  const ids = (host?: string) => build({ ...shared(), host }, level).machineTasks.map((t) => t.task).sort();

  it("draws at each host only the tasks that sit in that Board state", () => {
    expect(ids("in_progress")).toEqual(["T-1"]);
    expect(ids("review")).toEqual(["T-2", "T-3"]);
  });

  it("counts a machine state's tasks from the host's tasks alone", () => {
    const at = (host: string) => Object.fromEntries(Object.values(build({ ...shared(), host }, level).mStates).map((s) => [s.id, s.n]));
    expect(at("in_progress")).toEqual({ opened: 0, running: 1 });
    expect(at("review")).toEqual({ opened: 1, running: 1 });
  });

  it("draws every task when no host is named", () => {
    expect(ids()).toEqual(["T-1", "T-2", "T-3"]);
  });

  it("sizes the flow's moon on each host by that host's tasks", () => {
    const orbiting = (state: string) => build(shared(), { kind: "state", id: state }).planets.find((p) => p.name === "ci")?.n;
    expect([orbiting("in_progress"), orbiting("review")]).toEqual([1, 2]);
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
