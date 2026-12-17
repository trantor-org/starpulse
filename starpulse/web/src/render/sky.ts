// What the drawing reads: the pushed snapshot merged into one sky, and the
// moves the page plays. The approved mockup replayed a saved hour; the page
// plays each move once, when the stream first delivers it.
import { KEEPS_DEFAULT, keptSince, type BoardKeeps } from "../shared/boardKeep";
import { stepRings, type StepRing } from "../features/fanout/fanoutModel";
import { tree, type Tree } from "./levels";
import { mocked } from "./mockSky";
import type { BoardLevel, Column, Counts, Cue, Dag, FlowSnapshot, JobsModel, KanbanDerived, Pool, ProgressModel, Pull, RawTask, Roles, ReviewLevel, Settled, Snapshot, StarMove, Writer } from "../api";

/** Seconds one move takes to cross its path, the arrival rings, and a finished DAG's flare. */
export const TRAVEL = 3;
export const PULSE = 1.8;
export const FLARE = 4;
/** Pixels a second every gliding dot covers, at constant velocity from start to stop: a long path takes longer, never runs faster. */
export const SPEED = 98;
export const glideTime = (len: number, k = 1) => Math.max(1e-3, len / (SPEED * k));
/** Seconds a step's ring takes to fade. */
export const RING = 1.1;
/** Moves older than this are forgotten. */
export const HOUR = 3600;

export interface Launch {
  dag: string;
  skill: string;
  machine: string | null;
}
export interface Group {
  name: string;
  dags: string[];
  /** The domain's process packages, when it has any. */
  processes?: { name: string; dags: string[] }[];
}
export interface ChildLink {
  machine: string;
  when: string;
}
export interface Sky {
  now: number;
  flows: Record<string, FlowSnapshot>;
  board: FlowSnapshot;
  dags: Dag[];
  /** The Jobs View model as the server built it; null while the page has not read the jobs. */
  jobs: JobsModel | null;
  /** The Kanban's columns as the server grouped and ordered them; empty while the page reads the Star Map's view. */
  columns: Column[];
  /** The Kanban's derived values as the server last sent them; null while the page reads the Star Map's view. */
  derived: KanbanDerived | null;
  /** Whether the page has read the jobs: false while it has not asked, so no DAG is not yet an answer. */
  jobsRead: boolean;
  /** The concurrency pools the DAGs run on; empty when the adapter reports none. */
  pools: Pool[];
  dagBy: Record<string, Dag>;
  writers: Record<string, Writer[]>;
  launches: Launch[];
  cues: Cue[];
  groups: Group[];
  dagGroup: Record<string, string>;
  /** Which of the Board's States plays which part, as its machine declares them; empty before the snapshot carries any. */
  roles: Roles;
  /** The Board laid out once for each line count by the server; empty until it has. */
  layout: BoardLevel[];
  /** The Review level as the server laid it out: none where the board has no Review state. */
  review: ReviewLevel | null;
  /** The In Progress level as the server laid it out; none until the page has read it, which it does when the level opens. */
  progress: ProgressModel | null;
  tree: Tree;
  /** The lifecycle machines each Board state opens into; the first is the state's own. */
  subs: Record<string, string[]>;
  /** The machine that opens under a machine's state, and when it runs. */
  child: Record<string, Record<string, ChildLink>>;
  /** Each Backlog task's latest session on a lifecycle machine: the machine it is in and the state that machine left it in. */
  latest: Record<string, { flow: string; state: string; at: number }>;
  /** Each Board task's step: the deepest phase machine declared under its Board state that it holds a session in, and that machine's state, as the server sent it with the card, else as the rows held place it; none for a task only a machine no link opens (the harness) has placed. */
  steps: Record<string, { flow: string; state: string; at: number }>;
  /** The Star Map's counts of the rows at each machine's state, by Board state; null where the read sent none, and the rows held are counted. */
  counts: Counts | null;
  /** The last hour's moves the Star Map's read sent: the Recent rail's lines on a page load. */
  recent: StarMove[];
  /** Each open task's pull requests, by task id. */
  pulls: Record<string, Pull[]>;
  /** The tasks created or settled recently, which the day's arrivals and the task titles are read from. */
  settled: Record<string, Settled>;
  /** How many tasks each milestone has completed, over every settled task, not only the recent ones in `settled`. */
  milestoneDone: Record<string, number>;
  /** How many tasks were archived since local midnight: archived tasks leave the board, so the final state's day count reads this, not a dot. */
  archivedToday: number;
  /** The day's arrivals on each starting and terminal Board state: tasks created, or settled there, since local midnight. */
  today: Record<string, RawTask[]>;
  /** The server was still reading its board, so this sky's Board is partial. */
  reading: boolean;
  /** How long each view keeps a Done card; the defaults when the page holds none. */
  keeps?: BoardKeeps;
}

