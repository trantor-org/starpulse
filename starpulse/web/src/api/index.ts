// The wire types are generated (types.gen.ts); this file only names what the page derives from them.
import type { BoardLevel, Column as WireColumn, ProgressModel, ReviewLevel, DagBody, JobsModel, KanbanModel, FlowSnapshot as WireFlow, RawTask as WireAgent, Snapshot as WireSnapshot, Step, TaskSummary, Worked } from "./types.gen";
import type { HarnessSession, OutlineRow, TiedJob } from "./types.gen";

export * from "./types.gen";

/** The Kanban's derived values, which the page works out from the tasks it holds (`features/kanban/kanbanDerived`). */
export type KanbanDerived = Pick<KanbanModel, "stacks" | "holds" | "holders" | "outline" | "options" | "cross">;
/** A Task's step: the deepest machine linked down from its Board state that the Task has a row in, and that row's state and time. */
export type StarStep = { machine: string; state: string; at: number };

/** The closed set of statuses a run or a step reports. */
export type RunStatus = Step["status"];
export type DagStep = Step;
export type Dag = DagBody;

/** One step of a machine task's trail as the page reads it; `id` names a third-party machine's subject. */
export interface TrailStep {
  state: string;
  event: string;
  at: number;
  id?: string | null;
}

/** `T` with its `K` field typed `V`. */
type With<T, K extends keyof T, V> = { [P in keyof T]: P extends K ? V : T[P] };

/** A Card as the View model sends it: a Summary's drawn fields, an empty one left out. */
export type Card = Partial<TaskSummary> & Pick<TaskSummary, "id">;
/** A column of the View model, its Cards typed. */
export type Column = With<WireColumn, "stacks", { milestone: string | null; cards: Card[] }[]>;

/** A dependency an incident parked the task on: the owner waited on and the incident's source. */
export interface IncidentPark { id: string; source: string }
/** A task as the page holds it: the wire's with its trail decoded, plus `today`, set only on a dot the page draws for a day's arrival. */
/** `phaseOnly`: a row the Kanban read for a phase track alone, which draws no status line. */
export type RawTask = With<WireAgent, "trail", TrailStep[] | null> & { today?: boolean; incident_parks?: IncidentPark[]; worked?: Worked; timeBudget?: number | null; step?: StarStep | null; phaseOnly?: boolean };
/** How many rows sit at each state of each machine, under the Board state of each row's Task (empty for a run's): Board state, then machine, then state. */
export type Counts = Record<string, Record<string, Record<string, number>>>;
/** A flow as the page holds it: its agents' trails decoded, its `names` the table they were interned in. */
export type FlowSnapshot = With<WireFlow, "agents", RawTask[]>;
/** The sky as the page draws it; `jobsRead` is false while the page has not asked for the jobs, so an empty list of them is not yet an answer. */
export type Snapshot = With<WireSnapshot, "flows", FlowSnapshot[]> & { jobsRead?: boolean; jobs?: JobsModel | null; layout?: BoardLevel[]; review?: ReviewLevel | null; progress?: ProgressModel | null; milestones?: OutlineRow[] | null; counts?: Counts | null; sessions?: HarnessSession[] | null; lanePaths?: Record<string, NonNullable<RawTask["trail"]>>; tied?: TiedJob[] };
