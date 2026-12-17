// The board the page draws: one read of the board, the reads its view adds, then the subscriptions that follow them.

import type { BoardLevel, Column as ViewColumn, Counts, KanbanDerived, StarMove, ProgressModel, ProgressViewModel, ReviewLevel, RowsViewModel, TaskChange, ViewModel, Cue, Dag, Domain, GraphMachine, JobsModel, JobsViewModel, Pool, Pull, RawTask, Roles, Settled, Snapshot } from ".";
import { apiFetch } from "./apiFetch";
import { epochResponse } from "./instants";
import { openHealth, type Health, type Watch } from "./health";
import { applyJobsChange, followJobs, READ_TIMEOUT_MS, readJobs } from "./jobs";
import { GRACE_MS, LOST_MS, retryWait } from "./retry";
import { keep } from "./same";
import { setTaskPrefix } from "./taskPrefix";
import { followEvents, type Post } from "./subscribe";
import { deriveTies } from "./ties";
import { foldTaskChange, levelRowsUrl, PROGRESS_URL, readOfModel, traceUrl, VIEW_MODEL_URL } from "./viewModel";

/** What the connection is doing: up, down after the server announced a restart, down with no announcement, or down for LOST_MS. `stale` is the page still showing the Board it held when the connection dropped, until the new read is handed over. */
export type Link = "live" | "restarting" | "retrying" | "offline" | "stale";

export interface StreamHandlers {
  /** The sky as it stands: the read, then that read folded with every change after it. */
  snapshot(sky: Snapshot): void;
  /** Whether the connection is up. */
  live(on: boolean): void;
  /** What the connection is doing, each time that changes: `restarting` from the server's announcement, even while the connection is still open. */
  link?(state: Link): void;
  /** The server named a page build other than the one the page holds, once per such build, once that server has read its board. */
  build?(id: string): void;
  /** How many seconds the server's clock is ahead of the page's, from the server's time on each health event. */
  clock?(skew: number): void;
}

/** What a page reads: the View model of the Kanban (`GET /api/views/kanban/model`) or of the Star Map (`GET /api/views/star-map/model`). */
export type BoardView = "kanban" | "star-map";

export interface GqlPull {
  repo: string;
  number: number;
  state: string;
  isDraft: boolean;
  mergeable: string;
  checks: Pull["checks"];
  threads: number;
  mergedAt: string | null;
  mergeSha: string | null;
}
export type GqlTask = Pick<RawTask, "id" | "title" | "state" | "created" | "entered" | "assignee" | "labels" | "frozen"> & Partial<Pick<RawTask, "impact" | "urgency" | "tier" | "source" | "type" | "workable" | "description" | "skill" | "awaiting" | "worked">> & {
  /** Asked by the Kanban's view alone, as every field below this one is: the Star Map's card holds the ones its first draw and panel read. */
  pauseReason?: string;
  model: string | null;
  effort: string | null;
  milestone?: { key: string } | null;
  dependencies: { kind: "TASK" | "INCIDENT" | "OPERATOR"; source: string | null; task: { key: string } | null; criterion: number | null }[];
  prs: GqlPull[];
  previousLane?: string | null;
  sessionActivity: RawTask["session_activity"];
  waitingForRoom?: boolean | null;
  startCriteria?: RawTask["start_criteria"];
  phase?: string | null;
  substate?: string | null;
};
export type GqlSettled = Omit<Settled, "model" | "effort"> & { id: string; model: string | null; effort: string | null };
type GqlMachineTask = Pick<RawTask, "id" | "title" | "model" | "task" | "state" | "steps" | "active" | "trail">;
export type GqlRow = GqlMachineTask & { machine: string };
export interface Read {
  tasks: { position: number; items: GqlTask[]; settled: GqlSettled[]; milestoneDone: { milestone: string; done: number }[]; archivedToday: number; machineTasks?: GqlRow[] };
  board: { taskPrefix: string; roles: Roles; machines: GraphMachine[]; layout: BoardLevel[]; review?: ReviewLevel | null };
  /** The Kanban's columns as the server grouped and ordered them; the Star Map's read has none. */
  columns?: ViewColumn[];
  /** The Kanban's derived values as the server built them; the Star Map's read has none. */
  derived?: KanbanDerived;
  /** The Star Map's counts and last hour of moves as the server built them; the Kanban's read has none. */
  counts?: Counts;
  recent?: StarMove[];
}