const EMPTY: FlowSnapshot = { name: "board", machine: { states: [], transitions: [] }, agents: [] };

/** A machine's task with what the Board knows of it (title, model, effort, labels, dependencies, pull requests) laid over the machine's own place for it. */
const joined = (a: RawTask, board: Map<string, RawTask>): RawTask => {
  const b = board.get(a.task ?? a.id);
  return b ? { ...a, title: b.title, model: b.model || a.model, effort: b.effort, labels: b.labels, dependencies: b.dependencies, incident_parks: b.incident_parks, prs: b.prs, runs: b.runs } : a;
};

/**
 * A machine's tasks at one Board state. The CI machine, and a flow several states open, show a state only the tasks whose Board
 * task sits there; any other flow one state opens, or a level above any state, shows them all.
 */
export function hosted(sky: Pick<Sky, "flows" | "board" | "tree">, flow: string, host?: string): RawTask[] {
  const agents = sky.flows[flow]?.agents ?? [];
  if (host === undefined || (flow !== "ci" && Object.values(sky.tree.subs).filter((fs) => fs.includes(flow)).length < 2)) return agents;
  const state = boardStates(sky.board);
  return agents.filter((a) => state.get(a.task ?? a.id) === host);
}

/** How many rows sit on `flow` (at `state`, when named) under the Board state `host`, as `hosted` keeps them: the server's counts where the read sent them, else the rows held. */
export function countOn(sky: Pick<Sky, "flows" | "board" | "tree" | "counts">, flow: string, host?: string, state?: string): number {
  if (!sky.counts) {
    const rows = hosted(sky, flow, host);
    return state === undefined ? rows.length : rows.filter((a) => a.state === state).length;
  }
  const own = host !== undefined && (flow === "ci" || Object.values(sky.tree.subs).filter((fs) => fs.includes(flow)).length > 1);
  let n = 0;
  for (const by of own ? [sky.counts[host] ?? {}] : Object.values(sky.counts)) {
    const at = by[flow] ?? {};
    n += state === undefined ? Object.values(at).reduce((a, b) => a + b, 0) : (at[state] ?? 0);
  }
  return n;
}

/** Each Board task's state by id, built once per Board: a frame asks it of every moon it draws. */
const statesOf = new WeakMap<FlowSnapshot, Map<string, string>>();
function boardStates(board: FlowSnapshot): Map<string, string> {
  let state = statesOf.get(board);
  if (!state) statesOf.set(board, (state = new Map(board.agents.map((a) => [a.id, a.state]))));
  return state;
}

/** Local midnight today, in epoch seconds. */
export const midnight = (now = new Date()) => new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000;

/** A Board state tasks enter the Board through: its initial state. */
export const entry = (s: { initial: boolean }) => s.initial;

/** A Board state that counts the day's arrivals rather than the tasks in it: where tasks enter, or a final state where they end. */
export const daily = (s: { initial: boolean; final: boolean; role?: string | null }) => entry(s) || s.final;

