// Starting a session from the Kanban view: the question a move to In progress asks, the model and effort it picks, and the card that waits
// in In progress for its agent's claim. The session-start service opens the session; the server pins it as the holder and the task actor moves the task.
import { apiFetch } from "../../api/apiFetch";
import { refusalOf } from "../../api/refusal";
import { lower, upper } from "../../shared/upper";
import type { Roles } from "../../api";
import type { KanbanTask } from "./kanbanModel";
import { FIELD_VALUES } from "./taskViewModel";
import type { MoveStore } from "./move";

/** A harness `GET /api/v1/harnesses` names: its tiers' models and efforts, and whether it can run a session (and why not). */
export interface Harness {
  name: string;
  label: string;
  sessions: boolean;
  reason: string;
  tiers: Record<string, { model: string; efforts: string[]; models?: Record<string, string> }>;
}
export interface Harnesses {
  tiers: string[];
  harnesses: Harness[];
}
/** The question's choice; `effort` is empty for a tier that takes none. */
export interface Pick {
  harness: string;
  tier: string;
  effort: string;
}
/** The server's answer to a start: taken, or why it failed. */
export type StartReply = { ok: true } | { ok: false; reason: string };
export type PostStart = (task: string, pick: Pick) => Promise<StartReply>;

/** Where the question was asked from: a dropped card, the task modal's Start session button, or the card's ▶. */
export type Via = "drop" | "modal" | "play";
export interface Asking {
  task: KanbanTask;
  via: Via;
  pick: Pick;
  /** The State a manual start moves the task to: the machine's working State. */
  working: string;
}
/** A started card held in the working State: `starting` until the service answers, then `waiting` for the agent's claim. */
export interface Claiming {
  from: string;
  phase: "starting" | "waiting";
}
/** A start that failed; the card is back in `from`. */
export interface Failed {
  from: string;
  reason: string;
}
export interface StartState {
  /** The harnesses the question offers; none until the server names them. */
  harnesses: Harnesses;
  asking: Asking | null;
  claiming: Record<string, Claiming>;
  failed: Record<string, Failed>;
}

const DEFAULT = { tier: "standard", effort: "high" };

/** A task in a State no session holds it in (the machine's startable States). */
export const unheldLane = (task: KanbanTask, roles: Roles) => !!roles.startable?.includes(task.lane);
/** A task in a State the board offers a start from: one no session holds it in, but the waiting and the attention State, which a task leaves on its own events. */
export const startLane = (task: KanbanTask, roles: Roles) =>
  unheldLane(task, roles) && task.lane !== roles.waiting && task.lane !== roles.attention;
/** A task a session can start: unfrozen, in a State a session starts from, with no judged refusal of the move to the working State. A listed card's moves are unjudged, so its start goes to the server, which refuses it there. */
export const startable = (task: KanbanTask, roles: Roles) =>
  !task.frozen && startLane(task, roles) && !!roles.working && task.moves[roles.working]?.allowed !== false;
/** Whether dropping `task` on column `to` asks how it starts rather than moving it. */
export const dropAsks = (task: KanbanTask, to: string, roles: Roles) => to === roles.working && startable(task, roles);

const harnessOf = (name: string, h: Harnesses) => h.harnesses.find((x) => x.name === name);
/** The one of `values` that is `value` in either case: a pick keeps the server's own spelling. */
const offeredAs = (values: readonly string[], value: string) => values.find((v) => upper(v) === upper(value));

/** `pick` with `change` applied: an effort the tier does not take is dropped, and one is restored (High first) for a tier that takes one. */
export function choose(pick: Pick, h: Harnesses, change: Partial<Pick>): Pick {
  const next = { ...pick, ...change };
  const efforts = harnessOf(next.harness, h)?.tiers[next.tier]?.efforts ?? [];
  if (efforts.length === 0) return { ...next, effort: "" };
  const effort = offeredAs(efforts, next.effort) ?? offeredAs(efforts, DEFAULT.effort) ?? efforts[efforts.length - 1];
  return { ...next, effort };
}

/** The harness tiers a task can be assigned: the board's models. */
export const modelsOf = (harness: Harness, h: Harnesses) =>
  h.tiers.filter((t) => t in harness.tiers && offeredAs(FIELD_VALUES.model as string[], t));

/** The question's starting pick: the task's model when the harness offers it, else standard; its effort when that model takes it, else high. */
export function defaultPick(
  { model: tier = "", effort = "" }: { model?: string; effort?: string },
  h: Harnesses,
): Pick {
  const offered = h.harnesses.find((x) => x.sessions) ?? h.harnesses[0];
  const harness = offered?.name ?? "";
  const tiers = offered ? modelsOf(offered, h) : [];
  const own = offeredAs(tiers, tier);
  const standard = offeredAs(tiers, DEFAULT.tier) ?? DEFAULT.tier;
  return choose(own ? { harness, tier: own, effort } : { harness, tier: standard, effort: DEFAULT.effort }, h, {});
}

/** The model a pick runs: its effort's model id when the tier names one, else the tier's model. */
const modelOf = (pick: Pick, h: Harnesses): string => {
  const tier = harnessOf(pick.harness, h)?.tiers[pick.tier];
  return (pick.effort && tier?.models?.[pick.effort]) || tier?.model || lower(pick.tier);
};

/** The line under the pick: the model, its effort and the harness. */
export function runsOn(pick: Pick, h: Harnesses): string {
  const harness = harnessOf(pick.harness, h);
  return `runs ${modelOf(pick, h)}${pick.effort ? ` at ${lower(pick.effort)} effort` : ""} on ${harness?.label ?? pick.harness}`;
}

