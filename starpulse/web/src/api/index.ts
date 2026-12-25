// The wire types are generated (types.gen.ts) and the page's own models are in pageModels.ts; this file names what the page derives from them.
import type {
  LedgerPlace,
  DagBody,
  FlowSnapshot as WireFlow,
  RawTask as WireAgent,
  Snapshot as WireSnapshot,
  Step,
  Worked,
} from "./types.gen";
import type { SessionV1, TiedJob } from "./types.gen";
import type {
  GraphMachine as WireMachine,
  BoardLevel,
  ProgressModel,
  ReviewLevel,
  JobsModel,
  KanbanModel,
  OutlineRow,
  Suns,
} from "./pageModels";

export * from "./types.gen";
export * from "./pageModels";

/** The Kanban's derived values, which the page works out from the tasks it holds (`features/kanban/kanbanDerived`). */
export type KanbanDerived = Pick<KanbanModel, "stacks" | "holds" | "holders" | "outline" | "options" | "cross">;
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

/** A dependency an incident parked the task on: the owner waited on and the incident's source. */
export interface IncidentPark {
  id: string;
  source: string;
}
/** A task as the page holds it: the wire's with its trail decoded, plus `today`, set only on a dot the page draws for a day's arrival. */
/** `phaseOnly`: a row the Kanban read for a phase track alone, which draws no status line. */
export type RawTask = With<WireAgent, "trail", TrailStep[] | null> & {
  today?: boolean;
  incident_parks?: IncidentPark[];
  worked?: Worked;
  timeBudget?: number | null;
  phaseOnly?: boolean;
};
/** A machine as the page holds it: its record's `geometry.ledger`, where each state sits on the machine screen, rides with it. */
type Ledgered = { ledger: Record<string, LedgerPlace> };
export type GraphMachine = WireMachine & Ledgered;
/** A flow as the page holds it: its agents' trails decoded, its `names` the table they were interned in. */
export type FlowSnapshot = With<With<WireFlow, "agents", RawTask[]>, "machine", WireFlow["machine"] & Ledgered>;
/** The sky as the page draws it; `jobsRead` is false while the page has not asked for the jobs, so an empty list of them is not yet an answer. */
export type Snapshot = With<WireSnapshot, "flows", FlowSnapshot[]> & {
  jobsRead?: boolean;
  jobs?: JobsModel | null;
  layout?: BoardLevel[];
  review?: ReviewLevel | null;
  progress?: ProgressModel | null;
  suns?: Suns;
  milestones?: OutlineRow[] | null;
  sessions?: SessionV1[] | null;
  lanePaths?: Record<string, NonNullable<RawTask["trail"]>>;
  tied?: TiedJob[];
  /** Each machine's rows counted by the server, done Tasks' and runs' among them; absent until a search asks. */
  row_totals?: Record<string, number>;
};
