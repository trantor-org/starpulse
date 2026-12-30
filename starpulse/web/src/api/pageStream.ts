// The board the page draws: one read of the board, the reads its view adds, then the subscriptions that follow them.

import type {
  AccountV1,
  BoardLevel,
  OutlineRow,
  ProgressModel,
  ReviewLevel,
  TaskChangeV1,
  SessionV1,
  Cue,
  Dag,
  Domain,
  GraphMachine,
  JobsModel,
  Pool,
  Pull,
  RawTask,
  Roles,
  Settled,
  Snapshot,
  Suns,
  TiedJob,
} from ".";
import { apiFetch, holdPlace, inTurn } from "./apiFetch";
import { epochResponse } from "./instants";
import { openHealth, type Health, type Watch } from "./health";
import { trailRows } from "./machineRows";
import { dayBefore, KANBAN_READS, kanbanReads, longestKeep } from "./kanbanReads";
import type { Ask } from "./v1";
import { applyJobsChange, followJobs, READ_TIMEOUT_MS, readJobs, type JobsRead } from "./jobReads";
import { GRACE_MS, LOST_MS, retryWait } from "./retry";
import { keep } from "./same";
import { setTaskPrefix } from "./taskPrefix";
import { followEvents, type Ended, type Post } from "./subscribe";
import { peekBootRead } from "../shared/bootRead";
import { deriveTies, stepMachines } from "./ties";
import { progressRead, starRead, wholeRows, type Rounds } from "./starReads";
import { foldTaskChange } from "./taskChange";
import { taskWrites } from "./taskWrites";
import { streamedLinks } from "./streamedLinks";
import { newestByTask, storedOf } from "../render/sky";
import { upper } from "../shared/upper";

/** One event of a page stream, which holds one of the three; the Star Map's sends no session. */
type PageEvent = { health?: Health; task?: TaskChangeV1; session?: SessionV1; account?: AccountV1 };

/** What the connection is doing: up, down after the server announced a restart, down with no announcement, or down for LOST_MS. `stale` is the page still showing the Board it held when the connection dropped, until the new read is handed over. `outdated` is a page the served release refuses, which hears nothing more. */
export type Link = "live" | "restarting" | "retrying" | "offline" | "stale" | "outdated";

export interface StreamHandlers {
  /** The sky as it stands: the read, then that read folded with every change after it. */
  snapshot(sky: Snapshot): void;
  /** Resolves once the cards the first snapshot handed over are on screen; absent, they are taken as shown at once. */
  shown?(): Promise<void>;
  /** Whether the connection is up. */
  live(on: boolean): void;
  /** What the connection is doing, each time that changes: `restarting` from the server's announcement, even while the connection is still open. */
  link?(state: Link): void;
  /** The server named a page build other than the one the page holds, once per such build, once that server has read its board. */
  build?(id: string): void;
  /** How many seconds the server's clock is ahead of the page's, from the server's time on each health event. */
  clock?(skew: number): void;
  /** A task's trace read failed, so its lane path stays unread until it is asked again. */
  traceFailed?(task: string): void;
}

/** What a page reads: the Kanban's list and detail reads (`kanbanReads`) or the Star Map's (`starRead`). */
export type BoardView = "kanban" | "star-map";

export interface GqlPull {
  repo: string;
  number: number;
  state: string;
  isDraft: boolean;
  checksVerdict: "passed" | "failed" | "pending";
  checksSettled: boolean;
  conflictVerdict: "mergeable" | "conflicted" | "unknown";
  threads: number;
  url: string;
  delivered?: boolean | null;
}
export type GqlTask = Pick<
  RawTask,
  "id" | "title" | "state" | "created" | "entered" | "assignee" | "labels" | "frozen"
> &
  Partial<
    Pick<
      RawTask,
      "impact" | "urgency" | "source" | "type" | "workable" | "description" | "skill" | "awaiting" | "worked" | "size"
    >
  > & {
    /** When the task was last written: `taskWrites` holds it, never the card. */
    updated?: number;
    /** What names a Task's sessions on the Kanban, and what an edit of it sends back. */
    uuid?: string;
    /** Asked by the Kanban's view alone, as every field below this one is: the Star Map's card holds the ones its first draw and panel read. */
    pauseReason?: string;
    model: string | null;
    effort: string | null;
    milestone?: { key: string } | null;
    dependencies: {
      kind: "TASK" | "INCIDENT" | "OPERATOR";
      source: string | null;
      task: { key: string } | null;
      criterion: number | null;
      done?: boolean;
    }[];
    prs: GqlPull[];
    startCriteria?: RawTask["start_criteria"];
  };