/** The tasks created since `since` on each starting state, and those settled since then on the terminal state each settled in. */
function arrivals(board: FlowSnapshot, settled: Record<string, Settled>, since: number): Record<string, RawTask[]> {
  const out: Record<string, RawTask[]> = {}, dot = (id: string, { title, model, effort }: { title: string; model: string; effort?: string }, state: string): RawTask => ({ id, title, model, effort, state, today: true });
  const settledDots = Object.entries(settled);
  for (const s of board.machine.states.filter(daily)) {
    const list = s.initial
      ? [...board.agents.filter((a) => (a.created ?? -Infinity) >= since).map((a) => dot(a.id, a, s.id)),
          ...settledDots.filter(([, e]) => (e.created ?? -Infinity) >= since).map(([id, e]) => dot(id, e, s.id))]
      : [...board.agents.filter((a) => a.state === s.id && (a.entered ?? -Infinity) >= since).map((a) => dot(a.id, a, s.id)),
          ...settledDots.filter(([, e]) => e.state === s.id && (e.at ?? -Infinity) >= since).map(([id, e]) => dot(id, e, s.id))];
    if (list.length) out[s.id] = list;
  }
  return out;
}

/** Each task's newest row in one machine, by task id, built once per machine: a card asks it of every machine, and a scan of the machine's rows for each of them is a product. */
const newestIn = new WeakMap<FlowSnapshot, Map<string, RawTask>>();
function newestRows(flow: FlowSnapshot): Map<string, RawTask> {
  let rows = newestIn.get(flow);
  if (!rows) {
    newestIn.set(flow, (rows = new Map()));
    for (const a of flow.agents) {
      const n = a.task == null ? undefined : rows.get(a.task);
      if (a.task != null && (!n || (a.active ?? 0) > (n.active ?? 0))) rows.set(a.task, a);
    }
  }
  return rows;
}

/** A task's rows down the phase machines declared from `root`: its newest row in `root`, then in the newest machine linked on that row's state and so on down, never a machine already on the way or `root` again. `root` records only some phase moves, so a task whose row there names no phase with a row (or has none) takes whichever phase holds its newest row; null for a task with no row anywhere. */
export function descend(flows: Sky["flows"], id: string, root: string): { chain: string[]; machine: string; row: RawTask } | null {
  const newest = (machine: string) => (flows[machine] ? newestRows(flows[machine]).get(id) ?? null : null);
  const chain: string[] = [];
  const down = (from: string, at?: RawTask | null) => {
    const links = (flows[from]?.machine.submachines ?? []).filter((l) => (!at || l.state === at.state) && l.machine !== root && !chain.includes(l.machine));
    const inner = links.map((l) => ({ machine: l.machine, row: newest(l.machine) }));
    return inner.reduce<(typeof inner)[number] | null>((n, c) => (c.row && (!n || (c.row.active ?? 0) > (n.row?.active ?? 0)) ? c : n), null);
  };
  let machine = root, row = newest(machine);
  for (let next = down(machine, row) ?? down(machine); next?.row; next = down(machine, row)) {
    ({ machine, row } = next);
    chain.push(machine);
  }
  return row ? { chain, machine, row } : null;
}

