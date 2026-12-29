// The wire types are generated (types.gen.ts) and the page's own models are in pageModels.ts; this file names what the page derives from them.
import type {
  FlowSnapshot as WireFlow,
  RawTask as WireAgent,
  Snapshot as WireSnapshot,
  StateTime,
  Step,
} from "./types.gen";
import type {
  AccountV1,
  IncidentV1,
  JobBodyV1,
  SessionV1,
  TaskSpendRecordDetailV1,
  TiedJobV1 as TiedJob,
} from "./types.gen";
import type { BoardLevel, ProgressModel, ReviewLevel, JobsModel, KanbanModel, OutlineRow, Suns } from "./pageModels";

export * from "./types.gen";
export * from "./pageModels";
// The jobs as `/api/v1` answers them: a name declared here wins over the same one in `types.gen`.
export type {
  JobBodyV1 as JobBody,
  JobItemV1 as JobItem,
  JobRowV1 as JobRow,
  JobRunV1 as JobRun,
  JobsChangeV1 as JobsChange,
  TiedJobV1 as TiedJob,
} from "./types.gen";

/** The Kanban's derived values, which the page works out from the tasks it holds (`features/kanban/kanbanDerived`). */
export type KanbanDerived = Pick<KanbanModel, "stacks" | "holds" | "holders" | "outline" | "options" | "cross">;
/** The incident a task owns, as its view holds it: `parked` names each task it parked by key. */
export type Incident = Pick<IncidentV1, "source" | "finders" | "topic" | "failingPull" | "fixPulls"> & {
  openedAt?: IncidentV1["openedOn"];
  parked: { key: string }[];
};
/** What one task spent beside its norm, with its `phases`. */
export type TaskSpend = TaskSpendRecordDetailV1;
/** One phase of a task's spend. */
export type SpendPhase = TaskSpend["phases"][number];
/** The closed set of statuses a run or a step reports. */
export type RunStatus = Step["status"];
export type DagStep = Step;
/** A job as the map draws it: what the server says of it, without what only its row or its one-job read adds. */
export type Dag = Omit<
  JobBodyV1,
  "phase" | "note" | "stepStatus" | "step" | "runStartedOn" | "runCount" | "failureShare" | "runs" | "p95Seconds"
>;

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
  worked?: StateTime;
  size?: number | null;
  phaseOnly?: boolean;
};
/** A flow as the page holds it: its agents' trails decoded, its `names` the table they were interned in. */
export type FlowSnapshot = With<WireFlow, "agents", RawTask[]>;
/** The sky as the page draws it; `jobsRead` is false while the page has not asked for the jobs, so an empty list of them is not yet an answer. */
export type Snapshot = With<With<WireSnapshot, "flows", FlowSnapshot[]>, "dags", Dag[]> & {
  jobsRead?: boolean;
  jobs?: JobsModel | null;
  layout?: BoardLevel[];
  review?: ReviewLevel | null;
  progress?: ProgressModel | null;
  suns?: Suns;
  /** The step machines the page draws nowhere, by name (`stepMachines`). */
  steps?: string[];
  milestones?: OutlineRow[] | null;
  sessions?: SessionV1[] | null;
  /** Each account as the Kanban's stream last sent it. */
  accounts?: AccountV1[];
  /** The seconds a task is meant to take in the working lane, by kind then size; absent until the Kanban has read them. */
  timeBudgets?: Record<string, Record<string, number>>;
  lanePaths?: Record<string, NonNullable<RawTask["trail"]>>;
  tied?: TiedJob[];
  /** Each machine's runs of no Task, counted by the server; absent until a search asks. */
  run_totals?: Record<string, number>;
};
