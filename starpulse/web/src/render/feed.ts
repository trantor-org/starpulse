import type { Dag, FlowSnapshot } from "../api";
import type { RunLine } from "../features/fanout/fanoutModel";
import type { FeedLine } from "./hud";
import type { Move } from "./sky";

export const finished = (iso: string) => (iso ? Date.parse(iso) / 1000 : NaN);

/** A session's per-call moves: one a tool or skill use, too many to read in the feed. */
const CHATTER = new Set(["TOOL_USED", "SKILL_USED"]);
/** A session or event id (a UUID, or a hex digest of 32 or more digits), which never names a feed line or a row. */
const SESSION_ID = /^([0-9a-f]{8}-[0-9a-f]{4}-|[0-9a-f]{32,}$)/i;

/**
 * `known` with the Board task each session holds, by its pin (the assignee) and by its local transcript id: what a session's feed line is named for. A session's
 * local id leaves the board when it exits, so the page keeps one `known` and its lines stay named for their task.
 */
export function heldTasks(board: FlowSnapshot | undefined, known = new Map<string, string>()) {
  for (const a of board?.agents ?? []) for (const id of [a.assignee, a.session_activity?.session]) if (id) known.set(id, a.id);
  return known;
}

/** What a machine row is called on `machine`: its task, else its title, never a session id, which falls back to the machine. */
export const rowName = (a: { task?: string | null; title?: string | null }, machine: string) => [a.task, a.title].find((n) => n && !SESSION_ID.test(n)) ?? machine;

/**
 * The Recent feed's newest 40 lines at `now`: each move that changes its item's state but a session's tool and skill uses, each DAG run's line, and a DAG's own line for a run
 * no run line ended. A session's line is named for the task it holds in `held`, else for its machine, never its id. `moves` comes in time order.
 */
export function feedOf(moves: Move[], dags: Dag[], runs: RunLine[], now: number, held = new Map<string, string>()): Omit<FeedLine, "time">[] {
  const ev: Omit<FeedLine, "time">[] = [], state = new Map<string, string>();
  for (const e of moves) {
    if (e.at > now) continue;
    const item = `${e.machine}:${e.task ?? ""}`, was = state.get(item);
    state.set(item, e.to); // a tool use moves a session too, though it writes no line
    // a self-loop or a move to the state the item is already in changes nothing, so it never reaches the feed
    if (CHATTER.has(e.event) || e.from === e.to || was === e.to) continue;
    const task = (e.task && held.get(e.task)) ?? e.task ?? undefined;
    const who = task && SESSION_ID.test(task) ? e.machine : task ?? "";
    ev.push({ key: `m${item}:${e.event}:${e.at}`, at: e.stamp ?? e.at, who, what: e.event.toLowerCase(), where: e.machine, task });
  }
  // a run line already says how its run ended, so the DAG's own line for that run is left out
  const told = new Set(runs.filter((l) => l.tone).map((l) => l.runId));
  for (const d of dags) {
    const f = finished(d.finishedAt);
    if (f <= now && !told.has(d.runId)) ev.push({ key: `d${d.name}`, at: f, who: d.name, what: "", where: d.status, dag: d.name });
  }
  ev.push(...runs);
  return ev.sort((a, b) => b.at - a.at).slice(0, 40);
}