export function merge(raw: Snapshot, since = midnight()): Sky {
  const snap = mocked(raw);
  const boardTasks = new Map((snap.flows.find((f) => f.name === "board")?.agents ?? []).map((a) => [a.id, a]));
  const flows = Object.fromEntries(snap.flows.map((f) => [f.name, f.name === "board" ? f : { ...f, agents: f.agents.map((a) => joined(a, boardTasks)) }]));
  const board = flows.board ?? EMPTY, t = tree(snap), groups = (snap.domains ?? []).map((d): Group => ({ name: d.name, dags: d.dags.map((x) => x.name), ...(d.processes && { processes: d.processes.map((p) => ({ name: p.name, dags: p.dags.map((x) => x.name) })) }) }));
  // the writers the Star Map draws on a Board path are the ones that are no DAG; a DAG's own are on the DAGs view
  const actors = new Set([...(board.machine.dagActors ?? []), ...snap.dags.map((d) => d.name)]);
  const child: Sky["child"] = {}, latest: Sky["latest"] = {}, steps: Sky["steps"] = {}, active: Record<string, number> = {};
  // a Review task never moves on ci, so its card reads the ci machine only where a link opens it under Review
  const opensCi = (state: string) => !!board.machine.submachines?.some((l) => l.state === state && l.machine === "ci");
  const quiet = new Set(board.agents.filter((a) => a.state === snap.roles?.review && !opensCi(a.state)).map((a) => a.id));
  for (const f of Object.values(flows))
    if (f.name !== "board")
      for (const a of f.agents)
        if (a.task && !(f.name === "ci" && quiet.has(a.task)) && (active[a.task] === undefined || (a.active ?? 0) > active[a.task])) [active[a.task], latest[a.task]] = [a.active ?? 0, { flow: f.name, state: a.state, at: a.active ?? 0 }];
  // a task's step is the deepest declared phase machine it is in under its Board state, never a machine no link opens (the harness session machine):
  // the server sends it with the Star Map's card (null: the task has none), and the rows held place a card that carries no step field (the Kanban's)
  for (const a of board.agents) {
    if (a.step !== undefined) {
      if (a.step) {
        steps[a.id] = { flow: a.step.machine, state: a.step.state, at: a.step.at };
        latest[a.id] ??= steps[a.id];
      }
      continue;
    }
    const root = board.machine.submachines?.find((l) => l.state === a.state)?.machine, at = root && descend(flows, a.id, root);
    if (at) steps[a.id] = { flow: at.machine, state: at.row.state, at: at.row.active ?? 0 };
  }
  for (const [parent, kids] of Object.entries(t.children)) for (const c of kids) (child[parent] ??= {})[c.state] = { machine: c.machine, when: c.when && `while ${c.when}` };
  return {
    now: snap.now,
    flows,
    board,
    dags: snap.dags,
    jobs: snap.jobs ?? null,
    jobsRead: snap.jobsRead !== false,
    pools: snap.pools ?? [],
    dagBy: Object.fromEntries(snap.dags.map((d) => [d.name, d])),
    writers: Object.fromEntries(Object.entries(board.machine.writers ?? {}).map(([event, ws]) => [event, ws.filter((w) => !actors.has(w.actor))])),
    launches: Object.entries(board.machine.launches ?? {}).map(([dag, l]) => ({ dag, skill: l.skill, machine: l.machine })),
    cues: snap.cues ?? [],
    groups,
    dagGroup: Object.fromEntries(groups.flatMap((g) => g.dags.map((d) => [d, g.name]))),
    roles: snap.roles ?? {},
    layout: snap.layout ?? [],
    review: snap.review ?? null,
    progress: snap.progress ?? null,
    columns: snap.columns ?? [],
    derived: snap.derived ?? null,
    tree: t,
    subs: t.subs,
    child,
    latest,
    steps,
    counts: snap.counts ?? null,
    recent: snap.recent ?? [],
    pulls: snap.pulls ?? {},
    settled: snap.settled,
    milestoneDone: snap.milestone_done ?? {},
    archivedToday: snap.archived_today ?? 0,
    today: arrivals(board, snap.settled, since),
    reading: !!snap.reading,
  };
}

/** Whether `a` has left the Star Map: it entered a terminal Board state before the point the Star Map's keep names. A task the server gave no time for stays. */
export const stale = (sky: Pick<Sky, "board" | "now" | "keeps">, a: RawTask): boolean =>
  !!a.entered && a.entered < keptSince((sky.keeps ?? KEEPS_DEFAULT).starmap, sky.now) && !!sky.board.machine.states.find((s) => s.id === a.state)?.final;

/** The tasks archived today, counted on the final state when that is not the Done state: an archived task leaves the board, so no dot draws it, and it never counts as Done. */
const archivedHere = (sky: Sky, sid: string) => (sid === sky.roles.final && sid !== sky.roles.done ? sky.archivedToday : 0);