export type GqlSettled = Omit<Settled, "model" | "effort"> & {
  id: string;
  model: string | null;
  effort: string | null;
};
type GqlMachineTask = Pick<RawTask, "id" | "title" | "model" | "task" | "state" | "steps" | "active" | "trail">;
/** A row, `from` the state its newest entry left when a history read brought it. */
export type GqlRow = GqlMachineTask & { machine: string; from?: string | null };
export interface Read {
  tasks: {
    position: number;
    items: GqlTask[];
    settled: GqlSettled[];
    milestoneDone: { milestone: string; done: number }[];
    machineTasks?: GqlRow[];
  };
  board: {
    taskPrefix: string;
    roles: Roles;
    phaseMachine: string | null;
    machines: GraphMachine[];
    layout: BoardLevel[];
    review?: ReviewLevel | null;
  };
  /** Each open milestone's `done` and `total`, which the Kanban's outline draws: null until they are read; a Star Map read has none. */
  milestones?: OutlineRow[] | null;
  /** Every harness's sessions, which the Kanban's cards say what their holders do from: null until they are read; a Star Map read has none. */
  sessions?: SessionV1[] | null;
  kindPaths?: Held["kindPaths"];
  timeBudgets?: Held["timeBudgets"];
}

/** The page's label for each checks verdict. */
const CHECKS = { PASSED: "pass", FAILED: "failing", PENDING: "pending" } as const;
const pullOf = (p: GqlPull): Pull => ({
  repo: p.repo,
  number: p.number,
  url: p.url,
  checks: CHECKS[upper(p.checksVerdict)],
  threads: p.threads,
  merged: upper(p.state) === "MERGED",
  closed: upper(p.state) === "CLOSED",
  draft: p.isDraft,
  conflicting: upper(p.conflictVerdict) === "CONFLICTED",
  merge_sha: null,
  merged_at: null,
  stale: false,
  delivered: p.delivered === true,
});

/** One dependency as a read answers it. */
type Waited = {
  kind: string;
  source?: string | null;
  task?: { key: string } | null;
  criterion?: number | null;
  done?: boolean;
};

/** A dependency as the card holds it: the key waited on, `#N` naming the criterion when it waits on one. */
export const dependencyOf = ({ task, criterion }: Waited) =>
  `${task?.key ?? ""}${criterion == null ? "" : `#${criterion}`}`;

/** The key of the task a dependency waits on, its criterion left off. */
export const waitedKey = (dependency: string) => dependency.split("#")[0];

/** The dependencies an incident's unfinished park made, none as undefined so a card without one holds nothing for it. */
export const parksOf = (dependencies: Waited[]) => {
  const parks = dependencies
    .filter((d) => upper(d.kind) === "INCIDENT" && !d.done)
    .map((d) => ({ id: dependencyOf(d), source: d.source ?? "" }));
  return parks.length ? parks : undefined;
};

/** The links a card holds of `dependencies`. */
export const linksOf = (dependencies: Waited[]) => ({
  dependencies: dependencies.map(dependencyOf),
  parks: parksOf(dependencies),
});

/** A task as the page's card holds it: the view's fields renamed to the card's. */
const taskOf = ({
  model,
  effort,
  prs,
  startCriteria,
  milestone,
  dependencies,
  pauseReason,
  updated: _updated,
  ...t
}: GqlTask): RawTask => ({
  ...t,
  model: model ?? "",
  effort: effort ?? "",
  milestone: milestone?.key ?? "",
  dependencies: dependencies.map(dependencyOf),
  incident_parks: parksOf(dependencies),
  workable_since: t.workable ? t.entered : null,
  pause_reason: pauseReason,
  prs: prs.map((p) => p.url),
  start_criteria: startCriteria,
});
export const settledOf = (s: GqlSettled): Settled => ({
  at: s.at,
  created: s.created,
  labels: s.labels,
  milestone: s.milestone,
  model: s.model ?? "",
  effort: s.effort ?? "",
  state: s.state,
  title: s.title,
});

/** The State an archived task is in, when the Board keeps it apart from Done. */
export const archivedLane = ({ done, final }: Pick<Roles, "done" | "final">) => (done && final !== done ? final : null);

/** The milestone a settled task counts toward in `milestone_done`: the one it completed in (settled in the `completing` State), if any. */
const completedIn = (completing: string | null | undefined, entry: Settled | null | undefined) =>
  completing && entry?.state === completing && entry.milestone ? entry.milestone : null;

/** `done` with a task's settling `was` taken back and `now` counted; `done` itself when neither counts. */
export function recount(
  done: Record<string, number>,
  completing: string | null | undefined,
  was: Settled | undefined,
  now: Settled | undefined,
): Record<string, number> {
  const [from, to] = [completedIn(completing, was), completedIn(completing, now)];
  if (from === to) return done;
  const next = { ...done };
  if (from) next[from] = (next[from] ?? 0) - 1;
  if (to) next[to] = (next[to] ?? 0) + 1;
  return next;
}

