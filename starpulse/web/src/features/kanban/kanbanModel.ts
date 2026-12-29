// The Kanban view's cards and Interaction state: a Board task as a card, what the operator filters, folds and hides, and what a card says of
// its session. The columns are the board's lanes, and `host/derive.ts` places the cards in them.
import { KEEPS_DEFAULT, keptSince } from "../../shared/boardKeep";
import { storedOf, type Sky } from "../../render/sky";
import { instant } from "../../api/instants";
import { skillOf } from "../../render/skills";
import { parksOf, waitedKey } from "../../api/pageStream";
import type { TaskDetail, TaskRecord } from "./taskViewModel";
import type {
  AccountV1,
  Frozen,
  SessionV1,
  IncidentPark,
  MachineState,
  Move,
  Pull,
  RawTask,
  Roles,
  TrailStep,
} from "../../api";
import { ago } from "../../shared/clock";
import { sessionNickname } from "./nickname";
import { lower, upper } from "../../shared/upper";

/** The States the machine gives a lifecycle role, keyed by role: what stacking, the unheld chip, the Done cutoff and a lane's tone read. */
const lifecycleStates = ({ ready, waiting, working, review, verifying, attention, done }: Roles) => ({
  ready,
  waiting,
  working,
  review,
  verifying,
  attention,
  done,
});

/** The label a task carries while it owns an incident. */
export const INCIDENT_LABEL = "incident";

/** The role a State plays in the lifecycle columns, when it plays one. */
export const roleOf = (roles: Roles, state: string): string | undefined =>
  Object.entries(lifecycleStates(roles)).find(([, s]) => upper(s) === upper(state))?.[0];

/** The reason the task actor parked the task with, empty when the pause reason is not a fault: the card draws the actor-error chip for a non-empty one. */
export const actorFault = (pauseReason: string): string =>
  pauseReason.startsWith("Task actor fault:") ? pauseReason : "";

export interface KanbanTask {
  id: string;
  title: string;
  lane: string;
  /** The milestone key the snapshot carries (`m-76`); empty when the task has none. */
  milestone: string;
  labels: string[];
  /** The session that holds the task; empty when unheld. */
  assignee: string;
  /** The class of model and the effort the task's sessions run on; empty when it names none. */
  model?: string;
  effort?: string;
  dependencies: string[];
  /** The dependencies an incident's unfinished park holds the task on. */
  parks?: IncidentPark[];
  /** The parks whose owner is still open on the board: the card face names only these, while the modal keeps every park. */
  openParks?: IncidentPark[];
  /** Dependencies still on the Board and not Done. */
  openDeps: number;
  prs: Pull[];
  /** Why a task in the Needs attention lane waits for a person; empty otherwise. */
  pauseReason: string;
  /** The task's acceptance criteria and Definition of Done as the snapshot carries them; absent when the snapshot slims them off. */
  acceptanceCriteria?: { n: number; text: string; checked: boolean }[];
  definitionOfDone?: { n: number; text: string; checked: boolean }[];
  /** The lifecycle machine that last placed the task, the state it left it in and when (epoch seconds). */
  live: { machine: string; state: string; at: number; source?: string | null; skill?: string } | null;
  /** The phase a working task is in; null for one in none. */
  phase?: PhaseAt | null;
  /** The freeze the task actor holds the task in, who asked and why; absent or null when the task runs free. */
  frozen?: Frozen | null;
  /** The card's closed stays in the working lane; the one it is in now is `entered` until now. */
  worked?: { seconds: number; stays: number } | null;
  /** The seconds a task of its kind and size is meant to take in the working lane; null when the board sets none, absent until the page has read them. */
  timeBudget?: number | null;
  /** What the holder session is doing, from the harness's sessions; absent unless the task is held and working. */
  sessionActivity?: { state: "working" | "idle" | "unknown"; last_turn_at?: string | null } | null;
  /** The account the holder session runs on while it is down, which greys the card; absent otherwise and on a finished task. */
  downAccount?: AccountV1 | null;
  /** The event the task actor awaits for the task, which the card says in place of an idle or unknown session. */
  awaiting?: { event: string; pr?: number | null } | null;
  /** What a Waiting task waits on: its open event start criteria, as `subject` or `subject @ commit`. */
  waitsOn?: string[];
  /** The verdict on each Board column the task may move to, by state id; a column absent here has no transition. */
  moves: Record<string, Move>;
  /** When the task entered its column, epoch seconds; 0 when the server gave no time. */
  entered: number;
  /** When the task was created, epoch seconds; null when the board does not say. */
  created: number | null;
  /** Since when the task has been workable, epoch seconds; null when a dependency or its Start Criteria hold it. */
  workableSince: number | null;
  /** Every lifecycle machine the task is in: its state there, when it last moved, the machine's third-party source and its trail. */
  machines: {
    machine: string;
    state: string;
    at: number;
    source?: string | null;
    model?: string;
    steps?: number;
    trail: TrailStep[];
  }[];
}

