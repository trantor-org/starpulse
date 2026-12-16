// What the React HUD shows. The renderer writes it only when something changed,
// so the HUD re-renders on events, not on every animation frame.
import type { KanbanTask } from "../features/kanban/kanbanModel";
import { BOARD, type Path, type Tree } from "./levels";
import type { DagData } from "../features/dags/dagsModel";
import type { Column, KanbanDerived, Pool, Roles } from "../api";

/** One line of the activity feed: a move, a DAG run ending, or a run starting, queueing, changing step or ending. */
export interface FeedLine {
  key: string;
  /** When it happened, in seconds; the feed runs newest first. */
  at: number;
  time: string;
  who: string;
  what: string;
  where: string;
  /** The task the line is about, which hovering it lights and clicking it opens. */
  task?: string;
}
export interface BoardState {
  id: string;
  name: string;
  count: number;
}
export interface HudState {
  stats: string;
  /** The dot: green live, amber pulsing while the stream is down and coming back, red once it is lost. */
  live: "" | "on" | "wait" | "off";
  /** What the connection is doing while it is not plainly live, shown in place of `stats`. */
  note?: string;
  /** The level the page shows. */
  path: Path;
  tree: Tree | null;
  states: BoardState[];
  /** Tasks per machine; the Board's are its open tasks. */
  counts: Record<string, number>;
  /** Tasks per machine at one Board state, by `<state>/<flow>`: a flow several states open shows each its own. */
  hostCounts: Record<string, number>;
  /** Every DAG, which the navigator's search finds and opens in its panel. */
  dags: string[];
  /** The machines with a move in flight, so their navigator node glows. */
  moving: string[];
  /** The snapshot's DAGs with their domains, pools, cues and machines, which the DAGs view draws; null before the first read. */
  dagData: DagData | null;
  /** Whether `dagData` carries the jobs: false until the page has asked for them and they have come. */
  jobsRead: boolean;
  /** The DAG domains the navigator's DAGs section flies to. */
  /** The concurrency pools the navigator's Queues section lists; empty when the adapter reports none. */
  pools: Pool[];
  feed: FeedLine[];
  /** The Board's tasks as the Kanban view draws them, and the Board states' names. */
  cards: KanbanTask[];
  /** The Kanban's columns as the server grouped and ordered them; none while the page reads the Star Map's view. */
  columns?: Column[];
  /** The Kanban's derived values the server built and sends with every change; none while the page reads the Star Map's view. */
  derived?: KanbanDerived | null;
  /** How many tasks each milestone has completed, which the Kanban's milestone outline still counts. */
  milestoneDone: Record<string, number>;
  /** How many tasks reached Done in the window the Star Map's Done count uses, which the Kanban header shows in place of a Done lane. */
  doneCount: number;
  names: Record<string, string>;
  /** Each Board state's declared type (initial, final, ready, working, review, attention, done), null when the machine declares none. */
  types?: Record<string, string | null>;
  /** Which of those States plays which part: the Kanban draws and gates by these, never by a State's name. */
  roles: Roles;
}

export class HudStore {
  private state: HudState = {
    stats: "reading machine events…", live: "", path: BOARD, tree: null, states: [], counts: {}, hostCounts: {}, dags: [], dagData: null, jobsRead: false,
    moving: [], pools: [], feed: [], cards: [], columns: [], milestoneDone: {}, doneCount: 0, names: {}, types: {}, roles: {},
  };
  private listeners = new Set<() => void>();

  get = () => this.state;
  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };
  set(patch: Partial<HudState>) {
    this.state = { ...this.state, ...patch };
    for (const fn of this.listeners) fn();
  }
}