/** Everything one connection's reads and changes add up to. */
export interface Held {
  /** The milestone counts the Kanban last read; null until a Kanban read holds them. */
  milestones?: OutlineRow[] | null;
  /** Every harness's sessions as last read and streamed; null until a Kanban read holds them. */
  sessions?: SessionV1[] | null;
  /** Each account as the Kanban's stream last sent it, which holds them all from its connect. */
  accounts?: AccountV1[];
  cards: Map<string, RawTask>;
  others: Map<string, Map<string, RawTask>>;
  pulls: Record<string, Pull[]>;
  settled: Record<string, Settled>;
  done: Record<string, number>;
  roles: Roles;
  /** The machine whose phases a Task in the working State goes through, as the Board declares it; null when it declares none. */
  phaseMachine: string | null;
  machines: GraphMachine[];
  layout: BoardLevel[];
  review: ReviewLevel | null;
  /** The phases each kind's Tasks take, in order, by kind; absent until a Kanban read holds them. */
  kindPaths?: Record<string, string[]>;
  /** The seconds a Task is meant to take in the working lane, by kind then size; absent until a Kanban read holds them. */
  timeBudgets?: Record<string, Record<string, number>>;
  /** Each traced task's lane path as its trace read brought it: every lane it entered, oldest first. */
  lanePaths: Record<string, NonNullable<RawTask["trail"]>>;
  /** The In Progress level's model; null until the page asked for it and it answered. */
  progress: ProgressModel | null;
  /** The screens below In Progress, each once the page asked for its machine and the read answered. */
  suns: Suns;
  /** The Jobs model the page built from the jobs read; null until they are read. */
  jobs: JobsModel | null;
  dags: Dag[];
  /** The jobs tied to the Board that the jobs read did not list. */
  tied: TiedJob[];
  domains: Domain[];
  cues: Cue[];
  pools: Pool[];
  error: string | null;
  /** Whether the jobs were read: a page that never asked for them holds none, which is no empty list of jobs. */
  jobsRead: boolean;
}

/** Holds cards the page holds none of yet, so each is set whole: `keep` and `upsertCard` pair one with a card that is not there. */
function holdCards(held: Held, tasks: readonly GqlTask[]) {
  for (const t of tasks) {
    held.cards.set(t.id, taskOf(t));
    taskWrites.mark(t.id, t.updated);
    if (t.prs.length) held.pulls[t.id] = t.prs.map(pullOf);
  }
}

export const hold = (read: Read, jobs: JobsRead | null): Held => {
  setTaskPrefix(read.board.taskPrefix);
  streamedLinks.clear();
  const held: Held = {
    cards: new Map(),
    others: new Map(),
    pulls: {},
    settled: Object.fromEntries(read.tasks.settled.map((s) => [s.id, settledOf(s)])),
    done: Object.fromEntries(read.tasks.milestoneDone.map((m) => [m.milestone, m.done])),
    roles: read.board.roles,
    phaseMachine: read.board.phaseMachine,
    machines: read.board.machines,
    layout: read.board.layout,
    review: read.board.review ?? null,
    progress: null,
    suns: {},
    jobs: null,
    dags: [],
    tied: [],
    domains: [],
    cues: [],
    pools: [],
    error: null,
    jobsRead: false,
    lanePaths: {},
    milestones: read.milestones,
    sessions: read.sessions,
  };
  holdCards(held, read.tasks.items);
  holdRows(held, read.tasks.machineTasks ?? []);
  if (jobs) {
    held.tied = jobs.tied;
    foldJobs(held, jobs.model);
  }
  return held;
};