const prUrl = (p: Pick<GqlPull, "repo" | "number">) => `https://github.com/${p.repo}/pull/${p.number}`;
const pullOf = (p: GqlPull): Pull => ({
  repo: p.repo, number: p.number, url: prUrl(p), checks: p.checks, threads: p.threads,
  merged: p.state === "MERGED", closed: p.state === "CLOSED", draft: p.isDraft, conflicting: p.mergeable === "CONFLICTING",
  merge_sha: p.mergeSha, merged_at: p.mergedAt, stale: false,
});

/** A dependency as the card holds it: the key waited on, `#N` naming the criterion when it waits on one. */
const dependencyOf = ({ task, criterion }: GqlTask["dependencies"][number]) => `${task?.key ?? ""}${criterion == null ? "" : `#${criterion}`}`;

/** The dependencies an incident's park made, none as undefined so a card without one holds nothing for it. */
const parksOf = (dependencies: GqlTask["dependencies"]) => {
  const parks = dependencies.filter((d) => d.kind === "INCIDENT").map((d) => ({ id: dependencyOf(d), source: d.source ?? "" }));
  return parks.length ? parks : undefined;
};

/** A task as the page's card holds it: the view's fields renamed to the card's, its stored phase and substate under `stored`. */
const taskOf = ({ model, effort, prs, previousLane, sessionActivity, waitingForRoom, startCriteria, milestone, dependencies, phase, substate, pauseReason, ...t }: GqlTask): RawTask => ({
  ...t, stored: { phase, substate }, model: model ?? "", effort: effort ?? "", milestone: milestone?.key ?? "", dependencies: dependencies.map(dependencyOf), incident_parks: parksOf(dependencies), workable_since: t.workable ? t.entered : null,
  previous: previousLane, pause_reason: pauseReason, prs: prs.map(prUrl), session_activity: sessionActivity, waiting_for_room: waitingForRoom, start_criteria: startCriteria,
});
export const settledOf = (s: GqlSettled): Settled => ({ at: s.at, created: s.created, labels: s.labels, milestone: s.milestone, model: s.model ?? "", effort: s.effort ?? "", state: s.state, title: s.title });

/** The milestone a settled task counts toward in `milestone_done`: the one it completed in (settled in the `final` State), if any. */
const completedIn = (final: string | null | undefined, entry: Settled | null | undefined) => (final && entry?.state === final && entry.milestone ? entry.milestone : null);

/** `done` with a task's settling `was` taken back and `now` counted; `done` itself when neither counts. */
export function recount(done: Record<string, number>, final: string | null | undefined, was: Settled | undefined, now: Settled | undefined): Record<string, number> {
  const [from, to] = [completedIn(final, was), completedIn(final, now)];
  if (from === to) return done;
  const next = { ...done };
  if (from) next[from] = (next[from] ?? 0) - 1;
  if (to) next[to] = (next[to] ?? 0) + 1;
  return next;
}

/** Everything one connection's reads and changes add up to. */
export interface Held {
  columns: ViewColumn[];
  /** The Kanban's derived values as the server last sent them, whole; null until a Kanban read holds them. */
  derived: KanbanDerived | null;
  /** The Star Map's counts as the server last sent them, whole; null until a Star Map read holds them. */
  counts: Counts | null;
  /** The last hour's moves the Star Map's read sent, which its Recent rail lists. */
  recent: StarMove[];
  cards: Map<string, RawTask>;
  others: Map<string, Map<string, RawTask>>;
  pulls: Record<string, Pull[]>;
  settled: Record<string, Settled>;
  done: Record<string, number>;
  archived: number;
  roles: Roles;
  machines: GraphMachine[];
  layout: BoardLevel[];
  review: ReviewLevel | null;
  /** The In Progress level's View model; null until the page asked for it and it answered. */
  progress: ProgressModel | null;
  /** The Jobs View model as the server built it; null until the jobs are read. */
  jobs: JobsModel | null;
  dags: Dag[];
  domains: Domain[];
  cues: Cue[];
  pools: Pool[];
  error: string | null;
  /** Whether the jobs were read: a page that never asked for them holds none, which is no empty list of jobs. */
  jobsRead: boolean;
}