/** Refresh the snapshot-sized card with the fields a successful full-record edit can change. */
export const applyTaskRecord = (task: KanbanTask, record: TaskRecord): KanbanTask => ({
  ...task,
  title: record.title,
  // a task with none stored draws the board's default, which the record does not carry
  model: record.model ?? task.model,
  effort: record.effort ?? task.effort,
  labels: record.labels,
  milestone: record.milestone,
  dependencies: record.dependencies,
  parks: task.parks?.filter((p) => record.dependencies.includes(p.id)),
});

/** What the operator chose to filter, fold or hide; each change returns a new value. */
export interface Prefs {
  /** The search bar's text: words matched against id, title and labels, `label:<name>` against labels alone. */
  query: string;
  /** The assignee to show; null shows any and an empty string shows the unassigned. */
  assignee: string | null;
  /** The milestone key to show; null shows any and an empty string shows the tasks with none. */
  milestone: string | null;
  folded: ReadonlySet<string>;
  hiddenMilestones: ReadonlySet<string>;
  hiddenTasks: ReadonlySet<string>;
}
export const NO_PREFS: Prefs = {
  query: "",
  assignee: null,
  milestone: null,
  folded: new Set(),
  hiddenMilestones: new Set(),
  hiddenTasks: new Set(),
};

const flip = (s: ReadonlySet<string>, key: string) => {
  const n = new Set(s);
  if (!n.delete(key)) n.add(key);
  return n;
};
const added = (s: ReadonlySet<string>, key: string) => new Set(s).add(key);
const dropped = (s: ReadonlySet<string>, key: string) => {
  const n = new Set(s);
  n.delete(key);
  return n;
};

/** A milestone folds in every column at once. */
export const toggleFold = (p: Prefs, milestone: string): Prefs => ({ ...p, folded: flip(p.folded, milestone) });
export const hideMilestone = (p: Prefs, milestone: string): Prefs => ({
  ...p,
  hiddenMilestones: added(p.hiddenMilestones, milestone),
});
export const hideTask = (p: Prefs, id: string): Prefs => ({ ...p, hiddenTasks: added(p.hiddenTasks, id) });
export const show = (p: Prefs, kind: "milestone" | "task", key: string): Prefs =>
  kind === "milestone"
    ? { ...p, hiddenMilestones: dropped(p.hiddenMilestones, key) }
    : { ...p, hiddenTasks: dropped(p.hiddenTasks, key) };
/** Everything hidden comes back; folds stay as they are. */
export const showAll = (p: Prefs): Prefs => ({ ...p, hiddenMilestones: new Set(), hiddenTasks: new Set() });

export const filtersActive = (p: Prefs) => p.query.trim() !== "" || p.assignee !== null || p.milestone !== null;
export const clearFilters = (p: Prefs): Prefs => ({ ...p, query: "", assignee: null, milestone: null });

export const LABEL = "label:";
const words = (query: string) => query.toLowerCase().split(/\s+/).filter(Boolean);

/** Whether a task answers every word of the bar: a plain word is a substring of its id, title, a label or its holder's nickname, a `label:` word of a label alone. */
const matches = (t: KanbanTask, query: string) =>
  words(query).every((w) => {
    if (!w.startsWith(LABEL))
      return [t.id, t.title, ...t.labels, sessionNickname(t.assignee) ?? ""].some((f) => f.toLowerCase().includes(w));
    const name = w.slice(LABEL.length);
    return t.labels.some((l) => l.toLowerCase().includes(name));
  });