export function upsertCard(held: Held, t: GqlTask): boolean {
  const before = held.cards.get(t.id);
  const left = before && before.state !== t.state ? before.state : before?.previous;
  // the phase and side machine come from the rows (`rephase`), which a card's change does not touch
  const card = keep<RawTask | undefined>(before, {
    ...taskOf(t),
    ...(before?.stored !== undefined && { stored: before.stored, skill: before.skill }),
    // the lane it left comes from the Board's history, not the listed card: a move seen here leaves the one it was drawn in
    ...(left !== undefined && { previous: left }),
  })!;
  const pulls = keep(held.pulls[t.id], t.prs.map(pullOf));
  const pullsChanged = pulls !== held.pulls[t.id];
  if (pullsChanged)
    held.pulls = pulls.length
      ? { ...held.pulls, [t.id]: pulls }
      : Object.fromEntries(Object.entries(held.pulls).filter(([id]) => id !== t.id));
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

/** The `steps` past the last of `trail`. */
const after = <T extends { at: number }>(steps: T[], trail: T[]) =>
  steps.filter((step) => step.at > (trail.at(-1)?.at ?? 0));

/** `held` with `rows` set, a trail already held longer than the one a row brings kept; whether anything differs. */
function holdRows(held: Held, rows: GqlRow[]): boolean {
  let changed = false;
  for (const { machine, from, ...t } of rows) {
    // the Board's row is the task's lane path; its cards hold where each task sits
    if (machine === "board") {
      const card = held.cards.get(t.id);
      // an entry that stayed in its lane left none
      if (card && from !== undefined && from !== t.state && card.state === t.state && card.previous !== from) {
        held.cards.set(t.id, { ...card, previous: from });
        changed = true;
      }
      if (!t.trail) continue;
      // a lane path only grows: a shorter one is an older read answering last
      if ((t.trail?.length ?? 0) < (held.lanePaths[t.id]?.length ?? 0)) continue;
      const path = keep(held.lanePaths[t.id], t.trail ?? [])!;
      if (path !== held.lanePaths[t.id]) [held.lanePaths, changed] = [{ ...held.lanePaths, [t.id]: path }, true];
      continue;
    }
    const row = held.others.get(machine)?.get(t.id),
      before = row?.trail ?? [],
      read = t.trail ?? [];
    // a change that landed while the rows were read is newer than they are: it stays, behind the trail they bring
    let next = t;
    if (row && (row.active ?? 0) > (t.active ?? 0)) {
      const later = after(before, read);
      next = {
        ...row,
        trail: [...read, ...later],
        // a row a list read brought says no count, so the one read with the trail stands, with the steps since
        ...(row.steps == null && t.steps != null && { steps: t.steps + later.length }),
      };
    } else if (before.length > read.length) {
      // a list read brings no trail, and so no count: the one read with the trail held stands while the row has not moved
      const steps = t.trail || t.active !== row!.active ? t.steps : row!.steps;
      next = { ...t, steps, trail: [...before, ...after(read, before)] };
    }
    changed = upsertOther(held, machine, next) || changed;
  }
  return changed;
}

/**
 * Each card's phase, when it entered it, when its rows last moved there and the machine it runs, from the rows held: a listed
 * Task carries none of them. A Task in the working lane takes them as the server's `phase_of` picks them; one in any other lane has none.
 */
function rephase(held: Held) {
  const inner = held.machines.find(
    (m) => m.name === held.machines.find((b) => b.name === "board")?.submachines?.[0]?.machine,
  );
  if (!inner) return;
  const indexed = new Map<string, Map<string, RawTask>>();
  /** A Task's newest row on `machine`. */
  const rowOf = (machine: string, task: string) => {
    let rows = indexed.get(machine);
    if (!rows) indexed.set(machine, (rows = newestByTask(held.others.get(machine)?.values() ?? [])));
    return rows.get(task);
  };
  const links = (inner.submachines ?? []).filter((l) => l.machine !== inner.name);
  const phases = new Set((inner.states ?? []).map((s) => s.id));
  for (const [id, card] of held.cards) {
    const working = card.state === held.roles.working,
      row = working ? rowOf(inner.name, id) : undefined,
      since = row?.active ?? 0;
    // the phase machine's row names the phase, unless it finished with the task before this stay
    const final = inner.states.find((s) => s.id === row?.state)?.final,
      stands = row && !(final && since < (card.entered ?? 0)) ? row.state : null;
    const linked = links.flatMap((link) => {
      const at = working && (!stands || link.state === stands) && rowOf(link.machine, id);
      return at ? [{ link, at, active: at.active ?? 0 }] : [];
    });
    const found = linked.sort((a, b) => b.active - a.active)[0];
    // a working Task with no phase row is in the first phase of its kind's path, since it entered the lane
    const first =
      working && !row && !found ? held.kindPaths?.[upper(card.kind ?? "")]?.find((p) => phases.has(p)) : undefined;
    const phase = found?.link.state ?? row?.state ?? first ?? null,
      own = first ? (card.entered ?? 0) : row?.state === phase ? since : 0,
      phaseActive = phase ? Math.max(found?.active ?? 0, own) : null,
      // the first phase of a stay starts with it, before the phase machine records a move
      phaseEntered = phase ? own || (row ? phaseActive : (card.entered ?? phaseActive)) : null,
      side = found?.link.machine ?? null;
    const now = storedOf(card);
    if (
      (now.phase ?? null) === phase &&
      (now.phaseActive ?? null) === phaseActive &&
      (now.phaseEntered ?? null) === phaseEntered &&
      (card.skill?.name ?? null) === side
    )
      continue;
    held.cards.set(id, {
      ...card,
      stored: { phase, phaseActive, phaseEntered },
      skill: (side ? { name: side } : null) as RawTask["skill"],
    });
  }
}

/** `rows` with `row` in the place of the one `same` names, else at the end; null when that changes nothing. */
function upsert<T>(rows: T[], row: T, same: (held: T) => boolean): T[] | null {
  const at = rows.findIndex(same);
  if (at < 0) return [...rows, row];
  const next = keep(rows[at], row);
  return next === rows[at] ? null : rows.with(at, next!);
}

/** `held` with one harness session as the stream sends it; whether it differs. */
function holdSession(held: Held, row: SessionV1): boolean {
  const rows = upsert(held.sessions ?? [], row, (s) => s.harness === row.harness && s.session === row.session);
  if (rows) held.sessions = rows;
  return !!rows;
}

const sameAccount = (a: AccountV1, b: AccountV1) => a.harness === b.harness && a.name === b.name;

/** `held` with one account as the stream sends it; whether it differs. */
function holdAccount(held: Held, account: AccountV1): boolean {
  const rows = upsert(held.accounts ?? [], account, (a) => sameAccount(a, account));
  if (rows) held.accounts = rows;
  return !!rows;
}

/** `held` with the Jobs model folded in, a row the model leaves as it was keeping its reference; whether anything differs. The Star Map's own parts (the jobs, domains, cues and pools) are read from it. */
function foldJobs(held: Held, model: JobsModel): boolean {
  const first = !held.jobsRead;
  held.jobsRead = true;
  const rows = keep(held.jobs?.rows ?? [], model.rows, (r) => r.name);
  const jobs = keep<JobsModel | null>(held.jobs, { ...model, rows })!;
  if (jobs === held.jobs) return first;
  Object.assign(held, {
    jobs,
    dags: rows.map((r) => r.job),
    domains: jobs.domains,
    cues: jobs.cues,
    pools: jobs.pools,
    error: jobs.error,
  });
  return true;
}

/** The snapshot the page draws from what is held, at `now`. */
export function skyOf(held: Held, reading: boolean, now: number): Snapshot {
  rephase(held);
  const steps = stepMachines(held.machines);
  const flows = held.machines
    .filter((m) => !steps.includes(m.name))
    .map((machine) => ({
      name: machine.name,
      machine,
      agents: [
        ...(machine.name === "board"
          ? held.cards
          : (held.others.get(machine.name) ?? new Map<string, RawTask>())
        ).values(),
      ],
      names: [] as string[],
    }));
  const ties = deriveTies(flows, held.machines);
  return {
    flows: flows.map((f) => (f.name === "board" ? f : { ...f, ...ties[f.name] })),
    graphs: [...flows.map((f) => f.name), "runs"],
    roles: held.roles,
    layout: held.layout,
    review: held.review,
    progress: held.progress,
    suns: held.suns,
    steps,
    jobs: held.jobs,
    dags: held.dags,
    tied: held.tied,
    domains: held.domains,
    cues: held.cues,
    pools: held.pools,
    error: held.error,
    lanePaths: held.lanePaths,
    settled: held.settled,
    milestone_done: held.done,
    pulls: held.pulls,
    jobsRead: held.jobsRead,
    reading,
    now,
    milestones: held.milestones,
    sessions: held.sessions,
    accounts: held.accounts,
    timeBudgets: held.timeBudgets,
  };
}

type Early = Promise<Pick<Response, "ok" | "json">>;
/** The reads index.html's head started while the bundle loaded: the name of the view it chose and that view's reads by URL. The first connection takes them once, and every later one asks for itself. */
type EarlyRead = { name: string; urls?: Record<string, Early> };
/** The times of a head's answer are read as every later one's; a read the connection leaves unused may fail unheard. */
const timed = (read: Early) => {
  const answer = read.then(epochResponse);
  answer.catch(() => {});
  return answer;
};
function takeEarlyRead(): EarlyRead | undefined {
  const w = globalThis as { __earlyRead?: EarlyRead };
  const early = w.__earlyRead;
  delete w.__earlyRead;
  return early;
}

/**
 * One read of the board (the reads of the view shown; the Star Map's holds the open Tasks' machine rows alone, so `wantRows`
 * reads the machines' whole ones), the jobs of GET /api/v1/jobs for the Star Map's view or once `wantJobs` asked,
 * and, until the board is read, the health stream (`watch`), which the view's one stream then replaces: the health, the
 * Task changes from the position the read answered and on the Kanban the sessions, beside the job runs' stream of GET /api/v1/jobs. The health
 * says whether the server announced a restart, whether it is still reading its board, which page build it serves and what time it
 * is. Any of them ending ends the connection: the page reads again at once, then after 250 ms, 500 ms and so on up to RETRY_CAP_MS, and
 * a position the server no longer holds (a 410) is read again at once. A dropped page whose network returns, or that is shown again,
 * gives up its attempt and reads at once. A page holds what it drew through the drop; its link says so, or that the server is restarting, only when it is not back to the server's whole Board within GRACE_MS.
 */
export function openStream(
  handlers: StreamHandlers,
  post: Post = apiFetch,
  watch: Watch = (on) => openHealth(on, post),
  view: BoardView = "star-map",
): {
  close(): void;
  view(next: BoardView): void;
  wantJobs(): void;
  wantProgress(): void;
  wantRows(machines: readonly string[]): void;
  wantSuns(machine: string): void;
  wantTrace(task: string, machine: string): void;
} {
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
  /** Reads the whole rows of the machines asked for on the connection that is open, each once; null until a Star Map connection holds the board. */
  let readRowsNow: (() => void) | null = null;
  const rowsWanted = new Set<string>();
  /** Reads the screens of the machines asked for on the connection that is open, each once; null until a Star Map connection holds the board. */
  let readSunsNow: (() => void) | null = null;
  const sunsWanted = new Set<string>();
  /** Reads a task's trail on `machine` (none: every one) on the connection that is open, once; null until a connection holds the board. */
  let readTraceNow: ((task: string, machine?: string) => void) | null = null;
  /** Trails asked for before the open connection could read one: the first picture is handed over ahead of that. */
  const tracesWanted: [task: string, machine: string][] = [];
  let skew = 0;
  /** What is open now: closed when the connection ends, whichever of its streams ended it. */
  let open: { close(): void } | null = null;
  /** A restarted server's partial Board is not handed over once the page has drawn one: the page keeps its own until the server has read its board. */
  let shown = false;
  /** Set once a first draw ahead of the whole read is on the page: a drop keeps it as it keeps a whole Board. It does not set `shown`, which would hold back that read while the server is still reading. */
  let drawn = false;
  /** Set once the Star Map has been handed over, in part or whole. */
  let mapped = false;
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
  /** End every connection and timer for good. */
  function halt() {
    stop.abort();
    clearTimeout(timer);
    clearTimeout(lost);
    clearTimeout(grace);
    open?.close();
  }
  const drop = () => {
    shown ||= drawn;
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

  /** The served release no longer takes this page's requests: nothing more is asked of it, and `served` is reported as the build to reload onto unless one already was. */
  const retire = (served: string) => {
    halt();
    say("outdated");
    if (told === null) handlers.build?.((told = served));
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
    const end = (why: Ended = "closed", served = "") => {
      if (over) return;
      over = true;
      streams.forEach((s) => s.close());
      if (why === "reread") void connect();
      else if (why === "outdated") retire(served);
      else drop();
    };
    /** Aborted when the page gives this connection up, its board reads with it; the jobs read takes no signal. */
    const givenUp = new AbortController();
    const ended = AbortSignal.any([stop.signal, givenUp.signal]);
    open = { close: () => ((over = true), givenUp.abort(), streams.forEach((s) => s.close())) };
    [reading, connected, fresh] = [true, false, false];
    const health = watch({ health: onHealth, end });
    streams.push(health);
    readJobsNow = readProgressNow = readRowsNow = readSunsNow = null;
    readTraceNow = null;
    const name = view;
    const onStarMap = name === "star-map";
    const asked = { jobs: jobsWanted || onStarMap };
    let read: Read;
    /** The reads the Kanban's cards draw ahead of, asked once they show. */
    let later: Awaited<ReturnType<ReturnType<typeof kanbanReads>["first"]>>["later"] | null = null;
    let jobs: JobsRead | null = null;
    /** The Kanban's reads on this connection; null while it reads the Star Map. */
    let kanban: ReturnType<typeof kanbanReads> | null = null;
    /** Set once the first read is in: a read after it has its own limit, and takes no answer of the head's. */
    let opened = false;
    /** The machines read on this connection. */
    let machines: ReturnType<typeof kanbanReads>;
    const early = takeEarlyRead();
    const limit = AbortSignal.any([ended, AbortSignal.timeout(READ_TIMEOUT_MS)]);
    const late = new Promise<never>((_, fail) => limit.addEventListener("abort", () => fail(limit.reason)));
    late.catch(() => {});
    /** The reads the load waits on wait their turn, the head's counted among them. */
    const load = inTurn(post, ended);
    Object.values(early?.urls ?? {}).forEach((read) => holdPlace(Promise.race([read, late])));
    /** Set once the whole read is in: what is read after that is asked for on its own. */
    let loaded = false;
    /** A read asked after the first, under a limit of its own. */
    const within =
      (send: Post): Ask =>
      async <T>(url: string) => {
        const resp = await send(url, { signal: AbortSignal.any([ended, AbortSignal.timeout(READ_TIMEOUT_MS)]) });
        return resp.ok ? ((await resp.json()) as T) : undefined;
      };
    const own = within(post),
      behind = within(load);
    /** A read's JSON body, given up on at `limit`. */
    const bodyOf = async <T>(asked: Promise<Pick<Response, "ok" | "json">>): Promise<T | undefined> => {
      const resp = await Promise.race([asked, late]);
      return resp.ok ? ((await Promise.race([resp.json(), late])) as T) : undefined;
    };
    const startJobs = () => {
      const read = asked.jobs ? readJobs(load) : null;
      read?.catch(() => {});
      return read;
    };
    try {
      let jobsRead: ReturnType<typeof startJobs> = null;
      const ahead = early?.name === name ? early : undefined;
      // the first read shares its limit and takes the head's answers
      const ask: Ask = async <T>(url: string) => {
        if (opened) return (loaded ? own : behind)<T>(url);
        const head = ahead?.urls?.[url];
        return bodyOf<T>(head ? timed(head) : load(url, { signal: limit }));
      };
      machines = kanbanReads(ask);
      if (name === "kanban") {
        kanban = machines;
        const cards = kanban.first(
          () => Date.now() / 1000 + skew,
          () => {
            const settings = peekBootRead();
            return settings && Promise.race([settings, late]);
          },
        );
        jobsRead = startJobs(); // behind the reads the first cards wait on
        ({ read, later } = await cards);
      } else {
        const star = await starRead(ask, machines);
        if (over) return;
        // the map draws the open Tasks first. A map already drawn stays until the whole read is in, or its finished
        // Tasks would leave and come back; so does a drawn Board while the server, still reading, answers part of one
        if (!mapped && (!shown || !reading)) {
          handlers.snapshot(skyOf(hold(star.read, null), true, Date.now() / 1000 + skew));
          drawn = mapped = true;
        }
        // the hand-over queues the map's draw: the other reads are asked behind it
        await null;
        if (over) return;
        opened = true;
        read = await star.later(dayBefore(Date.now() / 1000 + skew), () => void (jobsRead = startJobs()));
      }
      opened = true;
      if (jobsRead) jobs = await jobsRead.catch(() => null);
    } catch {
      return end();
    }
    // the tasks read is kept while the jobs read alone is asked once more; a second failure drops the connection
    if (asked.jobs && !jobs && !over) {
      await new Promise((wait) => setTimeout(wait, retryWait(1)));
      jobs = over ? null : await readJobs(load).catch(() => null);
    }
    if (over) return;
    if (asked.jobs && !jobs) return end();
    const next = hold(read, jobs);
    if (later) {
      // the page's first Board draws its cards at once, flagged partial so what follows is placed as a page load
      if (!shown) {
        handlers.snapshot(skyOf(next, true, Date.now() / 1000 + skew));
        drawn = true;
      }
      try {
        await handlers.shown?.();
        if (over) return;
        const rest = await later();
        holdCards(next, rest.cards);
        holdRows(next, rest.rows);
        next.settled = Object.fromEntries(rest.settled.map((s) => [s.id, settledOf(s)]));
        next.milestones = rest.milestones;
        next.sessions = rest.sessions;
        next.kindPaths = rest.kindPaths;
        next.timeBudgets = rest.timeBudgets;
        next.machines = keep(next.machines, machines.machines(), (m) => m.name);
      } catch {
        return end();
      }
      if (over) return;
    }
    const carried = !!kanban && !!held?.accounts?.length;
    // a screen that is open keeps its places and accounts until this connection has read them again
    if (held) {
      next.suns = held.suns;
      next.accounts = held.accounts;
    }
    held = next;
    loaded = true;
    mapped ||= !kanban;
    fresh = true;
    let progressAsked = false;
    /** `read` run one at a time; a call that lands during a run asks for one more. */
    const coalesced = (read: () => Promise<void>) => {
      let busy = false;
      let stale = false;
      return async (): Promise<void> => {
        stale = true;
        if (busy) return;
        busy = true;
        while (stale && !over) {
          stale = false;
          await read();
        }
        busy = false;
      };
    };
    // the Board's read holds no trail a level needs: each working Task in qa has its rows read for its round and lenses
    const rounds: Rounds = new Map();
    const loadProgress = coalesced(async () => {
      rephase(held!);
      const { cards, roles, phaseMachine } = held!;
      const model = await progressRead(own, machines, cards.values(), roles.working, phaseMachine, rounds).catch(
        () => null,
      );
      if (over) return;
      if (!model) return end();
      held!.progress = model;
      hand();
    });
    const fold = (changed: boolean) => void (changed && hand());
    // the stream says nothing of an account that left settings, so one carried over is dropped once the list lacks it
    if (carried)
      void own<{ accounts: AccountV1[] }>(KANBAN_READS.accounts).then(
        (list) => {
          if (over || !list) return;
          const before = held!.accounts ?? [];
          held!.accounts = before.filter((a) => list.accounts.some((b) => sameAccount(a, b)));
          fold(held!.accounts.length < before.length);
        },
        () => {},
      );
    const followJobsFrom = (position: number) =>
      streams.push(
        followJobs(
          position,
          { jobs: (change) => fold(held!.jobs ? foldJobs(held!, applyJobsChange(held!.jobs, change)) : false), end },
          post,
        ),
      );
    // a read that fails leaves the counts held until the next change that moves them
    const loadMilestones = coalesced(async () => {
      const rows = await kanban!.milestones(held!.cards.values(), held!.roles.done);
      if (rows && !over) fold(held!.milestones !== (held!.milestones = keep(held!.milestones, rows)));
    });
    /** What of a card the milestone counts are read for. */
    const counted = (id: string) => {
      const card = held!.cards.get(id);
      return card?.milestone ? `${card.milestone}|${card.state === held!.roles.done}` : "";
    };
    const apply = (sent: TaskChangeV1) => {
      const c = machines.changed(sent);
      if (!c) return;
      const phase = held!.cards.get(c.id)?.stored?.phase,
        before = counted(c.id);
      held!.machines = keep(held!.machines, machines.machines(), (m) => m.name);
      const was = held!.cards.get(c.id)?.state,
        closed = (!!was && was === held!.roles.done) || !!held!.settled[c.id];
      const moved = foldTaskChange(held!, c);
      rephase(held!);
      // a lane change lengthens the lane path of a Task already traced: what was read of it is read again
      const scopes = held!.cards.get(c.id)?.state !== was ? traced.get(c.id) : undefined;
      if (scopes) traced.delete(c.id);
      // the first read holds no rows of a done Task: its trace brings them once it is open again
      const reopened = !kanban && closed && c.card && c.card.state !== held!.roles.done;
      if (reopened || scopes?.has("")) readTraceNow!(c.id);
      else scopes?.forEach((machine) => readTraceNow!(c.id, machine));
      fold(moved);
      // a Task entering the working lane may hold phase rows from an earlier stay, which no change brings
      if (kanban && c.card && c.card.state === held!.roles.working && was !== c.card.state)
        void kanban.entered(c.id).then(
          (rows) => {
            if (over) return;
            const read = held!.machines !== (held!.machines = keep(held!.machines, kanban.machines(), (m) => m.name));
            fold(holdRows(held!, rows) || read);
          },
          () => end(),
        );
      if (kanban && counted(c.id) !== before) void loadMilestones();
      // a lens round's step or a Task's move between phases changes the rounds and lenses the In Progress level draws
      if (
        progressAsked &&
        ((machines.record(c.event?.machine ?? "")?.starMap as { round?: string } | undefined)?.round ||
          held!.cards.get(c.id)?.stored?.phase !== phase)
      ) {
        rounds.delete(c.id);
        void loadProgress();
      }
    };
    /** The changes held back, in order, while a machine one names is read. */
    let waiting: Promise<void> | null = null;
    const change = (c: TaskChangeV1) => {
      const missing = machines.missing(c);
      if (!waiting && !missing) return apply(c);
      const next: Promise<void> = Promise.all([waiting, missing]).then(() => {
        if (over) return;
        apply(c);
        if (waiting === next) waiting = null;
      });
      waiting = next;
    };
    // From here one stream carries the health, the task changes and, on the Kanban, the sessions: a browser opens six
    // connections to a cleartext origin, which every tab of it shares. The sessions and accounts are sent as they stand,
    // then as they change.
    health.close();
    const follow = (e: PageEvent) => {
      // only a stream that answers resets the backoff: good reads ahead of a refused one do not
      attempts = 0;
      if (e.health) onHealth(e.health);
      else if (e.task) change(e.task);
      else if (e.session) fold(holdSession(held!, e.session));
      else if (e.account) fold(holdAccount(held!, e.account));
    };
    streams.push(
      followEvents<PageEvent>(
        `${KANBAN_READS.stream}?from=${read.tasks.position}${kanban ? "&sessions=true&accounts=true" : ""}`,
        { change: follow, end },
        post,
      ),
    );
    if (jobs) followJobsFrom(jobs.position);
    let jobsStarted = !!jobs;
    readJobsNow = async () => {
      if (jobsStarted || over) return;
      jobsStarted = true;
      const list = await readJobs(post).catch(() => null);
      if (over) return;
      if (!list) return end();
      held!.tied = list.tied;
      fold(foldJobs(held!, list.model));
      followJobsFrom(list.position);
    };
    readProgressNow = async () => {
      if (progressAsked || over) return;
      progressAsked = true;
      await loadProgress();
    };
    const whole = new Set<string>();
    /** The machines each traced task was read for, "" for every one at once. */
    const traced = new Map<string, Set<string>>();
    readRowsNow = kanban
      ? null
      : () => {
          const machines = [...rowsWanted].filter((machine) => !whole.has(machine));
          if (over || !machines.length) return;
          machines.forEach((machine) => whole.add(machine));
          // no level draws a row of a Task with no card, so a settled one is not named
          const finished = [...held!.cards.values()].filter((c) => c.state === held!.roles.done).map((c) => c.id);
          const read = async () => {
            return wholeRows(own, machines, longestKeep(await peekBootRead(), Date.now() / 1000 + skew), finished);
          };
          void read().then(
            (rows) => {
              if (over) return;
              fold(holdRows(held!, rows));
              // a traced row this read moved past has no count: it is read again, every machine at once if it was read so
              const again = rows
                .filter(({ machine, id }) => held!.others.get(machine)?.get(id)?.steps === undefined)
                .map(({ machine, id }) => [id, traced.get(id)?.has("") ? "" : machine] as const)
                // all are cleared before one is asked, so two rows of a Task ask for every machine once
                .filter(([id, scope]) => traced.get(id)?.delete(scope));
              for (const [id, scope] of again) readTraceNow!(id, scope);
            },
            () => end(),
          );
        };
    const sunsAsked = new Set<string>();
    readSunsNow = kanban
      ? null
      : () => {
          for (const machine of sunsWanted) {
            if (over || sunsAsked.has(machine)) continue;
            sunsAsked.add(machine);
            void machines.drawing(machine).then(
              (drawing) => {
                if (over) return;
                const { steps = [] } = drawing as { steps?: BoardLevel[] };
                const { suns } = held!;
                held!.suns = keep(suns, { ...suns, [machine]: steps });
                fold(held!.suns !== suns);
              },
              () => end(),
            );
          }
        };
    readTraceNow = (task, machine = "") => {
      const scopes = traced.get(task) ?? new Set<string>();
      if (scopes.has("") || scopes.has(machine) || over) return;
      traced.set(task, scopes.add(machine));
      // a read that fails is asked again by the next hover that wants it
      const forget = () => {
        scopes.delete(machine);
        if (!over) handlers.traceFailed?.(task);
      };
      void trailRows(own, task, machine, held!.machines).then(
        (rows) => (over ? forget() : fold(holdRows(held!, rows))),
        forget,
      );
    };
    hand();
    if (jobsWanted) void readJobsNow();
    // the In Progress level is the Star Map's
    if (name === "star-map" && progressWanted) void readProgressNow();
    readRowsNow?.();
    readSunsNow?.();
    for (const want of tracesWanted.splice(0)) readTraceNow(...want);
  }

  /** Give up the open connection and whatever retry is due, and connect now. */
  const reconnect = () => {
    open?.close();
    clearTimeout(timer);
    void connect();
  };
  /** A dropped page, one whose followed stream has not answered since, tries again at once: what it started before this may never answer. */
  const retryDropped = () => void (attempts && reconnect());
  globalThis.addEventListener?.("online", retryDropped, { signal: stop.signal });
  globalThis.document?.addEventListener?.(
    "visibilitychange",
    () => void (document.visibilityState === "visible" && retryDropped()),
    { signal: stop.signal },
  );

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
    wantRows(machines) {
      machines.forEach((machine) => rowsWanted.add(machine));
      readRowsNow?.();
    },
    wantSuns(machine) {
      sunsWanted.add(machine);
      readSunsNow?.();
    },
    wantTrace(task, machine) {
      if (readTraceNow) readTraceNow(task, machine);
      else tracesWanted.push([task, machine]);
    },
    close: halt,
    /** Read `next` from now on: an open connection ends and reads it at once, the Board it drew held until the new read is handed over. */
    view(next) {
      if (next === view) return;
      view = next;
      if (open && !stop.signal.aborted) reconnect();
    },
  };
}