/** How many tasks arrived on a daily Board state since local midnight: the dots drawn there, and on the final state the tasks archived. */
export const todayCount = (sky: Sky, sid: string) => (sky.today[sid] ?? []).length + archivedHere(sky, sid);

/** A Board state's count: a starting state's is the day's arrivals alone, as it is a concept no task stays in; any other's is the tasks in it,
 * and on a terminal state those that entered it since local midnight and the day's arrivals there not already in it. */
export function stateCount(sky: Sky, sid: string): number {
  if (sky.board.machine.states.find((s) => s.id === sid)?.initial) return sky.today[sid]?.length ?? 0;
  const here = new Set(sky.board.agents.filter((a) => a.state === sid && !stale(sky, a)).map((a) => a.id));
  return here.size + (sky.today[sid] ?? []).filter((t) => !here.has(t.id)).length + archivedHere(sky, sid);
}

/** How a Board state's count reads: `n`, or on a starting or terminal state `N today`, with every task drawn first when some did not arrive today. */
export const countText = (n: number, today?: number) => (today === undefined ? `${n}` : n > today ? `${n} · ${today} today` : `${today} today`);

/** One step a task takes: from null is where it was first seen. */
export interface Move {
  machine: string;
  task?: string | null;
  at: number;
  /** When the step happened on the page's clock, which `at` leaves for the time it plays; the feed reads it. A Board move has none. */
  stamp?: number;
  event: string;
  to: string;
  from: string | null;
}

const finished = (d: Dag) => (d.finishedAt ? Date.parse(d.finishedAt) / 1000 : NaN);

/** A run's entry into a step, or its end in one, as the ring it draws. */
export interface StepMove extends StepRing {
  dag: string;
  at: number;
}

/**
 * The moves the page plays, on the page's clock: only a step taken while the page is open, played when the stream delivers it, and a
 * burst of steps between two snapshots one travel apart, so each still draws. A page load or a resync draws each task where it is now
 * and plays nothing taken before it; the last hour's such steps are only listed, in `past`.
 */
export class Moves {
  events: Move[] = [];
  /** When each DAG's latest run ended, on the page's clock. */
  flare: Record<string, number> = {};
  /** The rings the steps of DAG glyphs are showing, on the page's clock: a run entering a step, or ending in it. */
  rings: StepMove[] = [];
  /** The last hour's steps from before a page load or resync, in time order: the Recent rail lists them, and nothing draws or plays them. */
  past: Move[] = [];
  /** Where the last page load or resync found each task: the machine it last moved in and its state there. Not a move: nothing plays from it. */
  placed: Sky["latest"] = {};
  private seen = new Set<string>();
  /** The agents whose trails `seen` already holds: a delta replaces only the agents it changes, so the rest are not read again. */
  private scanned = new WeakSet<object>();
  private last: Record<string, number> = {};
  private prev: Sky | null = null;
  /** The snapshot clock last read and the page's clock less it; a delta keeps its snapshot's clock, so it keeps the offset taken then. */
  private clock = { now: NaN, off: 0 };

  /**
   * Read the next sky as a page load: each task stands where it puts it and nothing that changed since the last one plays. Every step
   * delivered so far, one still queued to play too, is only listed in `past` at its own time, and every task's queue starts afresh.
   */
  resync() {
    if (this.prev) this.placed = this.prev.latest; // a hidden tab may get no new snapshot for a while
    for (const e of this.events) if (e.machine !== "board") this.past.push({ ...e, at: e.stamp! });
    this.events = [];
    this.prev = null;
    this.last = {};
  }