export const hold = (read: Read, jobs: JobsViewModel | null): Held => {
  setTaskPrefix(read.board.taskPrefix);
  const held: Held = {
    cards: new Map(), others: new Map(), pulls: {}, settled: Object.fromEntries(read.tasks.settled.map((s) => [s.id, settledOf(s)])),
    done: Object.fromEntries(read.tasks.milestoneDone.map((m) => [m.milestone, m.done])), archived: read.tasks.archivedToday,
    roles: read.board.roles, machines: read.board.machines, layout: read.board.layout, review: read.board.review ?? null, progress: null, jobs: null, dags: [], domains: [], cues: [], pools: [], error: null,
    jobsRead: false, columns: read.columns ?? [], derived: read.derived ?? null, counts: read.counts ?? null, recent: read.recent ?? [],
  };
  // nothing is held yet, so a task is set whole: `keep` and `upsertCard` pair it with a card that is not there
  for (const t of read.tasks.items) {
    held.cards.set(t.id, taskOf(t));
    if (t.prs.length) held.pulls[t.id] = t.prs.map(pullOf);
  }
  holdRows(held, read.tasks.machineTasks ?? []);
  if (jobs) foldJobs(held, jobs.model);
  return held;
};

export function upsertCard(held: Held, t: GqlTask): boolean {
  const before = held.cards.get(t.id);
  const card = keep<RawTask | undefined>(before, taskOf(t))!;
  const pulls = keep(held.pulls[t.id], t.prs.map(pullOf));
  const pullsChanged = pulls !== held.pulls[t.id];
  if (pullsChanged) held.pulls = pulls.length ? { ...held.pulls, [t.id]: pulls } : Object.fromEntries(Object.entries(held.pulls).filter(([id]) => id !== t.id));
  if (card === before) return pullsChanged;
  held.cards.set(t.id, card);
  return true;
}

function upsertOther(held: Held, machine: string, t: GqlMachineTask): boolean {
  const tasks = held.others.get(machine) ?? new Map<string, RawTask>();
  const before = tasks.get(t.id);
  const next = keep<RawTask | undefined>(before, t as RawTask)!;
  held.others.set(machine, tasks);
  if (next === before) return false;
  tasks.set(t.id, next);
  return true;
}

/** `held` with `rows` set, a trail already held longer than the one a row brings kept; whether anything differs. */
function holdRows(held: Held, rows: GqlRow[]): boolean {
  let changed = false;
  for (const { machine, ...t } of rows) {
    const before = held.others.get(machine)?.get(t.id)?.trail ?? [];
    changed = upsertOther(held, machine, before.length > (t.trail?.length ?? 0) ? { ...t, trail: before } : t) || changed;
  }
  return changed;
}

/** `held` with the Jobs View model folded in, a row the model leaves as it was keeping its reference; whether anything differs. The Star Map's own parts (the jobs, domains, cues and pools) are read from it. */
function foldJobs(held: Held, model: JobsModel): boolean {
  const first = !held.jobsRead;
  held.jobsRead = true;
  const rows = keep(held.jobs?.rows ?? [], model.rows, (r) => r.name);
  const jobs = keep<JobsModel | null>(held.jobs, { ...model, rows })!;
  if (jobs === held.jobs) return first;
  Object.assign(held, { jobs, dags: rows.map((r) => r.job), domains: jobs.domains, cues: jobs.cues, pools: jobs.pools, error: jobs.error });
  return true;
}

