// The board the page draws: one read of the board, the reads its view adds, then the subscriptions that follow them.

import type { BoardLevel, Column as ViewColumn, TaskChange, ViewModel, Cue, Dag, Delta, Domain, GraphMachine, Jobs, LedgerRow, MergeStrip, Pool, Pull, RawTask, Roles, Settled, Snapshot } from ".";
import { apiFetch } from "./apiFetch";
import { openHealth, type Health, type Watch } from "./health";
import { followJobs, READ_TIMEOUT_MS, readJobs } from "./jobs";
import { openLedger, type LedgerMarks } from "./ledgerStream";
import { GRACE_MS, LOST_MS, retryWait } from "./retry";
import { keep, same } from "./same";
import { setTaskPrefix } from "./taskPrefix";
import { follow, followEvents, type Post } from "./subscribe";
import { deriveTies } from "./ties";
import { foldTaskChange, readOfModel, VIEW_MODEL_URL } from "./viewModel";

/** One event's rows with `changed` replacing the same keys or joining by time (newest first); every other row stays as it was. */
export function foldRows(rows: LedgerRow[], changed: LedgerRow[]): LedgerRow[] {
  const replaced = new Map(changed.map((row) => [row.key, row]));
  const held = new Set(rows.map((row) => row.key));
  const kept = rows.map((row) => replaced.get(row.key) ?? row);
  const added = changed.filter((row) => !held.has(row.key));
  return added.length ? [...kept, ...added].sort((x, y) => y.at - x.at) : kept;
}

/** What the connection is doing: up, down after the server announced a restart, down with no announcement, or down for LOST_MS. `stale` is the page still showing the Board it held when the connection dropped, until the new read is handed over. */
export type Link = "live" | "restarting" | "retrying" | "offline" | "stale";

export interface StreamHandlers {
  /** The sky as it stands: the read, then that read folded with every change after it, `kind` naming that change. */
  snapshot(sky: Snapshot, kind?: Delta["kind"]): void;
  /** Whether the connection is up. */
  live(on: boolean): void;
  /** What the connection is doing, each time that changes: `restarting` from the server's announcement, even while the connection is still open. */
  link?(state: Link): void;
  /** The server named a page build other than the one the page holds, once per such build, once that server has read its board. */
  build?(id: string): void;
  /** How many seconds the server's clock is ahead of the page's, from the server's time on each health event. */
  clock?(skew: number): void;
}

/** What a page reads: the Kanban's View model (`GET /api/views/kanban/model`) off the Star Map, and on it the Star Map's stored view (`GET /api/views/star-map`), which holds every machine's tasks besides. */
export type BoardView = "kanban" | "star-map";

/** A view's document: its fragments, the query its first read runs, the queries read in turn once the first is drawn (`rows`: the harness and ci rows, the Star Map's in parts) and the subscription that follows them, each by name. */
interface ViewDocument {
  document: string;
  query: string;
  rows: string[];
  subscription: string;
}

const documentOf = (document: string): ViewDocument => {
  const named = (kind: string) => [...document.matchAll(new RegExp(`^\\s*${kind}\\s+(\\w+)`, "gm"))].map((m) => m[1]);
  const [query = "", ...rows] = named("query");
  return { document, query, rows, subscription: named("subscription")[0] ?? "" };
};

async function readView(name: BoardView, post: Post, signal: AbortSignal): Promise<{ query: string }> {
  const resp = await post(`/api/views/${name}`, { signal });
  if (!resp.ok) throw new Error(`the ${name} view failed to load`);
  return (await resp.json()) as { query: string };
}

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
interface GqlChange {
  id: string;
  machine: string;
  task: GqlTask | null;
  settled: GqlSettled | null;
  /** Asked by the Star Map's view alone. */
  machineTask?: GqlMachineTask | null;
}
export type GqlRow = GqlMachineTask & { machine: string };
export interface Read {
  tasks: { position: number; items: GqlTask[]; settled: GqlSettled[]; milestoneDone: { milestone: string; done: number }[]; archivedToday: number; machineTasks?: GqlRow[] };
  board: { taskPrefix: string; roles: Roles; machines: GraphMachine[]; layout: BoardLevel[] };
  /** The Kanban's columns as the server grouped and ordered them; the Star Map's read has none. */
  columns?: ViewColumn[];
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
  cards: Map<string, RawTask>;
  others: Map<string, Map<string, RawTask>>;
  pulls: Record<string, Pull[]>;
  settled: Record<string, Settled>;
  done: Record<string, number>;
  archived: number;
  roles: Roles;
  machines: GraphMachine[];
  layout: BoardLevel[];
  dags: Dag[];
  domains: Domain[];
  cues: Cue[];
  pools: Pool[];
  error: string | null;
  strip: MergeStrip | null;
  pins: LedgerRow[];
  /** Whether the jobs were read: a page that never asked for them holds none, which is no empty list of jobs. */
  jobsRead: boolean;
  /** Whether the view's rows reads are in: the sky handed ahead of them holds no task's phase-machine row yet. */
  rowsRead: boolean;
}