  /** `skew` is the server's clock less the page's, from its health; with none yet, the snapshot's own `now` stands in for the server's clock. */
  observe(S: Sky, t: number, skew: number | null = null) {
    if (this.prev?.reading) this.resync(); // the Board the server finished reading is placed as a page load, not moved onto from a partial one
    if (S.now !== this.clock.now) this.clock = { now: S.now, off: t - S.now };
    const off = skew === null ? this.clock.off : -skew, prev = this.prev, add = (m: Move, key: string) => {
      if (m.at >= t - HOUR) this.events.push(m);
      this.last[key] = Math.max(this.last[key] ?? -Infinity, m.at);
    };
    // a move waits for the task's last one to land, but never more than one travel: a burst shows its latest state, not a replay
    const queue = (key: string) => Math.min(Math.max(t, (this.last[key] ?? -Infinity) + TRAVEL), t + TRAVEL);
    // a load shows where the sky already stands: nothing in it plays
    const loading = !prev, horizon = t - HOUR - off;
    if (loading) {
      this.placed = S.latest;
      for (const m of S.recent) {
        const id = `${m.machine}|${m.task}|${m.at}|${m.event}`;
        if (m.at < horizon || this.seen.has(id)) continue;
        this.seen.add(id);
        this.past.push({ machine: m.machine, task: m.task, at: m.at + off, stamp: m.at + off, event: m.event, to: m.to, from: m.from ?? null });
      }
    }
    for (const f of Object.values(S.flows)) {
      if (f.name === "board") continue;
      let was: Map<string, RawTask> | undefined;
      for (const s of f.agents) {
        if (this.scanned.has(s)) continue;
        this.scanned.add(s);
        if (loading) {
          (s.trail ?? []).forEach((st, i, trail) => {
            const id = `${f.name}|${s.id}|${st.at}|${st.event}`;
            if (st.at < horizon || this.seen.has(id)) return;
            this.seen.add(id);
            this.past.push({ machine: f.name, task: s.id, at: st.at + off, stamp: st.at + off, event: st.event, to: st.state, from: i ? trail[i - 1].state : null });
          });
          continue;
        }
        // a row a change replaced plays the steps after the last one the page held for it; a new row, those since the last sky
        const before = (was ??= new Map((prev.flows[f.name]?.agents ?? []).map((a) => [a.id, a]))).get(s.id);
        const since = before ? (before.trail?.at(-1)?.at ?? before.active ?? prev.now) : prev.now;
        (s.trail ?? []).forEach((st, i, trail) => {
          if (st.at <= since) return;
          const id = `${f.name}|${s.id}|${st.at}|${st.event}`;
          if (this.seen.has(id)) return;
          this.seen.add(id);
          add({ machine: f.name, task: s.id, at: queue(s.id), stamp: st.at + off, event: st.event, to: st.state, from: i ? trail[i - 1].state : (before?.state ?? null) }, s.id);
        });
      }
    }
    if (prev) {
      const was = Object.fromEntries(prev.board.agents.map((a) => [a.id, a.state]));
      for (const a of S.board.agents) {
        const from = was[a.id] ?? null;
        if (from === a.state) continue;
        const event = from ? (S.board.machine.transitions.find((x) => x.source === from && x.target === a.state)?.event ?? "MOVE") : "CREATE";
        add({ machine: "board", task: a.id, at: queue(a.id), event, from, to: a.state }, a.id);
      }
    }
    for (const d of S.dags) {
      const f = finished(d);
      if (Number.isNaN(f)) continue;
      const before = prev?.dagBy[d.name];
      if (!prev) this.flare[d.name] = f + off;
      else if (!before || finished(before) !== f) this.flare[d.name] = t;
    }
    this.rings = this.rings.filter((r) => t - r.at < RING);
    if (prev) for (const d of S.dags) for (const r of stepRings(prev.dagBy[d.name], d)) this.rings.push({ dag: d.name, ...r, at: t });
    this.events = this.events.filter((e) => e.at >= t - HOUR).sort((a, b) => a.at - b.at);
    this.past = this.past.filter((e) => e.at >= t - HOUR).sort((a, b) => a.at - b.at);
    this.prev = S;
  }
}