/** The snapshot the page draws from what is held, at `now`. */
function skyOf(held: Held, reading: boolean, now: number): Snapshot {
  const flows = held.machines.map((machine) => ({
    name: machine.name,
    machine,
    agents: [...(machine.name === "board" ? held.cards : (held.others.get(machine.name) ?? new Map<string, RawTask>())).values()],
    names: [] as string[],
  }));
  const ties = deriveTies(flows, now);
  return {
    flows: flows.map((f) => (f.name === "board" ? f : { ...f, ...ties[f.name] })),
    graphs: [...flows.map((f) => f.name), "runs"],
    roles: held.roles,
    layout: held.layout,
    review: held.review,
    progress: held.progress,
    jobs: held.jobs, dags: held.dags, domains: held.domains, cues: held.cues, pools: held.pools, error: held.error,
    settled: held.settled, milestone_done: held.done, archived_today: held.archived, pulls: held.pulls,
    jobsRead: held.jobsRead, reading, now, columns: held.columns, derived: held.derived, counts: held.counts, recent: held.recent,
  };
}

/** The reads index.html's head started while the bundle loaded (the name of the view it chose, the Star Map's query, then the view's read): the first connection takes them once, and every later one asks for itself. */
type EarlyRead = { name: string; query?: string; read: Promise<Pick<Response, "ok" | "json">>; jobs?: Promise<Pick<Response, "ok" | "json">> };
function takeEarlyRead(): EarlyRead | undefined {
  const w = globalThis as { __earlyRead?: EarlyRead };
  const early = w.__earlyRead;
  delete w.__earlyRead;
  if (!early) return early;
  // the times of a head's answer are read as every later one's; a read this connection leaves unused may fail unheard
  const timed = (read: Promise<Pick<Response, "ok" | "json">>) => {
    const answer = read.then(epochResponse);
    answer.catch(() => {});
    return answer;
  };
  return { ...early, read: timed(early.read), jobs: early.jobs && timed(early.jobs) };
}

/**
 * One read of the board (the View model of the view shown), the Jobs View model of GET /api/views/jobs/model for the Star Map's view or once `wantJobs` asked,
 * then the streams that follow them (the Tasks event stream of GET /api/tasks and the job runs' event stream of GET /api/jobs, from the positions the reads answered) and one health subscription (`watch`)
 * that says whether the server announced a restart, whether it is still reading its board, which page build it serves and what time it
 * is. Any of them ending ends the connection: the page reads again at once, then after 250 ms, 500 ms and so on up to RETRY_CAP_MS, and
 * a position the server no longer holds (a 410) is read again at once. A page holds what it drew through the drop; its link says so,
 * or that the server is restarting, only when it is not back to the server's whole Board within GRACE_MS.
 */