export const hold = (read: Read, jobs: Jobs | null): Held => {
  setTaskPrefix(read.board.taskPrefix);
  const held: Held = {
    cards: new Map(), others: new Map(), pulls: {}, settled: Object.fromEntries(read.tasks.settled.map((s) => [s.id, settledOf(s)])),
    done: Object.fromEntries(read.tasks.milestoneDone.map((m) => [m.milestone, m.done])), archived: read.tasks.archivedToday,
    roles: read.board.roles, machines: read.board.machines, layout: read.board.layout, dags: [], domains: [], cues: [], pools: [], error: null,
    strip: null, pins: [], jobsRead: false, rowsRead: true, columns: read.columns ?? [],
  };
  // nothing is held yet, so a task is set whole: `keep` and `upsertCard` pair it with a card that is not there
  for (const t of read.tasks.items) {
    held.cards.set(t.id, taskOf(t));
    if (t.prs.length) held.pulls[t.id] = t.prs.map(pullOf);
  }
  holdRows(held, read.tasks.machineTasks ?? []);
  if (jobs) foldJobs(held, jobs.items, jobs.error, jobs);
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

function holdRows(held: Held, rows: GqlRow[]): void {
  for (const { machine, ...t } of rows) upsertOther(held, machine, t);
}

/** `held` with one task change folded in; whether anything differs. */
function foldChange(held: Held, c: GqlChange): boolean {
  let changed = false;
  const was = held.cards.has(c.id) || c.id in held.settled;
  if (c.task) changed = upsertCard(held, c.task) || changed;
  if (c.machineTask) changed = upsertOther(held, c.machine, c.machineTask) || changed;
  if (c.machine !== "board") return (!c.machineTask && held.others.get(c.machine)?.delete(c.id)) || changed;
  if (!c.task && held.cards.delete(c.id)) {
    held.pulls = Object.fromEntries(Object.entries(held.pulls).filter(([id]) => id !== c.id));
    changed = true;
  }
  const [before, after] = [held.settled[c.id], c.settled ? settledOf(c.settled) : undefined];
  if (!same(before, after)) {
    held.done = recount(held.done, held.roles.final, before, after);
    held.settled = after ? { ...held.settled, [c.id]: after } : Object.fromEntries(Object.entries(held.settled).filter(([id]) => id !== c.id));
    changed = true;
  }
  if (!c.task && !c.settled && was) {
    held.archived += 1; // a task the board no longer holds and no settled entry shows was archived
    changed = true;
  }
  return changed;
}

/** `held` with the jobs list and what rides beside it folded in; whether anything differs. */
function foldJobs(held: Held, list: Dag[], error: string | null, beside: { domains: Domain[]; cues: Cue[]; pools: Pool[] }): boolean {
  const [dags, domains, cues, pools] = [keep(held.dags, list, (d) => d.name), keep(held.domains, beside.domains ?? [], (d) => d.name), keep(held.cues, beside.cues ?? []), keep(held.pools, beside.pools ?? [], (p) => p.name)];
  const first = !held.jobsRead;
  held.jobsRead = true;
  if (dags === held.dags && domains === held.domains && cues === held.cues && pools === held.pools && error === held.error) return first;
  Object.assign(held, { dags, domains, cues, pools, error });
  return true;
}

function foldMarks(held: Held, marks: LedgerMarks): boolean {
  const [strip, pins] = [keep(held.strip, marks.mergeStrip), keep(held.pins, marks.mergePins, (r) => r.key)];
  if (strip === held.strip && pins === held.pins) return false;
  Object.assign(held, { strip, pins });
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
    dags: held.dags, domains: held.domains, cues: held.cues, pools: held.pools, error: held.error,
    settled: held.settled, milestone_done: held.done, archived_today: held.archived, pulls: held.pulls,
    mergeStrip: held.strip, mergePins: held.pins, jobsRead: held.jobsRead, rowsRead: held.rowsRead, reading, now, columns: held.columns,
  };
}

/** The reads index.html's head started while the bundle loaded (the name of the view it chose, the Star Map's query, then the view's read): the first connection takes them once, and every later one asks for itself. */
type EarlyRead = { name: string; query?: string; read: Promise<Pick<Response, "ok" | "json">>; jobs?: Promise<Pick<Response, "ok" | "json">> };
function takeEarlyRead(): EarlyRead | undefined {
  const w = globalThis as { __earlyRead?: EarlyRead };
  const early = w.__earlyRead;
  delete w.__earlyRead;
  return early;
}