/** The bar with the word being typed written as `label:<name>`, ready for the next word. */
export const applySuggestion = (query: string, label: string) => `${query.replace(/\S*$/, "")}${LABEL}${label} `;

/** One open milestone of the navigator's outline: how many of its tasks are done. */
export interface Outline {
  milestone: string;
  done: number;
  total: number;
}

/**
 * Waiting tasks of one bucket folded along their dependency chains. A stack's top waits on nothing else Waiting in the bucket and the rest
 * sit under it in unblock order.
 */
export interface Stack {
  top: KanbanTask;
  /** The top first, then the rest by chain depth, then id. */
  members: KanbanTask[];
  /** Each member's neighbours toward the top: the Waiting dependencies it waits on, in the bucket. */
  links: ReadonlyMap<string, string[]>;
  /** The id of the top the filters hide, when they do: the stack stays whole and `top` is the first member that passes. */
  hiddenTop?: string;
}
export interface Bucket {
  milestone: string;
  tasks: KanbanTask[];
  /** The Waiting and Done lanes' tasks folded into stacks, in the order their tops sit in `tasks`; empty in every other lane. */
  stacks: Stack[];
  folded: boolean;
}
export interface Column {
  id: string;
  name: string;
  /** The lifecycle role the column's State plays; absent on a board with no lifecycle roles. */
  role?: string;
  /** Visible tasks, those inside a folded bucket included. */
  count: number;
  buckets: Bucket[];
}
export interface Layout {
  columns: Column[];
  /** The Waiting blockers in other milestones of each Waiting task that has any, by task id. */
  cross: ReadonlyMap<string, KanbanTask[]>;
  shown: number;
  /** Every task a column could draw, hidden or not. */
  total: number;
  /** Hidden milestones and tasks. */
  hidden: number;
}

/** Whether a task passes the search bar and the assignee and milestone filters. */
export const filtered = (t: KanbanTask, prefs: Prefs) =>
  matches(t, prefs.query) &&
  (prefs.assignee === null || t.assignee === prefs.assignee) &&
  (prefs.milestone === null || t.milestone === prefs.milestone);

/** A task in the working lane that no session holds, however it came to be so. */
export const unheld = (t: KanbanTask, roles: Roles) => t.lane === roles.working && t.assignee === "";

/** What a held working card says of its session: the event the task awaits, else how long it has sat idle since its last turn, `unknown` when no running session holds the task, nothing while it works. */
export type SessionChip = { kind: "awaiting"; what: string } | { kind: "idle"; age: string } | { kind: "unknown" };

const waitsOn = (a: RawTask, roles: Roles): string[] =>
  a.state === roles.waiting
    ? (a.start_criteria ?? [])
        .filter((c) => upper(c.kind) === "EVENT" && upper(c.gate) !== "STOP" && !c.met)
        .map((c) => (c.commit ? `${c.subject} @ ${c.commit.replace(/^([0-9a-f]{8})[0-9a-f]+$/, "$1")}` : c.subject))
    : [];

/** A span as its two largest units: `47m`, `2h 14m`, `1d 3h`. */
const span = (seconds: number) => {
  const m = Math.floor(Math.max(0, seconds) / 60),
    h = Math.floor(m / 60);
  return h < 1 ? `${m}m` : h < 24 ? `${h}h ${m % 60}m` : `${Math.floor(h / 24)}d ${h % 24}h`;
};

/** From these many seconds in the working lane, a card with no time budget draws its time in the warning colour and then in red. */
const WARM_S = 15 * 60,
  LATE_S = 30 * 60;
/** A card with a budget takes the warning colour from the budget and red from this many times it, each to the nearest 5 minutes. */
const LATE_BUDGETS = 1.5,
  STEP_S = 5 * 60;
const toStep = (seconds: number) => Math.round(seconds / STEP_S) * STEP_S;