export function openStream(
  handlers: StreamHandlers,
  post: Post = apiFetch,
  watch: Watch = (on) => openHealth(on, post),
  view: BoardView = "star-map",
): { close(): void; view(next: BoardView): void; wantJobs(): void; wantProgress(): void; wantRows(machine: string): void; wantTrace(task: string): void } {
  const stop = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let lost: ReturnType<typeof setTimeout> | undefined;
  let held: Held | null = null;
  /** Reads and follows the jobs on the connection that is open; null until a connection holds the board. */
  let readJobsNow: (() => void) | null = null;
  let jobsWanted = false;
  /** Reads the In Progress level on the connection that is open, once; null until a connection holds the board. */
  let readProgressNow: (() => Promise<void>) | null = null;
  let progressWanted = false;
  /** Reads a level's rows or a task's trail on the connection that is open, once each; null until a connection holds the board. */
  let readRowsNow: ((url: string) => void) | null = null;
  /** The levels' rows asked for: each connection reads them again, since its first read holds only what the Board draws. */
  const rowsWanted = new Set<string>();
  let skew = 0;
  /** What is open now: closed when the connection ends, whichever of its streams ended it. */
  let open: { close(): void } | null = null;
  /** A restarted server's partial Board is not handed over once the page has drawn one: the page keeps its own until the server has read its board. */
  let shown = false;
  /** Set while the Board the page shows predates the connection: the one held through a drop, until the server's whole one is handed over. */
  let old = false;
  /** Set from a connect until its health says the server's board component is ready: the Board it sends may be partial. */
  let reading = true;
  /** Set when `hand` held a snapshot back for `reading`, or handed one flagged `reading`, so it is handed over again once the server has read its board. */
  let redo = false;

  const hand = () => {
    if (!held) return;
    if (shown && reading) {
      redo = true;
      return;
    }
    redo = reading;
    shown = true;
    handlers.snapshot(skyOf(held, reading, Date.now() / 1000 + skew));
    if (!old || reading) return;
    old = false;
    if (!announced) show("live");
  };

  let showing: Link | null = null;
  /** What a page that left live has yet to say: said once `grace` fires, never if it is live again first. */
  let due: Link = "live";
  let grace: ReturnType<typeof setTimeout> | undefined;
  const say = (state: Link) => {
    clearTimeout(grace);
    grace = undefined;
    if (state === showing) return;
    showing = state;
    handlers.link?.(state);
  };
  const show = (state: Link) => {
    if (showing !== "live" || state === "live" || state === "offline") return say(state);
    due = state;
    grace ??= setTimeout(() => say(due), GRACE_MS);
  };
  let attempts = 0;
  let announced = false;
  let connected = false;
  /** Whether this connection has read its own board: a health event ahead of that must not hand over the Board a dropped connection held. */
  let fresh = false;
  const goesLost = () => void (lost ??= setTimeout(() => show("offline"), LOST_MS));
  const up = () => {
    clearTimeout(lost);
    lost = undefined;
    announced = false;
    show(old ? "stale" : "live");
    handlers.live(true);
  };
  const drop = () => {
    old ||= shown;
    handlers.live(false);
    if (showing !== "offline") show(announced ? "restarting" : "retrying");
    goesLost();
    clearTimeout(timer);
    if (!stop.signal.aborted) timer = setTimeout(connect, retryWait(attempts++));
  };

  /** The page build the page's own first connection named, which the page was loaded from. */
  let own: string | null = null;
  let told: string | null = null;
  /** A build the page has not reported yet because its server was still reading its board: a page reloaded onto it then would draw the partial Board. */
  let pending: string | null = null;
  const tell = () => {
    if (pending === null || reading) return;
    handlers.build?.((told = pending));
    pending = null;
  };

  /** What the server's health says: a restart it announced, whether its board is read, the build it serves and its clock. */
  const onHealth = (h: Health) => {
    if (!connected) {
      connected = true;
      up();
    }
    if (h.restarting && !announced) {
      announced = true;
      show("restarting");
      goesLost();
    }
    reading = h.components.some((c) => c.name === "board" && !c.ready);
    if (h.build !== null) {
      if (own === null) own = h.build;
      else if (h.build !== own && h.build !== told) pending = h.build;
    }
    skew = h.at - Date.now() / 1000;
    handlers.clock?.(skew);
    if (reading) return;
    if (fresh && (redo || old)) hand(); // a partial Board stays withheld: it is handed over once the server has read its board
    tell();
  };

  async function connect() {
    const streams: { close(): void }[] = [];
    let over = false;
    const end = (why: "closed" | "reread" = "closed") => {
      if (over) return;
      over = true;
      streams.forEach((s) => s.close());
      if (why === "reread") void connect();
      else drop();
    };
    open = { close: () => ((over = true), streams.forEach((s) => s.close())) };
    [reading, connected, fresh] = [true, false, false];
    streams.push(watch({ health: onHealth, end }));
    readJobsNow = readProgressNow = null;
    const name = view;
    const asked = { jobs: jobsWanted || name === "star-map" };
    let read: Read;
    let jobs: JobsViewModel | null = null;
    const early = takeEarlyRead();
    const limit = AbortSignal.any([stop.signal, AbortSignal.timeout(READ_TIMEOUT_MS)]);
    const late = new Promise<never>((_, fail) => limit.addEventListener("abort", () => fail(limit.reason)));
    late.catch(() => {});
    /** A read's JSON body, given up on at `limit`. */
    const bodyOf = async <T>(asked: Promise<Pick<Response, "ok" | "json">>): Promise<T | undefined> => {
      const resp = await Promise.race([asked, late]);
      return resp.ok ? ((await Promise.race([resp.json(), late])) as T) : undefined;
    };
    try {
      const jobsRead = asked.jobs ? readJobs(post, early?.jobs) : null;
      jobsRead?.catch(() => {});
      const ahead = early?.name === name ? early : undefined;
      const model = await bodyOf<ViewModel>(ahead ? ahead.read : post(VIEW_MODEL_URL[name], { signal: limit }));
      if (!model) return end();
      read = readOfModel(model);
      if (jobsRead) jobs = await jobsRead.catch(() => null);
    } catch {
      return end();
    }
    // the tasks read is kept while the jobs read alone is asked once more; a second failure drops the connection
    if (asked.jobs && !jobs && !over) {
      await new Promise((wait) => setTimeout(wait, retryWait(1)));
      jobs = over ? null : await readJobs(post).catch(() => null);
    }
    if (over) return;
    if (asked.jobs && !jobs) return end();
    held = hold(read, jobs);
    [fresh, attempts] = [true, 0];
    let progressAsked = false;
    let progressBusy = false;
    let progressStale = false;
    // one read at a time; a change that lands during it asks for one more
    const loadProgress = async (): Promise<void> => {
      while (!over) {
        if (progressBusy) {
          progressStale = true;
          return;
        }
        progressBusy = true;
        progressStale = false;
        const signal = AbortSignal.any([stop.signal, AbortSignal.timeout(READ_TIMEOUT_MS)]);
        const resp = await post(PROGRESS_URL, { signal }).catch(() => null);
        const body = resp?.ok ? ((await resp.json().catch(() => null)) as ProgressViewModel | null) : null;
        if (over) return;
        if (!body) return end();
        held!.progress = body.model;
        progressBusy = false;
        hand();
        if (!progressStale) return;
      }
    };
    const fold = (changed: boolean) => void (changed && hand());
    const followJobsFrom = (position: number) => streams.push(followJobs(position, { jobs: (change) => fold(held!.jobs ? foldJobs(held!, applyJobsChange(held!.jobs, change)) : false), end }, post));
    streams.push(followEvents<TaskChange>(`/api/tasks?from=${read.tasks.position}&view=${name}`, { change: (c) => {
      const phase = held!.cards.get(c.id)?.stored?.phase;
      fold(foldTaskChange(held!, c));
      // a qa step or a Task's move between phases changes the rounds and lenses the In Progress level draws
      if (progressAsked && (c.event?.machine === "qa" || held!.cards.get(c.id)?.stored?.phase !== phase)) void loadProgress();
    }, end }, post));
    if (jobs) followJobsFrom(jobs.position);
    let jobsStarted = !!jobs;
    readJobsNow = async () => {
      if (jobsStarted || over) return;
      jobsStarted = true;
      const list = await readJobs(post).catch(() => null);
      if (over) return;
      if (!list) return end();
      fold(foldJobs(held!, list.model));
      followJobsFrom(list.position);
    };
    readProgressNow = async () => {
      if (progressAsked || over) return;
      progressAsked = true;
      await loadProgress();
    };
    const rowsAsked = new Set<string>();
    readRowsNow = (url) => {
      if (rowsAsked.has(url) || over) return;
      rowsAsked.add(url);
      // a read that fails is asked again by the next hover or level that wants it
      const forget = () => void rowsAsked.delete(url);
      void post(url, { signal: stop.signal })
        .then(async (resp) => (resp.ok ? ((await resp.json()) as RowsViewModel) : null))
        .then((read) => (read && !over ? fold(holdRows(held!, read.model.rows as GqlRow[])) : forget()), forget);
    };
    hand();
    if (jobsWanted) void readJobsNow();
    if (progressWanted) void readProgressNow();
    for (const url of rowsWanted) readRowsNow(url);
  }

  void connect();
  return {
    wantProgress() {
      progressWanted = true;
      void readProgressNow?.();
    },
    wantJobs() {
      jobsWanted = true;
      void readJobsNow?.();
    },
    wantRows(machine) {
      rowsWanted.add(levelRowsUrl(machine));
      readRowsNow?.(levelRowsUrl(machine));
    },
    wantTrace(task) {
      readRowsNow?.(traceUrl(task));
    },
    close() {
      stop.abort();
      clearTimeout(timer);
      clearTimeout(lost);
      clearTimeout(grace);
      open?.close();
    },
    /** Read `next` from now on: an open connection ends and reads it at once, the Board it drew held until the new read is handed over. */
    view(next) {
      if (next === view) return;
      view = next;
      if (!open || stop.signal.aborted) return;
      open.close();
      open = null;
      clearTimeout(timer);
      void connect();
    },
  };
}