/**
 * One read of the board (the Kanban's View model; on the Star Map its stored document, then its query over POST /graphql and its rows queries when it has any), the jobs over GET /api/jobs for the Star Map's view or once `wantJobs` asked,
 * then the streams that follow them (the Tasks event stream of GET /api/tasks, or on the Star Map the document's `tasks` subscription, and `jobs`, from the positions the reads answered, the merge Ledger's marks for the Star Map's view) and one health subscription (`watch`)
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
): { close(): void; view(next: BoardView): void; wantJobs(): void } {
  const stop = new AbortController();
  const views = new Map<BoardView, ViewDocument>();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let lost: ReturnType<typeof setTimeout> | undefined;
  let held: Held | null = null;
  /** Reads and follows the jobs on the connection that is open; null until a connection holds the board. */
  let readJobsNow: (() => void) | null = null;
  let jobsWanted = false;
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

  const hand = (kind?: Delta["kind"]) => {
    if (!held) return;
    if (shown && reading) {
      redo = true;
      return;
    }
    redo = reading;
    shown = true;
    handlers.snapshot(skyOf(held, reading, Date.now() / 1000 + skew), kind);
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
    readJobsNow = null;
    const name = view;
    const asked = { jobs: jobsWanted || name === "star-map", marks: name === "star-map" };
    let read: Read;
    let jobs: Jobs | null = null;
    let doc: ViewDocument | null = null;
    const early = takeEarlyRead();
    const limit = AbortSignal.any([stop.signal, AbortSignal.timeout(READ_TIMEOUT_MS)]);
    const late = new Promise<never>((_, fail) => limit.addEventListener("abort", () => fail(limit.reason)));
    late.catch(() => {});
    const query = (operationName: string) => post("/graphql", { method: "POST", body: JSON.stringify({ query: doc!.document, operationName }), signal: limit });
    /** A read's JSON body, given up on at `limit`. */
    const bodyOf = async <T>(asked: Promise<Pick<Response, "ok" | "json">>): Promise<T | undefined> => {
      const resp = await Promise.race([asked, late]);
      return resp.ok ? ((await Promise.race([resp.json(), late])) as T) : undefined;
    };
    /** A query's data. */
    const dataOf = async <T>(asked: Promise<Pick<Response, "ok" | "json">>): Promise<T> => {
      const data = (await bodyOf<{ data?: T }>(asked))?.data;
      if (!data) throw new Error("the board's read failed");
      return data;
    };
    try {
      const jobsRead = asked.jobs ? readJobs(post, early?.jobs) : null;
      jobsRead?.catch(() => {});
      const ahead = early?.name === name ? early : undefined;
      if (name === "kanban") {
        const model = await bodyOf<ViewModel>(ahead ? ahead.read : post(VIEW_MODEL_URL, { signal: limit }));
        if (!model) return end();
        read = readOfModel(model);
      } else {
        doc = views.get(name) ?? documentOf(ahead?.query ?? (await readView(name, post, limit)).query);
        views.set(name, doc);
        read = await dataOf<Read>(ahead ? ahead.read : query(doc.query));
      }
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
    if (doc?.rows.length) {
      held.rowsRead = false;
      // a page with nothing drawn paints its cards ahead of the rows; one holding a Board keeps it until they are in
      if (!shown) {
        fresh = true;
        hand();
      }
      // one at a time: reads the server runs at once answer no sooner, and each is slower for it
      for (const rows of doc.rows) {
        try {
          holdRows(held, Object.values((await dataOf<{ tasks: Record<string, GqlRow[]> }>(query(rows))).tasks).flat());
        } catch {
          return end();
        }
        if (over) return;
      }
      held.rowsRead = true;
    }
    [fresh, attempts] = [true, 0];
    const fold = (kind: Delta["kind"], changed: boolean) => void (changed && hand(kind));
    const followJobsFrom = (position: number) => streams.push(followJobs(position, { jobs: (list, error, beside) => fold("dags", foldJobs(held!, list, error, beside)), end }, post));
    streams.push(doc
      ? follow<GqlChange>(doc.document, "tasks", read.tasks.position, { change: (c) => fold("task", foldChange(held!, c)), end }, post, doc.subscription)
      : followEvents<TaskChange>(`/api/tasks?from=${read.tasks.position}`, { change: (c) => fold("task", foldTaskChange(held!, c)), end }, post));
    if (jobs) followJobsFrom(jobs.position);
    if (asked.marks) streams.push(openLedger("MERGED", { head: (page) => fold("ledgers", foldMarks(held!, page)), rows: (_, marks) => fold("ledgers", foldMarks(held!, marks)) }, post));
    let jobsStarted = !!jobs;
    readJobsNow = async () => {
      if (jobsStarted || over) return;
      jobsStarted = true;
      const list = await readJobs(post).catch(() => null);
      if (over) return;
      if (!list) return end();
      fold("dags", foldJobs(held!, list.items, list.error, list));
      followJobsFrom(list.position);
    };
    hand();
    if (jobsWanted) void readJobsNow();
  }

  void connect();
  return {
    wantJobs() {
      jobsWanted = true;
      void readJobsNow?.();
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