/** A card waiting for its claim stays put: the session is already working it. */
export const canDrag = (id: string, state: StartState) => !state.claiming[id];

/** The cards with each started one already in the working State. */
export const placeClaims = (tasks: KanbanTask[], state: StartState, roles: Roles): KanbanTask[] =>
  tasks.map((t) => (state.claiming[t.id] && roles.working ? { ...t, lane: roles.working } : t));

const without = <T>(map: Record<string, T>, id: string) =>
  Object.fromEntries(Object.entries(map).filter(([key]) => key !== id));

export const NO_HARNESSES: Harnesses = { tiers: [], harnesses: [] };

export class StartStore {
  private state: StartState;
  private listeners = new Set<() => void>();
  constructor(
    private post: PostStart,
    private moves: MoveStore,
    harnesses: Harnesses = NO_HARNESSES,
  ) {
    this.state = { harnesses, asking: null, claiming: {}, failed: {} };
  }

  get = () => this.state;
  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };
  private set(patch: Partial<StartState>) {
    this.state = { ...this.state, ...patch };
    for (const fn of this.listeners) fn();
  }

  /** The harnesses `GET /api/v1/harnesses` named, once they arrive. */
  load(harnesses: Harnesses) {
    this.set({ harnesses });
  }

  /** Ask how `task` starts; nothing for a task no session can start or one already waiting for its claim. */
  ask(task: KanbanTask, via: Via, roles: Roles) {
    if (!roles.working || !startable(task, roles) || this.state.claiming[task.id]) return;
    this.set({ asking: { task, via, pick: defaultPick(task, this.state.harnesses), working: roles.working } });
  }

  pick(change: Partial<Pick>) {
    const asking = this.state.asking;
    if (asking) this.set({ asking: { ...asking, pick: choose(asking.pick, this.state.harnesses, change) } });
  }

  /** Whether the pick's harness can run a session: none can when the server named no harness. */
  canStart(): boolean {
    const asking = this.state.asking;
    return !!asking && harnessOf(asking.pick.harness, this.state.harnesses)?.sessions === true;
  }

  /** The question's keys: 1 starts a session, 2 works it manually, Escape returns the card. True when the key answered the question. */
  key(key: string): boolean {
    const asking = this.state.asking;
    if (!asking) return false;
    if (key === "1") {
      if (!this.canStart()) return false;
      void this.start();
    } else if (key === "2") this.manual();
    else if (key === "Escape") this.cancel();
    else return false;
    return true;
  }

  cancel() {
    this.set({ asking: null });
  }

  /** Work it manually: an ordinary writer move, no session. */
  manual() {
    const asking = this.state.asking;
    if (!asking) return;
    this.set({ asking: null });
    void this.moves.drop(asking.task, asking.working);
  }

  /** Start a session on the pick: the card goes to In progress at once and waits there for the agent's claim. */
  async start(): Promise<void> {
    const asking = this.state.asking;
    if (!asking) return;
    const { id, lane: from } = asking.task;
    this.set({
      asking: null,
      failed: without(this.state.failed, id),
      claiming: { ...this.state.claiming, [id]: { from, phase: "starting" } },
    });
    const reply = await this.post(id, asking.pick);
    if (!this.state.claiming[id]) return; // the stream already reported the claim
    if (!reply.ok) {
      this.set({
        claiming: without(this.state.claiming, id),
        failed: { ...this.state.failed, [id]: { from, reason: reply.reason } },
      });
      return;
    }
    this.set({ claiming: { ...this.state.claiming, [id]: { from, phase: "waiting" } } });
  }

  dismiss(id: string) {
    this.set({ failed: without(this.state.failed, id) });
  }

  /** The streamed board: a claimed card's mark clears once it leaves its lane. */
  sync(cards: KanbanTask[]) {
    const lane = new Map(cards.map((c) => [c.id, c.lane]));
    const moved = (entry: { from: string }, id: string) => lane.has(id) && lane.get(id) !== entry.from;
    const claiming = Object.fromEntries(Object.entries(this.state.claiming).filter(([id, c]) => !moved(c, id)));
    const failed = Object.fromEntries(Object.entries(this.state.failed).filter(([id, f]) => !moved(f, id)));
    if (
      Object.keys(claiming).length !== Object.keys(this.state.claiming).length ||
      Object.keys(failed).length !== Object.keys(this.state.failed).length
    ) {
      this.set({ claiming, failed });
    }
  }
}

/** POST the start to the server, which saves a changed model and effort and hands the launch to the task actor; the session's link arrives with the claim. */
export async function postStart(
  task: string,
  { tier, effort, harness }: Pick,
  fetcher: typeof apiFetch = apiFetch,
): Promise<StartReply> {
  let response: Response;
  try {
    response = await fetcher(`/api/v1/tasks/${encodeURIComponent(task)}:start`, {
      method: "POST",
      body: JSON.stringify({ model: tier, effort: effort || undefined, harness }),
    });
  } catch {
    return { ok: false, reason: "the start did not reach the server" };
  }
  if (response.ok) return { ok: true };
  const { message } = await refusalOf(response);
  return { ok: false, reason: message ?? `the server answered ${response.status}` };
}

/** The configured harnesses; none when the server cannot say, and then the question offers only Work it manually. */
export async function fetchHarnesses(fetcher: typeof apiFetch = apiFetch): Promise<Harnesses> {
  try {
    const response = await fetcher("/api/v1/harnesses");
    if (response.ok) return (await response.json()) as Harnesses;
  } catch {
    // fall through: no harnesses
  }
  return NO_HARNESSES;
}