/** A card's time in its lane over every stay, the open one included, how many stays and the colour it has grown to; null when the server gave no time. */
export const laneTotal = (t: KanbanTask, now: number, roles: Roles) => {
  if (!t.worked || !t.entered) return null;
  const seconds = t.worked.seconds + Math.max(0, now - t.entered);
  // judged once its budget is read, or a card within a long one would first show late
  const judged = t.lane === roles.working && t.timeBudget !== undefined,
    budget = judged ? t.timeBudget : null;
  const [warm, late] = budget ? [toStep(budget), toStep(LATE_BUDGETS * budget)] : [WARM_S, LATE_S];
  return {
    text: span(seconds),
    stays: t.worked.stays + 1,
    tone: !judged || seconds < warm ? "" : seconds < late ? "warm" : "late",
    ...(budget ? { budget: span(budget) } : {}),
  };
};

export const sessionChip = (t: KanbanTask, now: number): SessionChip | null => {
  const a = t.sessionActivity;
  if (t.awaiting && upper(a?.state) !== "WORKING")
    return { kind: "awaiting", what: `${t.awaiting.event}${t.awaiting.pr ? ` on #${t.awaiting.pr}` : ""}` };
  if (upper(a?.state) === "UNKNOWN") return { kind: "unknown" };
  return upper(a?.state) === "IDLE" && a?.last_turn_at
    ? { kind: "idle", age: idleAge(now - Date.parse(a.last_turn_at) / 1000) }
    : null;
};

/** How long a session has sat idle, counting up by the minute: "<1m", "1m", "2m". */
export const idleAge = (seconds: number) => (seconds < 60 ? "<1m" : ago(seconds));

export { byId } from "../../shared/byId";

/** What holds a stack unstacked: the pointer over it or focus inside it. Escape drops both, so it folds under a pointer that has not left. */
export interface StackOpen {
  hover: boolean;
  focus: boolean;
}
export type StackEvent = "enter" | "leave" | "focus" | "blur" | "escape";
export const CLOSED: StackOpen = { hover: false, focus: false };
export const stackStep = (s: StackOpen, e: StackEvent): StackOpen =>
  e === "escape"
    ? CLOSED
    : e === "enter" || e === "leave"
      ? { ...s, hover: e === "enter" }
      : { ...s, focus: e === "focus" };
export const unstacked = (s: StackOpen) => s.hover || s.focus;

/** What the dialog draws of a cited pull request: its state, check result and unread reviews, or why it has not been read. */
export type PrReadState =
  | { read: true; state: "open" | "merged" | "closed"; checks: Pull["checks"]; unreviewed: number }
  | { read: false; label: "not read yet"; reason: string };

/** An unread citation (`cited` marks it `stale`) is not read yet, never a failed read or no checks: the PR store reads every repository a task cites, so none waits on a grant. */
const CI_TONES: Record<string, string> = {
  MERGED: "merged",
  CLOSED: "closed",
  FAILING: "fail",
  CONFLICTING: "fail",
  PASSING: "pass",
};
/** The checks colour a `ci` state draws in: merged, closed, failing and passing keep theirs, and every other phase is blue. */
export const ciTone = (state: string) => CI_TONES[upper(state)] ?? "phase";

export const prReadState = (p: Pull): PrReadState =>
  p.stale
    ? { read: false, label: "not read yet", reason: "no read since it was cited" }
    : {
        read: true,
        state: p.merged ? "merged" : p.closed ? "closed" : "open",
        checks: p.checks,
        unreviewed: p.threads,
      };

const CI_OF_CHECKS = { FAILING: "failing", PENDING: "running", PASS: "passing" } as const;
/** The `ci` state a card and a task page's pull request row show: while the machine is running, passing or failing, the worst check status of the task's open read pull requests, the one status the Review gate reads; else the machine's own state. */
export const ciState = (state: string, prs: Pull[]): string => {
  if (!["RUNNING", "PASSING", "FAILING"].includes(upper(state))) return state;
  const worst = (["FAILING", "PENDING", "PASS"] as const).find((c) =>
    prs.some((p) => !p.stale && !p.merged && !p.closed && upper(p.checks) === c),
  );
  return worst ? CI_OF_CHECKS[worst] : state;
};

/** Each pull request a task cites, as GitHub was last read for it; one not read yet is drawn unread (`stale`) rather than left off. */
const cited = (urls: string[], read: Pull[]): Pull[] => {
  const unread = urls.filter((url) => !read.some((p) => p.url === url));
  return [
    ...read,
    ...unread.map((url) => ({
      number: Number(/(\d+)\/?$/.exec(url)?.[1] ?? 0),
      repo: /github\.com\/([^/]+\/[^/]+)\/pull\//.exec(url)?.[1] ?? "",
      url,
      checks: "none" as const,
      merged: false,
      merge_sha: null,
      merged_at: null,
      threads: 0,
      stale: true,
    })),
  ];
};

const pullUrls = (record: TaskRecord) =>
  (record.references ?? []).filter((url) => /github\.com\/[^/]+\/[^/]+\/pull\/\d+\/?$/.test(url));

/** A Done task's card with the pull requests its record cites beside those read: the snapshot's Done entry carries none, so the PR that closed it comes with the record. */
export const withRecordPulls = (task: KanbanTask, record: TaskRecord, roles: Roles): KanbanTask =>
  task.lane === roles.done ? { ...task, prs: cited(pullUrls(record), task.prs) } : task;

/** A Done task the snapshot leaves out, as its modal and a dependency rail draw it from its record; null for a record that is not Done, which only an archived task has off the board. */
export function offBoardTask(
  id: string,
  record: TaskRecord,
  roles: Roles,
  dependencies: TaskDetail["dependencies"] = [],
): KanbanTask | null {
  const lane = upper(record.status ?? "");
  if (lane !== upper(roles.done) && lane !== "COMPLETED") return null;
  const prs = cited(pullUrls(record), []);
  return applyTaskRecord(
    {
      id,
      title: "",
      lane: roles.done ?? lower(lane),
      milestone: "",
      labels: [],
      assignee: "",
      dependencies: [],
      parks: parksOf(dependencies),
      openDeps: 0,
      prs,
      pauseReason: "",
      live: null,
      moves: {},
      entered: 0,
      created: null,
      workableSince: null,
      machines: [],
    },
    record,
  );
}

/** The session holding a task among the harness's sessions on it: its assignee's own, or for a bridge URL the newest still running. */
const holderOf = (rows: SessionV1[], assignee: string) =>
  rows.find((s) => s.session === assignee) ??
  (assignee.startsWith("http") ? rows.filter((s) => upper(s.state) !== "ENDED").at(-1) : undefined);

/** The account `session` runs on, when it is one of `down`. */
const downAccountOf = (down: AccountV1[], session: SessionV1 | undefined) =>
  down.find((a) => a.harness === session?.harness && a.name === session.account) ?? null;

/** What a task's holder is doing, from the harness's sessions on it; `unknown` when none runs. */
function holderActivity(rows: SessionV1[], assignee: string): KanbanTask["sessionActivity"] {
  const row = holderOf(rows, assignee);
  if (upper(row?.state) === "WORKING") return { state: "working" };
  // a `settled` session is what the card calls idle, and what a server without stored states answers as `idle`
  const state: string | undefined = row?.state;
  if (row && (upper(state) === "SETTLED" || upper(state) === "IDLE"))
    return { state: "idle", last_turn_at: row.lastTurnOn == null ? null : instant(row.lastTurnOn) };
  return { state: "unknown" };
}

/** The Board's tasks as cards: its own fields, the pull requests the server read for it and the machine that last placed it. */
export function kanbanTasks(sky: Sky): KanbanTask[] {
  const { roles } = sky;
  const open = new Set(sky.board.agents.filter((a) => a.state !== roles.done).map((a) => a.id));
  // every machine's sessions by task, read in one pass over the machines and kept in their order
  const sessions = new Map<string, KanbanTask["machines"]>();
  for (const f of Object.values(sky.flows)) {
    if (f.name === "board") continue;
    for (const m of f.agents) {
      if (!m.task) continue;
      const row = {
        machine: f.name,
        state: m.state,
        at: m.active ?? 0,
        source: f.machine.source,
        model: m.model,
        steps: m.steps ?? 0,
        trail: m.trail ?? [],
      };
      sessions.set(m.task, [...(sessions.get(m.task) ?? []), row]);
    }
  }
  const harness = new Map<string, SessionV1[]>();
  const down = (sky.accounts ?? []).filter((a) => upper(a.state) === "DOWN");
  for (const s of sky.sessions ?? []) if (s.taskId) harness.set(s.taskId, [...(harness.get(s.taskId) ?? []), s]);
  const { kanban, timezone } = sky.keeps ?? KEEPS_DEFAULT,
    since = keptSince(kanban, sky.now, timezone);
  // a Done card the Kanban's keep no longer holds leaves the column; a task the server gave no time for, and every open task, stays
  return sky.board.agents
    .filter((a) => a.state !== roles.done || !a.entered || a.entered >= since)
    .map((a) => {
      const latest = sky.latest[a.id],
        dependencies = a.dependencies ?? [],
        prs = cited(a.prs ?? [], sky.pulls[a.id] ?? []);
      return {
        id: a.id,
        title: a.title,
        lane: a.state,
        milestone: a.milestone ?? "",
        labels: a.labels ?? [],
        assignee: a.assignee ?? "",
        model: a.model,
        effort: a.effort ?? "",
        dependencies,
        parks: a.incident_parks,
        openParks: a.incident_parks?.filter((q) => open.has(q.id)),
        openDeps: dependencies.filter((d) => open.has(waitedKey(d))).length,
        prs,
        pauseReason: a.pause_reason ?? "",
        live: latest
          ? {
              machine: latest.flow,
              state: latest.flow === "ci" ? ciState(latest.state, prs) : latest.state,
              at: latest.at,
              source: sky.flows[latest.flow]?.machine.source,
              skill: skillOf(sky.flows, latest.flow),
            }
          : null,
        worked: a.worked,
        timeBudget: sky.timeBudgets && (sky.timeBudgets[upper(a.kind ?? "")]?.[a.size ?? ""] ?? null),
        frozen: a.frozen ?? null,
        sessionActivity:
          sky.sessions && a.assignee && a.state === roles.working
            ? holderActivity(harness.get(a.uuid ?? "") ?? [], a.assignee)
            : null,
        downAccount:
          a.assignee && a.state !== roles.done
            ? downAccountOf(down, holderOf(harness.get(a.uuid ?? "") ?? [], a.assignee))
            : null,
        awaiting: a.awaiting ?? null,
        waitsOn: waitsOn(a, roles),
        moves: a.moves ?? {},
        entered: a.entered ?? 0,
        created: a.created ?? null,
        workableSince: a.workable_since ?? null,
        machines: sessions.get(a.id) ?? [],
        phase: phaseIn(sky, a),
        ...(a.criteria ? { acceptanceCriteria: a.criteria } : {}),
        ...(a.definition_of_done ? { definitionOfDone: a.definition_of_done } : {}),
      };
    });
}

/** The phase a task is in, when it entered it and when it last moved there (epoch seconds), every phase in order and the skill this one runs. */
export interface PhaseAt {
  phase: string;
  entered: number;
  at: number;
  track: MachineState[];
  skill?: string;
}

/** The phase of the In Progress machine (the Board's first sub-flow) that `card` stores; null for one that stores none or no open phase of that machine. */
export function phaseIn(sky: Sky, card: RawTask): PhaseAt | null {
  const { phase, phaseActive, phaseEntered } = storedOf(card),
    machine = sky.flows[sky.board.machine.submachines?.[0]?.machine ?? ""]?.machine,
    track = machine?.states.filter((s) => !s.final) ?? [];
  if (!phase || !track.some((s) => s.id === phase)) return null;
  const skill =
    track.find((s) => s.id === phase)?.skill ?? machine?.submachines?.find((l) => l.state === phase && l.skill)?.skill;
  return { phase, entered: phaseEntered ?? 0, at: phaseActive ?? 0, track, ...(skill && { skill }) };
}
