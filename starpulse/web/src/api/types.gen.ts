/* Generated from starpulse/schemas/api.schema.json by pnpm run gen:types; edit starpulse/contracts/api/, not this file. */

export type JsonValue = unknown;

/**
 * The root of `api.schema.json`: every body as a property, so the generated types name each one.
 */
export interface ApiContract {
  admin: Admin;
  answers: (
    | Edited
    | Archived
    | Restored
    | Retired
    | Completed
    | Reopened
    | Dispatched
    | Parked
    | FreezeRequested
    | Created
    | TasksBatched
    | MachineAccepted
    | MachineRetired
    | PolicyRetired
    | MachinesBatched
    | DocsBatched
    | MilestonesBatched
    | Started
    | Accepted
    | ApiError
    | SkillRefusal
    | StaleEdit
    | WindowTooLong
    | NotLive
    | BadRequest
    | SkillBadRequest
    | Forbidden
    | NotFound
    | Conflict
    | SkillConflict
    | TooLarge
    | Unauthorized
    | UnsupportedMedia
    | Unprocessable
    | Unimplemented
    | BadGateway
    | Unavailable
    | GraphqlBadRequest
    | GraphqlTooLarge
    | GraphqlNotFound
    | GraphqlGone
  )[];
  contractReport: ContractReport;
  dailyReports: DailyReports;
  docRecord: DocRecord;
  docs: Docs;
  graphqlResponse: GraphqlResponse;
  harnesses: Harnesses;
  job: DagBody;
  jobs: Jobs;
  machineDetail: MachineRecord;
  machines: MachinePage;
  milestoneRecord: MilestoneRecord;
  milestones: Milestones;
  policies: PolicyPage;
  policyDetail: Policy;
  readyReport: ReadyReport;
  requests: (
    | StepsRequest
    | CreateRequest
    | TaskBatchRequest
    | TaskPatchRequest
    | TaskStartRequest
    | MilestoneCreateRequest
    | MachineRecord
    | MachineBatchRequest
    | PolicyDocument
    | MilestonePatchRequest
    | MilestoneBatchRequest
    | DocCreateRequest
    | DocPatchRequest
    | DocBatchRequest
    | GraphqlRequest
    | HarnessesRequest
    | IncidentRequest
  )[];
  snapshot: Snapshot;
  spend: Spend;
  trajectories: Trajectories;
  viewShown: ViewShown;
  [k: string]: unknown;
}
/**
 * `GET /api/admin` answers every field; `PUT /api/admin` names only the fields that change and answers the whole
 * record. `pauses` is the scheduler's to set, so a write naming it is refused.
 */
export interface Admin {
  /**
   * On, the scheduler admits tasks.
   */
  autopilot?: boolean;
  board?: Board;
  /**
   * The cpu limit in percent, above 0 and at most 100; null means `starpulse.toml`'s holds.
   */
  cpuLimit?: number | null;
  /**
   * On, Claude sessions start on an account at its usage cap when none is under it; off, they are refused there.
   */
  fullAccounts?: boolean;
  /**
   * The harness the scheduler starts sessions on.
   */
  harness?: string;
  /**
   * The memory limit in percent, above 0 and at most 100; null means `starpulse.toml`'s holds.
   */
  memoryLimit?: number | null;
  /**
   * Each paused harness's name to the time its admission resumes, after a usage or credit limit.
   */
  pauses?: {
    [k: string]: string;
  };
  prefs?: Prefs;
  /**
   * When the scheduler admits nothing; null when no window holds.
   */
  quietHours?: QuietHours | null;
  /**
   * The selected harness's session cap, a whole number above zero; null means `starpulse.toml`'s holds.
   */
  sessionCap?: number | null;
  theme?: Theme;
}
/**
 * How long each view keeps a Done card; a write names only the views and fields that change.
 */
export interface Board {
  kanban?: ViewKeep;
  starmap?: ViewKeep1;
}
/**
 * The Kanban's Done column.
 */
export interface ViewKeep {
  /**
   * How many hours a Done card stays, from 1 to 720.
   */
  hours?: number;
  keep?: "midnight" | "hours" | "off";
}
/**
 * The Star Map's Done tasks.
 */
export interface ViewKeep1 {
  /**
   * How many hours a Done card stays, from 1 to 720.
   */
  hours?: number;
  keep?: "midnight" | "hours" | "off";
}
/**
 * How every device draws the page; a write names only the fields that change.
 */
export interface Prefs {
  clock?: "24" | "12";
  density?: "comfortable" | "compact";
  /**
   * Off stills CSS animation and transitions and slows the Star Map's frame loop.
   */
  motion?: boolean;
  /**
   * The view an address with no `view` parameter opens.
   */
  opensOn?: "constellation" | "kanban";
  /**
   * The font size in percent of the design size, in steps of 5.
   */
  scale?: number;
}
/**
 * A daily window in which the scheduler admits nothing: `start` up to `end`, `HH:MM` in `timezone`; an `end` before
 * `start` runs past midnight.
 */
export interface QuietHours {
  end: string;
  start: string;
  /**
   * The IANA zone the window's times are read in, such as America/Phoenix.
   */
  timezone: string;
}
/**
 * The color pack and background every device draws in, built in or imported; a write names only the fields that
 * change, and `imported` whole.
 */
export interface Theme {
  /**
   * The id of a built-in background or of an imported one.
   */
  background?: string;
  /**
   * The packs and backgrounds an operator imported.
   */
  imported?: (SavedPack | SavedBg)[];
  /**
   * The id of a built-in pack or of an imported one.
   */
  pack?: string;
}
/**
 * A color pack an operator imported.
 */
export interface SavedPack {
  id: string;
  pack: Pack;
}
/**
 * A color pack as the page builds it: `c` the role colors, `r` each role's derivation (a color, or a mix of two derivations), `x` any extra tokens.
 */
export interface Pack {
  c: {
    [k: string]: string;
  };
  name: string;
  r: {
    [k: string]: JsonValue;
  };
  src?: PackSource | null;
  vibe?: string | null;
  x?: {
    [k: string]: string;
  } | null;
}
export interface PackSource {
  label: string;
}
/**
 * A background an operator imported; `n` is its neutral colors by name.
 */
export interface SavedBg {
  id: string;
  n: {
    [k: string]: string;
  };
  name: string;
}
/**
 * An edit's answer: `advice` is what the board tells the mover about the task now it is edited, when it has any;
 * `warnings` are the lane rules an operator's move broke and landed.
 */
export interface Edited {
  advice?: string;
  changed: string[];
  task: string;
  warnings?: string[] | null;
  [k: string]: unknown;
}
/**
 * A task archive's answer: `requested` when an agent's archive of an open task only recorded the request.
 */
export interface Archived {
  requested: boolean;
  task: string;
  [k: string]: unknown;
}
export interface Restored {
  task: string;
  [k: string]: unknown;
}
export interface Retired {
  task: string;
  [k: string]: unknown;
}
export interface Completed {
  task: string;
  [k: string]: unknown;
}
export interface Reopened {
  task: string;
  [k: string]: unknown;
}
export interface Dispatched {
  session: string;
  task: string;
  [k: string]: unknown;
}
export interface Parked {
  task: string;
  to: string;
  [k: string]: unknown;
}
export interface FreezeRequested {
  request: "freeze" | "unfreeze";
  task: string;
  [k: string]: unknown;
}
/**
 * A create's answer: the new `task`, with what the create asked for beside it that could not be done.
 */
export interface Created {
  task: string;
  /**
   * Each task `blocks` named that was not made to wait, and why.
   */
  unblocked?: {
    [k: string]: string;
  } | null;
  /**
   * Why a `claim` did not reach the task actor: the task is filed and no session holds it.
   */
  unheld?: string | null;
  [k: string]: unknown;
}
/**
 * A task batch's answer: for each op, in order, what its single route would answer.
 */
export interface TasksBatched {
  results: (
    | Created
    | Edited
    | Archived
    | Dispatched
    | Parked
    | FreezeRequested
    | Restored
    | Retired
    | Completed
    | Reopened
    | StaleEdit
    | NotLive
    | SkillRefusal
    | ApiError
  )[];
  [k: string]: unknown;
}
/**
 * An edit refused because a field changed since the page read it: those fields with their current values.
 */
export interface StaleEdit {
  current: {
    [k: string]: unknown;
  };
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  stale: string[];
  [k: string]: unknown;
}
/**
 * A dispatch refused because no harness confirms the session live: that session, which a caller may replace.
 */
export interface NotLive {
  error: string;
  model?: string | null;
  not_live: string;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A refusal a skill satisfies: the skill that produces what the guard needs. A refused create the server searched
 * for duplicates also carries that search's record, which names the open candidates.
 */
export interface SkillRefusal {
  duplicateSearch?: string | null;
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  skill: string;
  [k: string]: unknown;
}
/**
 * Every refusal: what went wrong. A 422 for a body its request model refuses also names that `model` and the
 * JSON `schema` a valid value of the refused field meets.
 */
export interface ApiError {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * `POST /api/machines` and `PUT /api/machines/{name}`: the write was taken, and the `hash` to send as the next write's `base`.
 */
export interface MachineAccepted {
  accepted: boolean;
  hash: string;
  [k: string]: unknown;
}
export interface MachineRetired {
  machine: string;
  [k: string]: unknown;
}
export interface PolicyRetired {
  policy: string;
  [k: string]: unknown;
}
/**
 * A machine batch's answer: for each op, in order, what its single route would answer.
 */
export interface MachinesBatched {
  results: (MachineAccepted | MachineRetired | NotFound | Conflict | Unprocessable)[];
  [k: string]: unknown;
}
/**
 * A 404: the record the route names does not exist.
 */
export interface NotFound {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 409: a request the state of the board refuses.
 */
export interface Conflict {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 422: a body its request model, or the store, refuses. A fault of the body's shape lists each `detail`.
 */
export interface Unprocessable {
  detail?: FieldFault[] | null;
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * One fault of a body: where it is, what is wrong, and the kind of fault.
 */
export interface FieldFault {
  loc: (string | number)[];
  msg: string;
  type: string;
  [k: string]: unknown;
}
/**
 * A doc batch's answer: for each op, in order, what its single route would answer.
 */
export interface DocsBatched {
  results: (Accepted | SkillRefusal | BadRequest | StaleEdit | SkillConflict | Conflict | NotFound | Unprocessable)[];
  [k: string]: unknown;
}
export interface Accepted {
  accepted: boolean;
  deprecated?: string | null;
  /**
   * The UUID of the item a doc or milestone write took; the key until one is stamped.
   */
  id?: string | null;
  /**
   * The key that item is filed under.
   */
  key?: string | null;
  [k: string]: unknown;
}
/**
 * A 400: a request the server cannot act on.
 */
export interface BadRequest {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 409 a skill satisfies.
 */
export interface SkillConflict {
  duplicateSearch?: string | null;
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  skill: string;
  [k: string]: unknown;
}
/**
 * A milestone batch's answer: for each op, in order, what its single route would answer.
 */
export interface MilestonesBatched {
  results: (Accepted | SkillRefusal | BadRequest | StaleEdit | SkillConflict | Conflict | NotFound | Unprocessable)[];
  [k: string]: unknown;
}
export interface Started {
  at: number;
  task: string;
  url: string;
  [k: string]: unknown;
}
/**
 * A level or telemetry window longer than its history, with the history's length.
 */
export interface WindowTooLong {
  error: string;
  history_s: number;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 400 a skill satisfies.
 */
export interface SkillBadRequest {
  duplicateSearch?: string | null;
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  skill: string;
  [k: string]: unknown;
}
/**
 * A 403: a write from a source that may not write, or another web page.
 */
export interface Forbidden {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 413: a body over the limit of the route.
 */
export interface TooLarge {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 401: a push whose bearer token is missing or wrong.
 */
export interface Unauthorized {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 415: a write whose content type is not JSON.
 */
export interface UnsupportedMedia {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 501: a deployment that does not offer the route.
 */
export interface Unimplemented {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 502: a service the write relies on refused it.
 */
export interface BadGateway {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 503: the board cannot take the write now; send it again after `Retry-After` seconds.
 */
export interface Unavailable {
  error: string;
  model?: string | null;
  schema?: {
    [k: string]: unknown;
  } | null;
  [k: string]: unknown;
}
/**
 * A 400: the body or the subscription is refused.
 */
export interface GraphqlBadRequest {
  /**
   * Only the fields the query selected, each as the model describes it; the server sends the answer as the query shaped it, unchecked against these models.
   */
  data?: GraphqlData | null;
  errors?: GraphqlError[] | null;
  [k: string]: unknown;
}
/**
 * The data a query asked for: each Query root field it selected, as its model; a field the query left out is absent.
 */
export interface GraphqlData {
  board?: GraphBoard | null;
  doneWithSource?: string[] | null;
  finished?: string[] | null;
  occurrences?: OccurrencePage | null;
  pull?: PullRequest | null;
  scheduler?: SchedulerRead | null;
  task?: GraphTask | null;
  tasks?: TaskPage | null;
  [k: string]: unknown;
}
/**
 * What the board, task show and snapshot views draw beside the tasks: the board's columns and roles, every machine and every job.
 */
export interface GraphBoard {
  /**
   * The board machine's states, in the order its columns are drawn.
   */
  columns: MachineState[];
  /**
   * Every runs workflow, as `GET /api/jobs` lists it.
   */
  dags: DagBody[];
  /**
   * The error a runs instance reported, null when none.
   */
  error?: string | null;
  /**
   * Every machine the page draws, the board's first; `only` keeps the one of that name.
   */
  machines: GraphMachine[];
  roles: Roles;
  /**
   * The prefix of the board's task keys (`CAP` in `CAP-12`), as its `task_prefix` sets it.
   */
  taskPrefix: string;
  [k: string]: unknown;
}
export interface MachineState {
  final: boolean;
  id: string;
  initial: boolean;
  name: string;
  /**
   * Which state wins when a task's dependencies would put it in more than one: the higher number wins, a tie keeps the task where it is.
   */
  priority?: number;
  /**
   * The type the machine declares the state: `initial`, `final`, `resting`, `waiting_on_fact` or `waiting_on_person`; null when it declares none.
   */
  role?: string | null;
  [k: string]: unknown;
}
/**
 * A runs workflow as the page draws it: the latest run, the runs in flight and the pool it runs on.
 */
export interface DagBody {
  /**
   * Every running or queued run of the workflow, including concurrent ones.
   */
  active?: ActiveRun[] | null;
  /**
   * The newest closed runs of the workflow of any status, newest first; absent when none ran.
   */
  closed?: RecentRun[] | null;
  /**
   * The newest failed runs of the workflow, newest first; absent when none failed.
   */
  failed?: RecentRun[] | null;
  finishedAt: string;
  name: string;
  /**
   * The name of the pool the workflow runs on; empty when none.
   */
  pool?: string | null;
  /**
   * The engine's own status when it differs from `status`.
   */
  raw?: string | null;
  /**
   * What the workflow declares about a rerun repeating its effects; None when it declares nothing.
   */
  rerun: Rerun | null;
  runId: string;
  /**
   * The cron expressions that start the workflow; empty when it runs only when asked for.
   */
  schedule: string[];
  /**
   * The runner's own start page for the workflow; empty when its runner has none.
   */
  startUrl: string;
  startedAt: string;
  /**
   * The workflow's runs over the last seven days; None when it never ran or they are unknown.
   */
  stats: RunStats | null;
  status: "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped";
  steps: Step[];
  [k: string]: unknown;
}
/**
 * One run of a DAG that is running or queued now.
 */
export interface ActiveRun {
  /**
   * The attempt of the step the run is on (or failed on); None when the engine counts none.
   */
  attempt?: number | null;
  /**
   * The commit the run built, as the engine names it; None when it names none.
   */
  commit?: string | null;
  /**
   * The last failure's message (the step's, or the run's); None when nothing failed.
   */
  failure?: string | null;
  /**
   * The pull request the run was started for; None when it was not started for one.
   */
  pr?: number | null;
  /**
   * The engine's own status for the run when it differs from `status`, shown as is.
   */
  raw?: string | null;
  /**
   * The run's id.
   */
  runId: string;
  /**
   * When the run started, or was queued while it waits, ISO 8601 UTC (`2026-10-02T17:00:00Z`).
   */
  startedAt: string;
  /**
   * The run's status: `running` or `queued`.
   */
  status: "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped";
  /**
   * The step the run entered last among those running; empty while it is queued or between steps.
   */
  step: string;
  /**
   * When the run entered `step`, ISO 8601 UTC; empty when `step` is.
   */
  stepStartedAt: string;
  /**
   * Each of the DAG's steps by name with its status in this run.
   */
  steps: {
    [k: string]: "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped";
  };
  /**
   * The Board task the run works on (`TASK-N`); None when it names none.
   */
  task?: string | null;
  /**
   * A link to the run in the scheduler's own page; empty when it has none.
   */
  url?: string;
}
/**
 * One run of a DAG within the last day, running or over, with the parameters it started with.
 */
export interface RecentRun {
  /**
   * The attempt of the step the run is on (or failed on); None when the engine counts none.
   */
  attempt?: number | null;
  /**
   * The commit the run built, as the engine names it; None when it names none.
   */
  commit?: string | null;
  /**
   * The last failure's message (the step's, or the run's); None when nothing failed.
   */
  failure?: string | null;
  /**
   * When the run ended, ISO 8601 UTC; empty while it runs.
   */
  finishedAt: string;
  /**
   * The `KEY=value` parameters the run started with, by name; empty when it had none.
   */
  params: {
    [k: string]: string;
  };
  /**
   * The pull request the run was started for; None when it was not started for one.
   */
  pr?: number | null;
  /**
   * The engine's own status for the run when it differs from `status`, shown as is.
   */
  raw?: string | null;
  /**
   * The run's id.
   */
  runId: string;
  /**
   * When the run started, ISO 8601 UTC (`2026-10-02T17:00:00Z`).
   */
  startedAt: string;
  /**
   * The run's status.
   */
  status: "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped";
  /**
   * Each step the run reached by name with its status in this run.
   */
  steps: {
    [k: string]: "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped";
  };
  /**
   * The Board task a `dag-run-task-<N>-<ts>` run id names (`TASK-N`); None for any other run.
   */
  task?: string | null;
  /**
   * A link to the run in the scheduler's own page; empty when it has none.
   */
  url?: string;
}
/**
 * What a DAG declares about a rerun of it: safe (all None), once per `key`, or repeating its effects.
 */
export interface Rerun {
  /**
   * What the DAG keys its effects by, so a rerun for the same key repeats none; None when it declares no key.
   */
  key: string | null;
  /**
   * Why a rerun repeats the DAG's effects; None when the DAG declares it does not.
   */
  repeats: string | null;
  /**
   * The step whose effects repeat; None when the DAG names none.
   */
  step: string | null;
}
/**
 * A DAG's runs over the last seven days.
 */
export interface RunStats {
  /**
   * The share of those runs that failed; None while none is over.
   */
  failureShare: number | null;
  /**
   * The summed duration of the window's runs that are over, in hours.
   */
  hours: number;
  /**
   * The median duration of those runs; None while none is over.
   */
  medianSeconds: number | null;
  /**
   * The 95th-percentile duration of those runs; None while none is over.
   */
  p95Seconds: number | null;
  /**
   * The runs that began in the window, over or not.
   */
  runs: number;
}
/**
 * One step of a DAG in its latest run.
 */
export interface Step {
  /**
   * Names of the steps that must finish before this one starts.
   */
  depends: string[];
  /**
   * The phase kind the step declares (`agent`), or None when it declares none.
   */
  kind: string | null;
  /**
   * The step's outcomes in the runs that are over, newest first, at most five; empty when the scheduler keeps none or the step never ran.
   *
   * @maxItems 5
   */
  last:
    | []
    | ["not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped"]
    | [
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped",
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped"
      ]
    | [
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped",
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped",
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped"
      ]
    | [
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped",
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped",
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped",
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped"
      ]
    | [
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped",
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped",
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped",
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped",
        "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped"
      ];
  /**
   * The lock the step takes so no other holder runs at once; None when it declares none or the scheduler has no lock to declare.
   */
  lock: string | null;
  /**
   * The step's name, unique within its DAG.
   */
  name: string;
  /**
   * What must hold for the step to run, as the scheduler states it; None when it declares none.
   */
  precondition: string | null;
  /**
   * The engine's own status for the step when it differs from `status`, shown as is.
   */
  raw?: string | null;
  /**
   * The step's status in the latest run.
   */
  status: "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped";
}
/**
 * A machine the page draws: its states, transitions and the machines that open under it. `name` is the machine's key; the rest match the REST `Machine`.
 */
export interface GraphMachine {
  /**
   * Only the board machine: the writers that are runs workflows.
   */
  dagActors?: string[] | null;
  /**
   * Only the board machine: the skill machine each launching DAG starts.
   */
  launches?: {
    [k: string]: Launch;
  } | null;
  /**
   * Only the board machine: the state ids along its axis, in order (New to Done).
   */
  mainLine?: string[] | null;
  name: string;
  /**
   * The edge a finished skill hands to; null when the machine declares none.
   */
  next?: HeldNext | null;
  /**
   * The third party whose events move this machine ("GitHub"); absent for a machine StarPulse's own actors move.
   */
  source?: string | null;
  states: MachineState[];
  /**
   * The machines that open under this machine's states; the board's first is its In Progress delivery machine.
   */
  submachines?: Submachine[] | null;
  /**
   * Only the board machine: the state ids the Star Map draws at each stage, left to right, a tier's states stacked in its cell; a state no tier names is drawn with the tier at the mean of the tiers its transitions join it to, stacked in it or in a tier of its own after it, else in a tier of its own after the last, and with none the Board draws its own columns.
   */
  tiers?: string[][] | null;
  transitions: Transition[];
  /**
   * Its YAML-declared writers per event.
   */
  writers?: {
    [k: string]: Writer[];
  } | null;
  [k: string]: unknown;
}
/**
 * A runs workflow's launch: the skill it starts and the machine that skill draws, null when it has none.
 */
export interface Launch {
  machine: string | null;
  skill: string;
  [k: string]: unknown;
}
export interface HeldNext {
  /**
   * Whether the next edge runs a skill or an operation.
   */
  kind: "skill" | "operation";
  /**
   * The skill or operation the edge hands to.
   */
  name: string;
  [k: string]: unknown;
}
/**
 * Where a Board state opens into another machine, and which Board event each inner final state fires.
 */
export interface Submachine {
  exits: {
    [k: string]: string;
  };
  machine: string;
  /**
   * The machine the link opens under: `board`, or the machine whose `state` it hangs off.
   */
  parent: string;
  /**
   * Inner event to the Board event it fires; empty when the link routes none.
   */
  routes?: {
    [k: string]: string;
  };
  /**
   * The skill a session runs while the inner machine does; empty when the link names none.
   */
  skill?: string;
  state: string;
  /**
   * What has to hold for the inner machine to run under `state`; empty when always.
   */
  when: string;
  [k: string]: unknown;
}
export interface Transition {
  /**
   * The skill sentence that authorizes the transition; absent when its YAML cites none.
   */
  cite?: Cite | null;
  event: string;
  source: string;
  target: string;
  [k: string]: unknown;
}
/**
 * The sentence of a skill that sends a session down a transition.
 */
export interface Cite {
  quote: string;
  skill: string;
  [k: string]: unknown;
}
/**
 * Who fires a Board event: a runs workflow (by `<instance>/<workflow>` name), `operator` or `agent`.
 */
export interface Writer {
  actor: string;
  trigger: string;
  [k: string]: unknown;
}
/**
 * Which of the board's States play which part, as its machine declares them: a client reads these and never a
 * State's name.
 */
export interface Roles {
  /**
   * Where a task waits on a person.
   */
  attention?: string | null;
  /**
   * Where the work is done: a resting State, else the final one.
   */
  done?: string | null;
  /**
   * Where a task is settled for good.
   */
  final?: string | null;
  /**
   * Where a task starts.
   */
  initial?: string | null;
  /**
   * The open lanes the kanban and the Star Map draw, in the machine's order: every State but the initial and final.
   */
  lanes?: string[];
  /**
   * Where a task waits to be picked up.
   */
  ready?: string | null;
  /**
   * Where a task waits on its pull request.
   */
  review?: string | null;
  /**
   * The States a session starts a task from.
   */
  startable?: string[];
  /**
   * Where a merged task rests while its post-merge QA runs.
   */
  verifying?: string | null;
  /**
   * Where a task waits on its Start Criteria or dependencies.
   */
  waiting?: string | null;
  /**
   * Where a session works a task.
   */
  working?: string | null;
  [k: string]: unknown;
}
/**
 * A page of a ledger's occurrences, newest first, whether older ones remain inside the 24-hour window, and how many the window holds.
 */
export interface OccurrencePage {
  /**
   * The pinned merge rows of the last day that the newest page leaves out; empty on any other event.
   */
  mergePins: Occurrence[];
  /**
   * The merge ledger's 24-hour strip, counted over every row; null on any other event.
   */
  mergeStrip?: MergeStrip | null;
  more: boolean;
  rows: Occurrence[];
  total: number;
  [k: string]: unknown;
}
/**
 * One occurrence of a ledger's event: the merge (or event) and what each workflow did with it.
 */
export interface Occurrence {
  appliedBy?: string | null;
  applies?: string[] | null;
  at: number;
  /**
   * The merge is in a repository the parent pins: `appliedBy` is the parent merge whose pin bump applied it, null until one has.
   */
  child: boolean;
  fails: {
    [k: string]: unknown;
  };
  key: string;
  pinned: boolean;
  pr?: OccurrencePull | null;
  runs: {
    [k: string]: unknown;
  };
  sha?: string | null;
  tasks: string[];
  [k: string]: unknown;
}
/**
 * The pull request a merge came from.
 */
export interface OccurrencePull {
  number: number;
  repo: string;
  url: string;
  [k: string]: unknown;
}
/**
 * The 24-hour strip of the merge ledger: per bucket, the merges, the failed ones and the forced reruns.
 */
export interface MergeStrip {
  bucket: number;
  buckets: StripBucket[];
  since: number;
  [k: string]: unknown;
}
export interface StripBucket {
  failed: number;
  merges: number;
  reruns: number;
  [k: string]: unknown;
}
/**
 * A pull request the PR store holds, as of `fetchedAt`.
 */
export interface PullRequest {
  baseRefName: string;
  body: string;
  /**
   * `pass`, `failing`, `pending` or `none`.
   */
  checks: string;
  /**
   * Seconds since the epoch the store last read it.
   */
  fetchedAt: number;
  /**
   * The paths it changes, null for a record saved before they were kept.
   */
  files?: string[] | null;
  /**
   * Null for a record saved before the branch was kept.
   */
  headRefName?: string | null;
  headRefOid: string;
  isDraft: boolean;
  /**
   * The merge commit, null until merged.
   */
  mergeSha?: string | null;
  mergeable: string;
  mergedAt?: string | null;
  number: number;
  repo: string;
  requiredChecks: RequiredCheck[];
  /**
   * `OPEN`, `MERGED` or `CLOSED`.
   */
  state: string;
  /**
   * Open review threads.
   */
  threads: number;
  /**
   * Each open thread's id and its first comment's author, among the first 100 threads; null for a record saved before they were kept.
   */
  unresolvedThreads?: UnresolvedThread[] | null;
  /**
   * GitHub's last update of it, an ISO time.
   */
  updatedAt?: string | null;
  [k: string]: unknown;
}
export interface RequiredCheck {
  name: string;
  /**
   * `pass`, `failing`, `pending` or `missing`.
   */
  result: string;
  [k: string]: unknown;
}
export interface UnresolvedThread {
  /**
   * Null for a deleted account.
   */
  author?: string | null;
  id: string;
  [k: string]: unknown;
}
/**
 * The scheduler's status and the stream position it was read at.
 */
export interface SchedulerRead {
  position: number;
  status: SchedulerChange;
  [k: string]: unknown;
}
/**
 * The scheduler's status after one change, as `GET /api/admin` serves it: whether it admits tasks and the capacity strip's readings.
 * A field a server without a dispatch loop does not serve is null.
 */
export interface SchedulerChange {
  blockedBy?: SchedulerBlock[] | null;
  capacityLimits?: SchedulerCapacityLimits | null;
  dimensions: SchedulerDimension[];
  enabled: boolean;
  fullAccounts?: boolean;
  gateHistory?: SchedulerGateRow[] | null;
  harness: string;
  inFlight?: SchedulerSession[] | null;
  needsOperator?: SchedulerOperatorTask[] | null;
  next?: SchedulerNext | null;
  pauses?: SchedulerPause[] | null;
  quietHours?: QuietHours | null;
  /**
   * Seconds since the epoch of the last sample, null before the first.
   */
  sampledAt?: number | null;
  sessionCap?: SchedulerSessionCap | null;
  sessionsByHarness?: GraphSchedulerHarnessSessions[] | null;
  [k: string]: unknown;
}
/**
 * One gate holding admission back: a capacity dimension the top task overfits, or `start-limit`, the session-start
 * service refusing every start because its live-session limit is full.
 */
export interface SchedulerBlock {
  /**
   * For `start-limit`, the refusals since a start last landed.
   */
  count?: number | null;
  limit: number;
  name: "cpu" | "memory" | "sessions" | "review" | "start-limit";
  use: number;
  [k: string]: unknown;
}
/**
 * The cpu and memory limits the scheduler admits against.
 */
export interface SchedulerCapacityLimits {
  cpu: SchedulerCapacityLimit;
  memory: SchedulerCapacityLimit;
  [k: string]: unknown;
}
/**
 * The cpu or memory limit in force, in percent, and where it comes from.
 */
export interface SchedulerCapacityLimit {
  /**
   * What `starpulse.toml` gives this dimension, which clearing the Admin limit returns to.
   */
  configLimit: number;
  limit: number;
  /**
   * `admin` when an operator set the limit in Admin, `starpulse.toml` when the config's limit holds.
   */
  source: "admin" | "starpulse.toml";
  [k: string]: unknown;
}
/**
 * One capacity dimension's use against its limit: percent for `cpu` and `memory`, a count for `sessions`, points for `review`.
 */
export interface SchedulerDimension {
  limit: number;
  name: "cpu" | "memory" | "sessions" | "review";
  use: number;
  [k: string]: unknown;
}
/**
 * One kept row of the gate history: every dimension's reading and every gate that held admission back at `at`.
 */
export interface SchedulerGateRow {
  /**
   * When the row was kept, in epoch seconds.
   */
  at: number;
  blockedBy: SchedulerBlock[];
  dimensions: SchedulerDimension[];
  [k: string]: unknown;
}
/**
 * A session the scheduler started whose task is still running: the strip's Sessions menu draws one row of it.
 */
export interface SchedulerSession {
  /**
   * The task's agent profile, empty when it has none.
   */
  model: string;
  /**
   * When the loop started the session, in epoch seconds.
   */
  started: number;
  task: string;
  title: string;
  /**
   * The session's address, as `start` answered it.
   */
  url: string;
  [k: string]: unknown;
}
/**
 * A task in the eligible lane that waits on the operator's decision rather than on capacity.
 */
export interface SchedulerOperatorTask {
  task: string;
  title: string;
  [k: string]: unknown;
}
/**
 * The task the loop would admit next, or, when none fits, the top-ranked one and what it waits on.
 */
export interface SchedulerNext {
  /**
   * The Priority matrix cell the task ranked by, `<impact>/<urgency>`, or `default` when it has no Impact or Urgency.
   */
  priority: string;
  /**
   * `goes next`, `quiet hours` while the quiet hours hold admission, `<harness> usage limit` or `<harness> start halted: ...` while that harness is paused, or the first dimension the task overfits, which the strip shows after `waits:`.
   */
  reason: string;
  task: string;
  title: string;
  verdict: "starting" | "waits";
  [k: string]: unknown;
}
/**
 * A harness whose admission is paused until `until` after a usage or credit limit.
 */
export interface SchedulerPause {
  harness: string;
  reason: string;
  /**
   * When admission for this harness may resume, in epoch seconds.
   */
  until: number;
  [k: string]: unknown;
}
/**
 * The session cap the selected harness runs under and where it comes from.
 */
export interface SchedulerSessionCap {
  /**
   * What `starpulse.toml` gives this harness, which clearing the Admin cap returns to.
   */
  configLimit: number;
  harness: string;
  limit: number;
  /**
   * `admin` when an operator set the cap in Admin, `starpulse.toml` when the config's limit holds.
   */
  source: "admin" | "starpulse.toml";
  [k: string]: unknown;
}
/**
 * One harness's sessions in flight against its own session cap.
 */
export interface GraphSchedulerHarnessSessions {
  harness: string;
  limit: number;
  use: number;
  [k: string]: unknown;
}
/**
 * One open task as a card draws it.
 */
export interface GraphTask {
  /**
   * Every key the task held before this one.
   */
  aliases: string[];
  /**
   * The task was archived: its record is read from the archive, off the board's lanes.
   */
  archived: boolean;
  /**
   * What a park for the operator asks: what happened, the blocker, the options and the question; null until a park asks.
   */
  ask?: {
    [k: string]: unknown;
  } | null;
  assignee?: string | null;
  /**
   * What the task actor awaits for the task (checks, a record, a machine); null when nothing.
   */
  awaiting?: Awaiting | null;
  /**
   * Seconds since the epoch the task was made.
   */
  created: number;
  /**
   * The task's creation as its History records it; null for a task whose History records none.
   */
  creation: Creation | null;
  /**
   * The acceptance criteria, in order.
   */
  criteria: TaskCriterion[];
  /**
   * What the task waits on, in the order its record names them.
   */
  dependencies: Dependency[];
  description: string;
  /**
   * Seconds since the epoch the task entered its state: an archived task's last one.
   */
  entered: number;
  /**
   * The task's events on every machine since the epoch second `since`, oldest first.
   */
  events: GraphMachineEvent[];
  /**
   * The `dependencies` of `record` a dependency no longer waits on: each task archived or Done of any age, as `finished` answers.
   */
  finishedDependencies: string[];
  /**
   * The key of the finished task this one follows up; empty when none.
   */
  follows: string;
  /**
   * Who froze the task, when and why; null for a task no one froze.
   */
  frozen?: Frozen | null;
  /**
   * The task's current key, such as `TASK-12`, the name a card draws; select `uuid` for the identity a rename never changes.
   */
  id: string;
  impact: string;
  /**
   * The task's current handle, the same as `id`; `uuid`, this key and any of `aliases` name the task in `task(id:)`.
   */
  key: string;
  /**
   * The task's kind field (`execute`, `decide`), null when it has none.
   */
  kind?: string | null;
  labels: string[];
  /**
   * The task's lane changes, oldest first; none for a task the history has never seen.
   */
  lanePath: LaneStep[];
  /**
   * Each link the task holds, whatever its role, oldest first, as the link table stores it.
   */
  links: TaskLink[];
  machinePath: MachinePath;
  /**
   * Where the task stands now: its lane on `board`, then each machine it took an event on, in the order it first did.
   */
  machineStates: TaskMachineState[];
  /**
   * The task's rows on every machine the page draws but the board, as `TaskPage.machineTasks` lists them: the drawer reads them on open, so a view's first load need not.
   */
  machineTasks: MachineTask[];
  /**
   * Each of the task's fields holding a word of `words`, in field order, with the text around them: why a search found it.
   */
  matches: SearchMatch[];
  /**
   * The milestone the task is filed under; null for none.
   */
  milestone?: Ref | null;
  /**
   * The task's mode field, `attended` or `unattended`; null when it has none.
   */
  mode?: string | null;
  /**
   * The profile the task's sessions run on; null when it names none.
   */
  model?: string | null;
  /**
   * The verdict on each column the task may move to, judged by the board's guards now.
   */
  moves: GraphMove[];
  /**
   * Why the task waits on a person: the first line of its `## Needs attention` section; empty in any other lane.
   */
  pauseReason: string;
  /**
   * An In Progress task's phase: the state of the submachine link it is held in, null for a task in no working lane or held by none.
   */
  phase?: string | null;
  /**
   * How many times the task's plan was rewritten after work began.
   */
  planRevisions: number;
  /**
   * The lane the task held before its last lane change, as `state` spells it; null for a task that never changed lane.
   */
  previousLane?: string | null;
  /**
   * The pull requests the task cites, as the PR store holds them.
   */
  prs: PullRequest[];
  /**
   * What the board's `readable` rules find broken in the description; empty when it reads well or the task is done.
   */
  readable: string;
  /**
   * Every field the task's file holds, as the board stores it, with the pull requests it cites as `pulls`: the base an
   * edit names. A query selecting only `id`, `record`, `archived`, `entered` and `finishedDependencies` reaches an archived task too.
   */
  record: {
    [k: string]: unknown;
  };
  /**
   * The claim-TTL release the task's claim ended in: when, the session, its last renewal and the TTL; null when none ended it.
   */
  released?: {
    [k: string]: unknown;
  } | null;
  /**
   * The reply a send-back hold still waits on from the task's holder; null when none holds it.
   */
  replyOwed?: string | null;
  /**
   * The task's holder is gone and the task actor holds its resume: a session started over it would race the actor.
   */
  resumeHeld: boolean;
  /**
   * The scheduler runs that name the task, each once, newest first.
   */
  runs: TaskRun[];
  /**
   * What the holder's session is doing, for a held working task; null for any other.
   */
  sessionActivity?: GraphSessionActivity | null;
  /**
   * The sessions pinned to the task, each once, in the order they were first pinned.
   */
  sessions: TaskSession[];
  /**
   * The task's size field in points, null when it has none.
   */
  size?: number | null;
  /**
   * The skill the task is in, null when none holds it.
   */
  skill?: TaskSkill | null;
  /**
   * The task actor holds the task's start or resume until there is room for its session.
   */
  slotHeld?: boolean | null;
  /**
   * Where the task came from: the `source` its creation recorded, empty for none.
   */
  source: string;
  /**
   * The task's tokens by phase over the last week, none for a task that spent nothing in it; null, with an error, when
   * the telemetry cannot be read.
   */
  spend?: SpendPhase[] | null;
  /**
   * The members split out of this batch umbrella, and the split this task came from: the umbrella's `spend` still holds their work from before the split.
   */
  spendSplits: SpendSplit[];
  /**
   * The events a Waiting task waits on, or an operator answer; empty for none.
   */
  startCriteria: {
    [k: string]: unknown;
  }[];
  /**
   * The state the task is in, lower-cased, spaces as `_`.
   */
  state: string;
  /**
   * Each state the task has left on `machine`, or on every machine when null, oldest first; the state it holds is not one yet.
   */
  stays: Stay[];
  /**
   * The state the task holds in the skill machine its phase opens, null when no skill holds it.
   */
  substate?: string | null;
  tier: string;
  title: string;
  /**
   * Each case of the task's sessions, oldest first, as stored when it ended.
   */
  traces: Trace[];
  type: string;
  /**
   * Seconds since the epoch of the task's last write of any kind.
   */
  updatedAt: number;
  urgency: string;
  /**
   * The task's immutable UUID, its key until the task is stamped.
   */
  uuid: string;
  workable: boolean;
  [k: string]: unknown;
}
/**
 * The event the task actor awaits for a held working task, which the card draws in place of an idle session.
 */
export interface Awaiting {
  /**
   * What ends the wait: `checks`, `pull request record`, `deliver machine` or `<machine> machine`.
   */
  event: string;
  /**
   * The pull request number the event is on; absent for a machine.
   */
  pr?: number | null;
  [k: string]: unknown;
}
/**
 * Who created a task, and when.
 */
export interface Creation {
  /**
   * Seconds since the epoch.
   */
  at: number;
  /**
   * The session `created_by` names, else the actor that made the task.
   */
  by: string;
  [k: string]: unknown;
}
/**
 * One acceptance criterion of a Board task and whether it is checked.
 */
export interface TaskCriterion {
  checked: boolean;
  text: string;
  [k: string]: unknown;
}
/**
 * One thing a task waits on.
 */
export interface Dependency {
  /**
   * The one acceptance criterion of `task` waited on, such as 2 for `TASK-5#2`; null for the whole task.
   */
  criterion?: number | null;
  kind: "TASK" | "OPERATOR";
  /**
   * The question asked, when `kind` is `OPERATOR`.
   */
  question?: string | null;
  /**
   * The task waited on, when `kind` is `TASK`.
   */
  task?: Ref | null;
  [k: string]: unknown;
}
/**
 * A reference to another board item: stored by `id`, its `key` filled in on read.
 */
export interface Ref {
  /**
   * The item's UUID, its key for an item never stamped with one.
   */
  id: string;
  key: string;
  [k: string]: unknown;
}
/**
 * One machine event of a task, with the states it moved the task between.
 */
export interface GraphMachineEvent {
  at: number;
  event: string;
  from: string;
  machine: string;
  to: string;
  [k: string]: unknown;
}
/**
 * The freeze the task actor holds a task in: who asked, when and why.
 */
export interface Frozen {
  at: string;
  by: string;
  reason: string;
  [k: string]: unknown;
}
/**
 * One lane change of a task.
 */
export interface LaneStep {
  /**
   * Seconds since the epoch.
   */
  at: number;
  /**
   * The actor that made the change, null on a change recorded before actors were kept.
   */
  by?: string | null;
  /**
   * The lane it left, null for the task's first.
   */
  from?: string | null;
  to: string;
  [k: string]: unknown;
}
/**
 * One link a task holds to a change, as stored.
 */
export interface TaskLink {
  /**
   * Seconds since the epoch the link was written.
   */
  at: number;
  /**
   * The change the link names, as stored (`change:github:acme/widgets:7`).
   */
  ref: string;
  /**
   * Who asked for the link.
   */
  requestedBy: string;
  /**
   * What the link says of the change: `delivers`, `cites` or `holds`.
   */
  role: string;
  [k: string]: unknown;
}
/**
 * The task's path on a machine the page draws, an error for any other.
 */
export interface MachinePath {
  path: MachineStep[];
  steps: number;
  [k: string]: unknown;
}
/**
 * One event of a task on a lifecycle machine, with the state it left the task in.
 */
export interface MachineStep {
  at: number;
  event: string;
  state: string;
  [k: string]: unknown;
}
/**
 * Where a task stands now on one machine.
 */
export interface TaskMachineState {
  machine: string;
  /**
   * Seconds since the epoch the task entered `state`.
   */
  since: number;
  state: string;
  [k: string]: unknown;
}
/**
 * One task of a machine other than the board, as the stored body draws it under `machine`.
 */
export interface MachineTask {
  active: number;
  id: string;
  machine: string;
  model: string;
  state: string;
  steps: number;
  /**
   * The board task it is tied to, null when none.
   */
  task?: string | null;
  title: string;
  trail: TrailStep[];
  [k: string]: unknown;
}
/**
 * One step of a machine task's trail: the state it entered, the event that moved it and when.
 */
export interface TrailStep {
  at: number;
  event: string;
  id?: string | null;
  state: string;
  [k: string]: unknown;
}
/**
 * One field of a task holding a searched word.
 */
export interface SearchMatch {
  /**
   * `task`, `title`, `description`, `criteria`, `notes` or `comments`.
   */
  field: string;
  /**
   * The field's text around the words, cut with `…`.
   */
  snippet: string;
  [k: string]: unknown;
}
/**
 * The verdict on moving a task to one column: allowed, or guarded by a declared rule.
 */
export interface GraphMove {
  /**
   * The verdict for an actor a guard treats apart from the rest; any other actor meets the move's own.
   */
  actors: ActorVerdict[];
  allowed: boolean;
  reason: string;
  skill: string;
  /**
   * The column's state id.
   */
  to: string;
  warnings: RuleBreak[];
  /**
   * The actors the machine declares for the event behind the move; empty when any actor may make it.
   */
  writers: string[];
  [k: string]: unknown;
}
/**
 * What a guard says to one actor about a move.
 */
export interface ActorVerdict {
  actor: string;
  allowed: boolean;
  reason: string;
  skill: string;
  warnings: RuleBreak[];
  [k: string]: unknown;
}
/**
 * One board rule a move breaks: what it needs and the skill that produces it.
 */
export interface RuleBreak {
  /**
   * What the broken rule needs.
   */
  reason: string;
  /**
   * The skill that produces what the rule needs; empty when none.
   */
  skill?: string;
}
/**
 * One scheduler run a task's id names, linked to the run's own page.
 */
export interface TaskRun {
  startedAt: string;
  status: string;
  url: string;
  [k: string]: unknown;
}
/**
 * What a task's holder session is doing now.
 */
export interface GraphSessionActivity {
  last_turn_at?: string | null;
  state: string;
  [k: string]: unknown;
}
/**
 * One session pinned to a task.
 */
export interface TaskSession {
  /**
   * The board's harness, the one every session runs in: a pin records none of its own.
   */
  harness: string;
  /**
   * When the session was first pinned to the task, epoch seconds.
   */
  pinned_at: number;
  session: string;
  [k: string]: unknown;
}
/**
 * The skill a held task is in: its machine's states in order, the state it holds and the edge its machine hands to next.
 */
export interface TaskSkill {
  /**
   * The state the task holds, null when it holds none.
   */
  current?: string | null;
  /**
   * The skill machine's name.
   */
  name: string;
  /**
   * The edge a finished skill hands to; null when the machine declares none.
   */
  next?: HeldNext | null;
  /**
   * The machine's state ids, in the order it declares them.
   */
  states: string[];
  [k: string]: unknown;
}
/**
 * One phase of one task: the tokens its steps burned, and the task's total against its cell's norm.
 */
export interface SpendPhase {
  /**
   * `task_wte` is over three times `norm_wte`.
   */
  above_norm: boolean;
  cache_read: number;
  cache_write: number;
  /**
   * The compactions that fell in the phase.
   */
  compactions: number;
  first_at: number;
  input: number;
  /**
   * The task's `kind-*` label, without the prefix; null when it has none.
   */
  kind: string | null;
  last_at: number;
  models: string[];
  /**
   * Why `phase_norm_wte` is null: `batch umbrella`, `no kind or size`, or `under 5 peers in kind × size`; null when there is a norm.
   */
  no_norm_reason: string | null;
  /**
   * The `profile` of the cell `phase_norm_wte` came from, or `mixed` for the kind and size cell pooling every profile; null when there is no norm.
   */
  norm_profile: string | null;
  /**
   * The sum of `phase_norm_wte` over the task's phases; null when any is null.
   */
  norm_wte: number | null;
  output: number;
  /**
   * The most input, cache-read and cache-write tokens one request held.
   */
  peak_context: number;
  /**
   * `claim`, `implement`, `qa`, `deliver` or `review_fix`. A main-thread step under `qa` that edits a file, and the session's later main-thread `qa` steps until it launches a subagent (a lens round) or loads another skill, are `implement`; subagent `qa` steps stay `qa`; see `docs/sources.md`.
   */
  phase: string;
  /**
   * `wte` is over three times `phase_norm_wte`.
   */
  phase_above_norm: boolean;
  /**
   * The median `wte` of this phase over the tasks of the task's kind, size and `profile` that ran it, or of its kind and size when that profile has under five; null under five.
   */
  phase_norm_wte: number | null;
  /**
   * `<model>-<effort>` of the phase's first main-thread step, each `unknown` when unrecorded.
   */
  profile?: string;
  /**
   * The subagents' share of `steps`.
   */
  side_steps: number;
  /**
   * The task's `size-*` label; null when it has none.
   */
  size: number | null;
  /**
   * Model requests, a subagent's included.
   */
  steps: number;
  task: string;
  /**
   * `wte` summed over the task's phases.
   */
  task_wte: number;
  /**
   * Uncached input + 1.25 x cache write + 0.1 x cache read + 5 x output.
   */
  wte: number;
  [k: string]: unknown;
}
/**
 * One member split out of a batch umbrella, whose spend up to the split stays billed to the umbrella.
 */
export interface SpendSplit {
  /**
   * The key the member had in the umbrella, such as `M1`.
   */
  member: string;
  /**
   * The task the member became.
   */
  task: string;
  /**
   * The batch umbrella that was billed.
   */
  umbrella: string;
  [k: string]: unknown;
}
/**
 * One state a task held on a machine, with its length and the spend recorded while the task held it.
 */
export interface Stay {
  /**
   * Seconds since the epoch the task entered the state.
   */
  enteredAt: number;
  machine: string;
  /**
   * Written by the one-time conversion of history from before Stays were kept.
   */
  reconstructed: boolean;
  /**
   * How long the task held the state.
   */
  seconds: number;
  /**
   * One per model and effort pair: empty for a Stay no session spent in, null when its spend is unknown, never zero.
   */
  spend?: StaySpend[] | null;
  state: string;
  [k: string]: unknown;
}
/**
 * What the Model steps of one model and effort pair spent during a Stay.
 */
export interface StaySpend {
  cacheRead: number;
  cacheWrite: number;
  /**
   * Null when the harness recorded none.
   */
  effort?: string | null;
  input: number;
  model: string;
  output: number;
  /**
   * Model steps.
   */
  steps: number;
  wte: number;
  [k: string]: unknown;
}
/**
 * One case of a task: a skill one of its sessions ran on it, and the Activities its main thread performed.
 */
export interface Trace {
  /**
   * In order, adjacent repeats collapsed.
   */
  activities: string[];
  /**
   * Equal ordered Activities give an equal key.
   */
  clusterKey: string;
  /**
   * Seconds since the epoch of the case's last step.
   */
  endedAt: number;
  /**
   * False when the session ended inside the case.
   */
  finished: boolean;
  session: string;
  /**
   * Null for work under no skill.
   */
  skill?: string | null;
  /**
   * Seconds since the epoch the case began.
   */
  startedAt: number;
  [k: string]: unknown;
}
/**
 * A page of the tasks a read found, how many it found, and the stream position it was read at: a `tasks` subscription from it carries each change after the read. `settled`, `milestoneDone`, `archivedToday` and `machineTasks` hold the whole board, never narrowed by the filter; `machineTasks(only:)` keeps one machine's, and `part` of `parts` one share of the tasks.
 */
export interface TaskPage {
  /**
   * The tasks archived since local midnight.
   */
  archivedToday: number;
  items: GraphTask[];
  /**
   * The tasks of every machine but the board; `only` keeps that machine's, and `part` (from 0) of `parts` keeps that share of the tasks, so the parts together hold each row once.
   */
  machineTasks: MachineTask[];
  /**
   * Each milestone's completed count: its settled tasks plus the completed ones older than the window.
   */
  milestoneDone: MilestoneCount[];
  position: number;
  /**
   * The finished window: each task settled or created in the last 24 hours.
   */
  settled: SettledTask[];
  /**
   * Every task the filter keeps, whatever page `offset` and `limit` cut from them.
   */
  total: number;
  [k: string]: unknown;
}
/**
 * One milestone's count of tasks completed in the last day.
 */
export interface MilestoneCount {
  done: number;
  milestone: string;
  [k: string]: unknown;
}
/**
 * One finished task of the last day, as the stored board body's `settled` map holds it. `state` is `completed` or the other settled state, `at` when it settled and `created` when it was made (null when the read model does not hold it).
 */
export interface SettledTask {
  at?: number | null;
  created?: number | null;
  id: string;
  labels: string[];
  milestone: string;
  model: string;
  state: string;
  title: string;
  [k: string]: unknown;
}
/**
 * One error a query met, as the GraphQL over HTTP spec names its fields.
 */
export interface GraphqlError {
  /**
   * Machine-readable detail; `code` is `REREAD` for a lost stream position.
   */
  extensions?: {
    [k: string]: unknown;
  } | null;
  locations?:
    | {
        [k: string]: number;
      }[]
    | null;
  message: string;
  path?: (string | number)[] | null;
  [k: string]: unknown;
}
/**
 * A 413: the body is over the size limit.
 */
export interface GraphqlTooLarge {
  /**
   * Only the fields the query selected, each as the model describes it; the server sends the answer as the query shaped it, unchecked against these models.
   */
  data?: GraphqlData | null;
  errors?: GraphqlError[] | null;
  [k: string]: unknown;
}
/**
 * A 404: a subscription for something the server holds none of.
 */
export interface GraphqlNotFound {
  /**
   * Only the fields the query selected, each as the model describes it; the server sends the answer as the query shaped it, unchecked against these models.
   */
  data?: GraphqlData | null;
  errors?: GraphqlError[] | null;
  [k: string]: unknown;
}
/**
 * A 410: the stream position the client resumes from is no longer held; its error code is `REREAD`.
 */
export interface GraphqlGone {
  /**
   * Only the fields the query selected, each as the model describes it; the server sends the answer as the query shaped it, unchecked against these models.
   */
  data?: GraphqlData | null;
  errors?: GraphqlError[] | null;
  [k: string]: unknown;
}
/**
 * The contract checks `starpulse doctor` runs; `ok` is false when any fails.
 */
export interface ContractReport {
  checks: ContractCheck[];
  ok: boolean;
  [k: string]: unknown;
}
/**
 * One check of the contract between the config and the machines' DAG cues.
 */
export interface ContractCheck {
  /**
   * `cue:<dag>` or `repo:<name>`.
   */
  check: string;
  reason: string;
  status: "pass" | "warn" | "fail";
  [k: string]: unknown;
}
/**
 * `GET /api/daily-reports`: the buckets of one machine's range, empty when it made no move in it.
 */
export interface DailyReports {
  items: DailyReportItem[];
  [k: string]: unknown;
}
/**
 * One bucket of a daily report: the transitions counted, and the summed length, Model steps and WTE of the Stays
 * they ended.
 */
export interface DailyReportItem {
  bucket: string;
  count: number;
  seconds: number;
  steps: number;
  wte: number;
  [k: string]: unknown;
}
/**
 * A doc as the board's reader gives it: the summary and the text after its front matter.
 */
export interface DocRecord {
  /**
   * The keys it answered to before a rename: each still resolves.
   */
  aliases?: string[];
  /**
   * The doc was archived: read from the archive, off the open ones.
   */
  archived?: boolean;
  body: string;
  created_date: string;
  /**
   * The UUID, which never changes with its key; the key itself until one is stamped.
   */
  id: string;
  /**
   * The key it is filed under, such as `doc-45`: what a rename changes and an alias remembers.
   */
  key: string;
  path: string;
  title: string;
  type: string;
  updated_date: string;
  [k: string]: unknown;
}
/**
 * `GET /api/docs`: one page of the docs the query keeps, without bodies, and how many it keeps.
 */
export interface Docs {
  items: DocSummary[];
  total: number;
  [k: string]: unknown;
}
/**
 * A doc as the board's lister gives it: its front matter and where it is filed, without its body.
 */
export interface DocSummary {
  /**
   * The keys it answered to before a rename: each still resolves.
   */
  aliases?: string[];
  /**
   * The doc was archived: read from the archive, off the open ones.
   */
  archived?: boolean;
  created_date: string;
  /**
   * The UUID, which never changes with its key; the key itself until one is stamped.
   */
  id: string;
  /**
   * The key it is filed under, such as `doc-45`: what a rename changes and an alias remembers.
   */
  key: string;
  path: string;
  title: string;
  type: string;
  updated_date: string;
  [k: string]: unknown;
}
/**
 * `POST /graphql`: the data the query asked for, and the errors it met; a query the schema refuses has errors only.
 */
export interface GraphqlResponse {
  /**
   * Only the fields the query selected, each as the model describes it; the server sends the answer as the query shaped it, unchecked against these models.
   */
  data?: GraphqlData | null;
  errors?: GraphqlError[] | null;
  [k: string]: unknown;
}
/**
 * `GET /api/harnesses`: the tiers in order and each harness with its models and efforts.
 */
export interface Harnesses {
  harnesses: HarnessBody[];
  tiers: string[];
  [k: string]: unknown;
}
export interface HarnessBody {
  label: string;
  name: string;
  reason: string | null;
  sessions: boolean;
  tiers: {
    [k: string]: HarnessTier;
  };
  [k: string]: unknown;
}
export interface HarnessTier {
  efforts: string[];
  model: string;
  models?: {
    [k: string]: string;
  } | null;
  run_efforts?: {
    [k: string]: string;
  } | null;
  [k: string]: unknown;
}
/**
 * `GET /api/jobs`: one page of the runs workflows as the snapshot lists them and how many there are, with the
 * domains, cues, pools and the error a runs instance reported, and the stream position the list was read at: a
 * `jobs` subscription from it carries every change after.
 */
export interface Jobs {
  /**
   * The DAGs cued by a Board event.
   */
  cues: Cue[];
  /**
   * The DAG domains the config declares.
   */
  domains: Domain[];
  error: string | null;
  items: DagBody[];
  /**
   * The concurrency pools the DAGs run on, each named `<instance>/<pool>`.
   */
  pools: Pool[];
  position: number;
  total: number;
  [k: string]: unknown;
}
/**
 * A DAG that runs on the same trigger as a Board event's writer but writes no lane itself.
 */
export interface Cue {
  dag: string;
  event: string;
  /**
   * Seconds after the event a run of the DAG may take to start before the Ledger draws the merge overdue.
   */
  grace?: number;
  on: string;
  /**
   * How a failed run of the DAG clears: `forced` only on a green forced rerun, `next` on the DAG's next green run.
   */
  resolves?: ("forced" | "next") | null;
  state: string;
  [k: string]: unknown;
}
/**
 * A domain's DAGs; `processes` package them when configured.
 */
export interface Domain {
  dags: DomainDag[];
  name: string;
  processes?: DomainProcess[];
  [k: string]: unknown;
}
export interface DomainDag {
  name: string;
  [k: string]: unknown;
}
/**
 * A named package of a domain's DAGs.
 */
export interface DomainProcess {
  dags: DomainDag[];
  name: string;
  [k: string]: unknown;
}
/**
 * One concurrency pool: the cap on the runs that may execute at once, and the runs holding or awaiting it.
 */
export interface Pool {
  /**
   * The most runs the pool lets execute at once.
   */
  cap: number;
  /**
   * The pool's name, unique on its scheduler; a DAG's `pool` names it.
   */
  name: string;
  /**
   * The runs waiting for the pool to have room.
   */
  queued: number;
  /**
   * The runs executing on the pool now.
   */
  running: number;
}
/**
 * A machine in the structured shape `GET /api/machines/{name}` reads and the machine writes take: each state with
 * its `id`, each transition and writer with its `event`, each launch with its `name`, the links both ways, and the
 * Board's `layout` and governing `policies` rows. `skill` and `hash` are read only, `base` is written only.
 */
export interface MachineRecord {
  base?: string;
  children: MachineLink[];
  hash?: string | null;
  launches?: {
    [k: string]: JsonValue;
  }[];
  layout?: {
    [k: string]: JsonValue;
  };
  name: string;
  next?: MachineNext;
  parents: MachineLink[];
  policies?: {
    [k: string]: JsonValue;
  };
  skill?: string;
  source?: string;
  states: {
    [k: string]: JsonValue;
  }[];
  transitions: {
    [k: string]: JsonValue;
  }[];
  type: "machine" | "phase machine" | "sub-machine";
  writers?: {
    [k: string]: JsonValue;
  }[];
}
/**
 * One parent-state-to-child link: the `machine` at the other end, the parent's `state` the child runs in, the
 * child final state to parent event `exits`, the non-final ones a sequence leaves from as `routes`, and the `when` and
 * `skill` the parent's link names.
 */
export interface MachineLink {
  exits?: {
    [k: string]: string;
  };
  machine: string;
  routes?: {
    [k: string]: string;
  };
  skill?: string;
  state: string;
  when?: string;
}
export interface MachineNext {
  kind: "skill" | "operation";
  name: string;
}
/**
 * `GET /api/machines`: one page of the declared machines by name, and how many the filter keeps.
 */
export interface MachinePage {
  items: MachineRow[];
  total: number;
  [k: string]: unknown;
}
/**
 * A machine of `GET /api/machines`: its name, its declared `type` and the links of the machines it runs under.
 */
export interface MachineRow {
  name: string;
  parents?: MachineLink[];
  type: "machine" | "phase machine" | "sub-machine";
  [k: string]: unknown;
}
/**
 * A milestone as the board's reader gives it: its sections as text and bullet lists, and its whole description.
 */
export interface MilestoneRecord {
  adrs: string[];
  /**
   * The keys it answered to before a rename: each still resolves.
   */
  aliases?: string[];
  /**
   * The milestone was archived: read from the archive, off the open ones.
   */
  archived?: boolean;
  description: string;
  /**
   * The UUID, which never changes with its key; the key itself until one is stamped.
   */
  id: string;
  /**
   * The key it is filed under, such as `m-12`: what a rename changes and an alias remembers.
   */
  key: string;
  outcome: string;
  retro: string;
  specs: string[];
  title: string;
  [k: string]: unknown;
}
/**
 * `GET /api/milestones`: one page of the milestones the query keeps (the open ones by ascending number) and how many it keeps.
 */
export interface Milestones {
  items: MilestoneRecord[];
  total: number;
  [k: string]: unknown;
}
/**
 * `GET /api/policies`: one page of the policies by name, and how many the filters keep.
 */
export interface PolicyPage {
  items: Policy[];
  total: number;
  [k: string]: unknown;
}
/**
 * A policy as the version that governs holds it. `version` is the hash of its name, `on` and bindings.
 */
export interface Policy {
  bindings: Binding[];
  id: string;
  name: string;
  on: boolean;
  version: string;
  [k: string]: unknown;
}
export interface Binding {
  action:
    | SendMessageAction
    | StartSessionAction
    | PostEventAction
    | SetTaskFieldAction
    | OpenIncidentAction
    | PauseSessionAction
    | ResumeSessionAction
    | StopSessionAction
    | PostPullRequestStatusAction
    | ClosePullRequestsAction
    | EnqueuePullRequestsAction
    | RunCommandAction;
  condition?: Condition | null;
  hook: TransitionHook | TaskChangeHook;
  name: string;
}
export interface SendMessageAction {
  kind: "send_message";
  text: string;
}
export interface StartSessionAction {
  kind: "start_session";
  prompt?: string | null;
}
export interface PostEventAction {
  event: string;
  kind: "post_event";
  machine: string;
}
export interface SetTaskFieldAction {
  field: string;
  kind: "set_task_field";
  value: JsonValue;
}
export interface OpenIncidentAction {
  key: string;
  kind: "open_incident";
  type: string;
}
export interface PauseSessionAction {
  kind: "pause_session";
}
export interface ResumeSessionAction {
  kind: "resume_session";
}
export interface StopSessionAction {
  kind: "stop_session";
}
export interface PostPullRequestStatusAction {
  context: string;
  description?: string | null;
  kind: "post_pull_request_status";
  state: "pending" | "success" | "failure";
}
export interface ClosePullRequestsAction {
  comment?: string | null;
  drafts_only?: boolean;
  kind: "close_pull_requests";
}
export interface EnqueuePullRequestsAction {
  kind: "enqueue_pull_requests";
}
export interface RunCommandAction {
  /**
   * @minItems 1
   */
  command: [string, ...string[]];
  kind: "run_command";
}
export interface Condition {
  all: Clause[];
}
export interface Clause {
  field: string;
  op: "is" | "is_not" | "in" | "has" | "set" | "unset";
  subject: "task" | "session" | "pull_request";
  value?: {
    [k: string]: unknown;
  };
}
/**
 * A move of `machine`, narrowed to an `event`, the state it leaves (`from`) and the state it enters (`to`), each by key.
 */
export interface TransitionHook {
  event?: string | null;
  from?: string | null;
  machine: string;
  point: "transition";
  to?: string | null;
}
/**
 * A change of a task's `field`, narrowed to the new `value`.
 */
export interface TaskChangeHook {
  field: string;
  point: "task_change";
  value?: {
    [k: string]: unknown;
  };
}
/**
 * Whether the server can serve the board; `components` names `store`, `board`, `writer` and `contexts`, and the route
 * answers 503 with this body when any is not ready. `migration` names a `starpulse migrate` holding the store's write
 * lock.
 */
export interface ReadyReport {
  components: {
    [k: string]: ReadyComponent;
  };
  migration?: string | null;
  ready: boolean;
  [k: string]: unknown;
}
/**
 * One part of the server `/api/health` judges.
 */
export interface ReadyComponent {
  detail: string;
  ready: boolean;
  [k: string]: unknown;
}
/**
 * `POST /api/steps`: the seconds each step of one `command` run took, and its reuse hit or miss.
 *
 * `steps` names at most 100 steps (`[a-z0-9_.:-]`, 64 characters) with their seconds; `outcome` is how the run ended.
 */
export interface StepsRequest {
  command: string;
  outcome: "ok" | "failed";
  reuse?: ("hit" | "miss") | null;
  steps?: {
    /**
     * This interface was referenced by `undefined`'s JSON-Schema definition
     * via the `patternProperty` "^[a-z0-9_.:-]{1,64}$".
     */
    [k: string]: number;
  };
}
/**
 * `POST /api/tasks`: create one task in the lane `status` names or else the board's starting lane, stamped
 * `created_by: <harness>:<session>`.
 */
export interface CreateRequest {
  acceptanceCriteria?: string[] | null;
  actor?: string | null;
  adrNeeded?: string | null;
  assignee?: string | null;
  /**
   * Tasks that gain the new task as a dependency.
   */
  blocks?: string[] | null;
  brief: Brief;
  /**
   * File the task as held by `session`: the task actor pins that session and moves the task to In Progress.
   */
  claim?: boolean;
  definitionOfDone?: string[] | null;
  dependencies?: string[] | null;
  documentation?: string[] | null;
  /**
   * Words to search the board for a task that does this work: the server searches them, the citations in the text and its meaning, and records what it finds as `duplicateSearch`.
   */
  duplicateQueries?: string[] | null;
  duplicateResolution?: string | null;
  duplicateSearch?: string | null;
  follows?: string | null;
  harness?: string | null;
  impact?: string | null;
  /**
   * The kind of work the task is.
   */
  kind?: ("mechanical" | "execute" | "diagnose" | "decide" | "spike" | "one-off") | null;
  labels?: string[] | null;
  members?: {
    [k: string]: MemberKindSize;
  } | null;
  milestone?: string | null;
  /**
   * Whether a person attends the task's session.
   */
  mode?: ("attended" | "unattended") | null;
  notes?: string | null;
  priority?: string | null;
  profile?: string | null;
  ref?: string | null;
  references?: string[] | null;
  /**
   * The client's key for this send: a create sent again with it answers the first send's answer.
   */
  request_key?: string | null;
  session?: string | null;
  /**
   * The task's size in points.
   */
  size?: (1 | 2 | 3 | 5 | 8) | null;
  skill?: string | null;
  source?: string | null;
  status?: string | null;
  task?: string | null;
  tier?: string | null;
  title: string;
  type?: string | null;
  urgency?: string | null;
}
/**
 * A task's description as fields; `rollback` is required when `blast_radius.undo` is 2 or more.
 */
export interface Brief {
  blast_radius: BlastRadius;
  cited?: string[] | null;
  current_state: string;
  example?: string | null;
  open_questions?: string[] | null;
  /**
   * @minItems 1
   */
  out_of_scope: [string, ...string[]];
  outcome: string;
  rollback?: string | null;
  /**
   * @minItems 1
   */
  scope: [string, ...string[]];
  /**
   * @minItems 1
   */
  stop_conditions: [string, ...string[]];
  terms?: Term[] | null;
  why: string;
}
/**
 * The four scores, each 0 to 3, and the sentence on the worst axis.
 */
export interface BlastRadius {
  data: number;
  detect: number;
  note: string;
  reach: number;
  undo: number;
}
export interface Term {
  meaning: string;
  term: string;
}
/**
 * One batch member's kind and size, each without its label prefix. A member split out of the umbrella stays under
 * the task it became, `split` naming the member key it had.
 */
export interface MemberKindSize {
  kind: string;
  size: string;
  split?: string;
}
/**
 * `POST /api/tasks/batch`: several writes in one send, each answered on its own.
 */
export interface TaskBatchRequest {
  /**
   * @minItems 1
   */
  ops: [TaskCreateOp | TaskPatchOp | TaskArchiveOp, ...(TaskCreateOp | TaskPatchOp | TaskArchiveOp)[]];
  /**
   * The client's key for this send: a batch sent again with it answers the first send's answer.
   */
  request_key?: string | null;
}
/**
 * One create of a batch: what `POST /api/tasks` takes, named by `op`.
 */
export interface TaskCreateOp {
  acceptanceCriteria?: string[] | null;
  actor?: string | null;
  adrNeeded?: string | null;
  assignee?: string | null;
  /**
   * Tasks that gain the new task as a dependency.
   */
  blocks?: string[] | null;
  brief: Brief;
  /**
   * File the task as held by `session`: the task actor pins that session and moves the task to In Progress.
   */
  claim?: boolean;
  definitionOfDone?: string[] | null;
  dependencies?: string[] | null;
  documentation?: string[] | null;
  /**
   * Words to search the board for a task that does this work: the server searches them, the citations in the text and its meaning, and records what it finds as `duplicateSearch`.
   */
  duplicateQueries?: string[] | null;
  duplicateResolution?: string | null;
  duplicateSearch?: string | null;
  follows?: string | null;
  harness?: string | null;
  impact?: string | null;
  /**
   * The kind of work the task is.
   */
  kind?: ("mechanical" | "execute" | "diagnose" | "decide" | "spike" | "one-off") | null;
  labels?: string[] | null;
  members?: {
    [k: string]: MemberKindSize;
  } | null;
  milestone?: string | null;
  /**
   * Whether a person attends the task's session.
   */
  mode?: ("attended" | "unattended") | null;
  notes?: string | null;
  op: "create";
  priority?: string | null;
  profile?: string | null;
  ref?: string | null;
  references?: string[] | null;
  /**
   * The client's key for this send: a create sent again with it answers the first send's answer.
   */
  request_key?: string | null;
  session?: string | null;
  /**
   * The task's size in points.
   */
  size?: (1 | 2 | 3 | 5 | 8) | null;
  skill?: string | null;
  source?: string | null;
  status?: string | null;
  task?: string | null;
  tier?: string | null;
  title: string;
  type?: string | null;
  urgency?: string | null;
}
/**
 * One change of a batch: what `PATCH /api/tasks/{id}` takes, named by `op`, for the task `task` names.
 */
export interface TaskPatchOp {
  actor?: string | null;
  base?: EditBase;
  changes?: TaskChanges;
  comment?: string | null;
  harness?: string | null;
  op: "patch";
  /**
   * Why the writer closes or reopens the task: only beside a `changes.status` move to Done, recorded on the task as `Closed with a reason: <reason>`, or from Done.
   */
  reason?: string | null;
  rebind?: true | null;
  /**
   * The client's key for this send: an edit sent again with it answers the first send's answer.
   */
  request_key?: string | null;
  session?: string | null;
  task: string;
}
/**
 * The value each changed field had when the caller read it, a field the record holds as it holds it: a field the
 * edit does not change may be named or left out.
 */
export interface EditBase {
  acceptanceCriteria?: ChecklistItem[];
  actorMemory?: {
    [k: string]: JsonValue;
  };
  adrNeeded?: string;
  ask?: OperatorAsk | null;
  assignee?: string;
  definitionOfDone?: ChecklistItem[];
  dependencies?: string[];
  dependencyNeeds?: string[];
  description?: string;
  documentation?: string[];
  duplicateResolution?: string;
  duplicateSearch?: string;
  finalSummary?: string;
  follows?: string;
  frozen?: FrozenEdit | null;
  impact?: string;
  kind?: ("mechanical" | "execute" | "diagnose" | "decide" | "spike" | "one-off") | null;
  labels?: string[];
  members?: {
    [k: string]: MemberKindSize;
  };
  milestone?: string;
  mode?: ("attended" | "unattended") | null;
  modifiedFiles?: string[];
  needsAttention?: string;
  notes?: string;
  plan?: string;
  priority?: string;
  profile?: string;
  references?: string[];
  size?: (1 | 2 | 3 | 5 | 8) | null;
  source?: string;
  startCriteria?: StartCriterion[];
  status?: string;
  tier?: string;
  title?: string;
  type?: string;
  urgency?: string;
}
/**
 * One acceptance criterion or definition-of-done item; an item without `n` is numbered after the highest given.
 */
export interface ChecklistItem {
  checked: boolean;
  n?: number;
  text: string;
}
/**
 * What a park for the operator asks: what happened, the blocker that stops the work, the operator's two to five
 * options (the first is the recommendation) and the one question only the operator can answer.
 */
export interface OperatorAsk {
  blocker: string;
  happened: string;
  /**
   * @minItems 2
   * @maxItems 5
   */
  options:
    | [string, string]
    | [string, string, string]
    | [string, string, string, string]
    | [string, string, string, string, string];
  question: string;
}
/**
 * Who froze the task, when and why.
 */
export interface FrozenEdit {
  at?: string | number | null;
  by?: string | null;
  reason?: string | null;
}
/**
 * One criterion in the `start_criteria` field. `kind` is its condition type: an `event` subject a Waiting task waits
 * on, the `operator_answer` to the question in `subject` (`met` once the answer is recorded, `evidence` its text), or a `check` an agent
 * judges. `gate` is `start` (the default) or `stop`, a condition on which the work stops.
 */
export interface StartCriterion {
  acceptMet?: boolean;
  ask?: string;
  commit?: string;
  evidence?: string;
  expectBy?: string;
  gate?: "start" | "stop";
  id: string;
  kind: "event" | "operator_answer" | "check";
  met?: boolean;
  subject: string;
}
/**
 * What a `PATCH` of a task changes: an edit's fields, and the three states it sets once, which have no base.
 */
export interface TaskChanges {
  acceptanceCriteria?: ChecklistItem[];
  actorMemory?: {
    [k: string]: JsonValue;
  };
  adrNeeded?: string;
  appendNotes?: string;
  archived?: false;
  ask?: OperatorAsk | null;
  assignee?: string;
  brief?: Brief;
  completed?: true;
  definitionOfDone?: ChecklistItem[];
  dependencies?: string[];
  dependencyNeeds?: string[];
  description?: string;
  documentation?: string[] | null;
  duplicateResolution?: string;
  duplicateSearch?: string;
  finalSummary?: string;
  follows?: string;
  frozen?: FrozenEdit | null;
  impact?: string;
  kind?: ("mechanical" | "execute" | "diagnose" | "decide" | "spike" | "one-off") | null;
  labels?: string[];
  members?: {
    [k: string]: MemberKindSize;
  };
  milestone?: string;
  mode?: ("attended" | "unattended") | null;
  modifiedFiles?: string[];
  needsAttention?: string;
  notes?: string;
  plan?: string;
  planReason?: string;
  priority?: string;
  profile?: string;
  references?: string[];
  retired?: true;
  size?: (1 | 2 | 3 | 5 | 8) | null;
  source?: string;
  startCriteria?: StartCriterion[];
  status?: string;
  tier?: string;
  title?: string;
  type?: string;
  urgency?: string;
}
/**
 * One archive of a batch: what `DELETE /api/tasks/{id}` takes, named by `op`, for the task `task` names.
 */
export interface TaskArchiveOp {
  actor?: string | null;
  harness?: string | null;
  op: "archive";
  reason?: string | null;
  /**
   * The client's key for this send: an archive sent again with it answers the first send's answer.
   */
  request_key?: string | null;
  session?: string | null;
  task: string;
}
/**
 * `PATCH /api/tasks/{id}`: the fields that change, each with the value the caller read in `base`.
 *
 * `changes` is checked against `base`: a field another writer changed since is refused 409. What else a change does
 * follows from the field it names, and the task actor carries out any lane move:
 *
 * - `dependencies`, `needsAttention` or `startCriteria` alone and with no `base` parks the task on that wait, the
 *   `comment` beside it: tasks that must reach Done (or `TASK-N#K` for one open criterion), what only the operator can
 *   do, or events an alert or a deploy emits;
 * - `status` of a Done task back to In Progress or Ready, with the `reason`, reopens it (`archived: false` beside it
 *   when it was archived); a task that is not Done is refused 409; a task an open pull request cites reopens into Ready;
 * - `archived: false` alone returns an archived task to the board;
 * - `completed: true` moves the Done task into the board's completed tasks;
 * - `retired: true` takes the finished task off the board into the history store's retired tasks;
 * - `frozen: {"reason": ...}` asks the task actor to freeze the task in its lane, and `frozen: null` to lift the
 *   freeze, which only the operator or the freezer may ask (anyone may lift an agent's freeze of a never-started task);
 * - `assignee` alone dispatches that session to the task; the `base` assignee is the holder, found dead, whose lease
 *   the dispatch ends first, and `rebind: true` leaves a Needs attention task parked (its session resumed under a new
 *   id).
 *
 * A move to Done carries a `reason` when the board's machine `policy.close_with_reason` names the writer's role
 * (`operator`, `actor`, `holder`, `non_holder` or `anyone`; a machine that names none refuses it): the move skips the
 * machine's writers, the comment `Closed with a reason: <reason>` with a `Requested by:` line records it, and the
 * board's Done guard still judges the write.
 */
export interface TaskPatchRequest {
  actor?: string | null;
  base?: EditBase;
  changes?: TaskChanges;
  comment?: string | null;
  harness?: string | null;
  /**
   * Why the writer closes or reopens the task: only beside a `changes.status` move to Done, recorded on the task as `Closed with a reason: <reason>`, or from Done.
   */
  reason?: string | null;
  rebind?: true | null;
  /**
   * The client's key for this send: an edit sent again with it answers the first send's answer.
   */
  request_key?: string | null;
  session?: string | null;
}
/**
 * `POST /api/tasks/{id}/start`: start a session for the task on `profile`; `harness` defaults to `claude`.
 */
export interface TaskStartRequest {
  actor?: string | null;
  harness?: string | null;
  mode?: string | null;
  profile: string;
  session?: string | null;
}
/**
 * `POST /api/milestones`: open a milestone; only the title is required.
 */
export interface MilestoneCreateRequest {
  adrs?: string[] | null;
  outcome?: string | null;
  retro?: string | null;
  specs?: string[] | null;
  title: string;
}
/**
 * `POST /api/machines/batch`: the machine writes to apply, in order.
 */
export interface MachineBatchRequest {
  ops: (CreateMachineOp | PutMachineOp | ArchiveMachineOp)[];
}
/**
 * A batch op doing what `POST /api/machines` does with `body`.
 */
export interface CreateMachineOp {
  body: MachineRecord;
  op: "create";
}
/**
 * A batch op doing what `PUT /api/machines/{name}` does with `body`.
 */
export interface PutMachineOp {
  body: MachineRecord;
  name: string;
  op: "put";
}
/**
 * A batch op doing what `DELETE /api/machines/{name}` does.
 */
export interface ArchiveMachineOp {
  name: string;
  op: "archive";
}
/**
 * What `PUT /api/policies/{name}` takes: the whole policy. Off, none of its bindings act.
 */
export interface PolicyDocument {
  bindings: Binding[];
  name: string;
  on: boolean;
}
/**
 * `PATCH /api/milestones/{id}`: write the `fields` named, if each still reads as `base` has it, so writers of
 * different fields do not refuse each other.
 */
export interface MilestonePatchRequest {
  base: MilestoneBase;
  fields: MilestoneFields;
}
/**
 * What the writer last read of each field it patches.
 */
export interface MilestoneBase {
  adrs?: string[] | null;
  archived?: boolean | null;
  outcome?: string | null;
  retro?: string | null;
  specs?: string[] | null;
  title?: string | null;
}
/**
 * The fields a patch changes. `archived: false` returns an archived milestone to the open ones.
 */
export interface MilestoneFields {
  adrs?: string[];
  archived?: false;
  outcome?: string;
  retro?: string;
  specs?: string[];
  title?: string;
}
/**
 * `POST /api/milestones/batch`: the milestone writes to apply, in order.
 */
export interface MilestoneBatchRequest {
  ops: (CreateMilestoneOp | PatchMilestoneOp | ArchiveMilestoneOp)[];
}
/**
 * A batch op doing what `POST /api/milestones` does with `body`.
 */
export interface CreateMilestoneOp {
  body: MilestoneCreateRequest;
  op: "create";
}
/**
 * A batch op doing what `PATCH /api/milestones/{id}` does with `body`.
 */
export interface PatchMilestoneOp {
  body: MilestonePatchRequest;
  id: string;
  op: "patch";
}
/**
 * A batch op doing what `DELETE /api/milestones/{id}` does.
 */
export interface ArchiveMilestoneOp {
  id: string;
  op: "archive";
}
/**
 * `POST /api/docs`: file a doc; only the title is required. `type` is `specification`, `guide`, `readme`, `postmortem` or `other`; `extension` (default `md`) is the file's type.
 */
export interface DocCreateRequest {
  body?: string | null;
  extension?: string | null;
  folder?: string | null;
  /**
   * The client's key for this send: a create sent again with it answers the first send's doc.
   */
  request_key?: string | null;
  title: string;
  type?: string | null;
}
/**
 * `PATCH /api/docs/{id}`: write the `fields` named, if each still reads as `base` has it, so writers of different
 * fields do not refuse each other.
 */
export interface DocPatchRequest {
  base: DocBase;
  fields: DocFields;
}
/**
 * What the writer last read of each field it patches. `folder` is the directory of the record's `path`, empty at
 * the top of the docs folder.
 */
export interface DocBase {
  archived?: boolean | null;
  body?: string | null;
  folder?: string | null;
  title?: string | null;
  type?: string | null;
}
/**
 * The fields a patch changes. `archived: false` returns an archived doc to `folder` under the board's docs (the
 * docs folder itself when absent); a `folder` on an open doc moves it there.
 */
export interface DocFields {
  archived?: false;
  body?: string;
  folder?: string;
  title?: string;
  type?: string;
}
/**
 * `POST /api/docs/batch`: the doc writes to apply, in order.
 */
export interface DocBatchRequest {
  ops: (CreateDocOp | PatchDocOp | ArchiveDocOp)[];
}
/**
 * A batch op doing what `POST /api/docs` does with `body`.
 */
export interface CreateDocOp {
  body: DocCreateRequest;
  op: "create";
}
/**
 * A batch op doing what `PATCH /api/docs/{id}` does with `body`.
 */
export interface PatchDocOp {
  body: DocPatchRequest;
  id: string;
  op: "patch";
}
/**
 * A batch op doing what `DELETE /api/docs/{id}` does.
 */
export interface ArchiveDocOp {
  id: string;
  op: "archive";
}
/**
 * `POST /graphql`: one GraphQL document and the operation of it to run.
 */
export interface GraphqlRequest {
  /**
   * The operation of the document to run.
   */
  operationName?: string | null;
  /**
   * The GraphQL document: a fragment and the named queries a view stores.
   */
  query: string;
  /**
   * The values of the operation's variables.
   */
  variables?: {
    [k: string]: JsonValue;
  } | null;
}
/**
 * `PUT /api/harnesses`: the tier names in order and/or each harness that changes, whole, by name; a harness left
 * out keeps its config, and the result must still define every tier on every harness.
 */
export interface HarnessesRequest {
  harnesses?: HarnessBodyRequest[] | null;
  tiers?: string[] | null;
}
/**
 * A harness as `PUT /api/harnesses` takes it, whole, as GET answers it: an unknown key is refused.
 */
export interface HarnessBodyRequest {
  label: string;
  name: string;
  reason: string | null;
  sessions: boolean;
  tiers: {
    [k: string]: HarnessTierRequest;
  };
}
/**
 * A tier as `PUT /api/harnesses` takes it: an unknown key is refused.
 */
export interface HarnessTierRequest {
  efforts: string[];
  model: string;
  models?: {
    [k: string]: string;
  } | null;
  run_efforts?: {
    [k: string]: string;
  } | null;
}
/**
 * `PUT /api/incidents`: open the incident `incident.<type>.<key>` (each a NATS subject token) through the task actor,
 * with `session` the finder's. The actor files the incident's owner task, or joins the one it has; `owner` names an open
 * task to be that owner instead. With `failingPull`, the incident holds only the tasks whose open pull request's checks
 * read failing. `kinds` and `areas` are the incident's scope; with neither, the type's `[bridge.incidents.<type>]`.
 */
export interface IncidentRequest {
  actor?: string | null;
  areas?: string[];
  failingPull?: boolean;
  harness?: string | null;
  key: string;
  kinds?: string[];
  owner?: string;
  session?: string | null;
  type: string;
}
export interface Snapshot {
  /**
   * How many tasks were archived since local midnight, the window of the Done count.
   */
  archived_today?: number | null;
  /**
   * The ids of the done tasks from before local midnight that the board feed holds as a stub, left out of `flows`: the page reads them from the task query.
   */
  cold_done?: string[] | null;
  /**
   * The DAGs cued by a Board event.
   */
  cues?: Cue[] | null;
  dags: DagBody[];
  /**
   * The DAG domains.
   */
  domains?: Domain[] | null;
  error: string | null;
  flows: FlowSnapshot[];
  /**
   * Every lifecycle machine the server draws, and `runs`.
   */
  graphs: string[];
  /**
   * The pinned merge rows of the last day that the newest page leaves out.
   */
  mergePins?: LedgerRow[] | null;
  mergeStrip?: MergeStrip | null;
  /**
   * How many tasks each milestone has completed, counted over every settled task though `settled` holds only the recent ones.
   */
  milestone_done?: {
    [k: string]: number;
  } | null;
  now: number;
  /**
   * The concurrency pools the DAGs run on.
   */
  pools?: Pool[] | null;
  /**
   * Each open task's pull requests, by task id.
   */
  pulls?: {
    [k: string]: Pull[];
  } | null;
  /**
   * True while a just-started server is still reading its board: its Board is partial until a snapshot without it follows.
   */
  reading?: boolean | null;
  /**
   * Which State plays which part on the board.
   */
  roles?: Roles | null;
  settled: {
    [k: string]: Settled;
  };
  [k: string]: unknown;
}
export interface FlowSnapshot {
  agents: RawTask[];
  chain?: string[] | null;
  depth?: number | null;
  last?: number | null;
  machine: Machine;
  name: string;
  /**
   * The state and event names the flow's agents' trail points index, each once.
   */
  names?: string[] | null;
  nested?: string[] | null;
  parent?: string | null;
  stuck?: Stuck | null;
  ties?: Tie[] | null;
  [k: string]: unknown;
}
/**
 * A Backlog task. On the board its state is its lane; on every other machine, the state its latest machine event left it in.
 */
export interface RawTask {
  active?: number | null;
  /**
   * Why a Board task needs an ADR; empty or absent when it needs none.
   */
  adr_needed?: string | null;
  /**
   * The keys the task answered to before a rename: each still resolves.
   */
  aliases?: string[];
  /**
   * What a park for the operator asks, as four fields; absent until a park asks.
   */
  ask?: OperatorAsk | null;
  /**
   * The session that last claimed a Board task; empty when none has, absent off the Board.
   */
  assignee?: string | null;
  /**
   * The event the task actor awaits for a held In Progress task; null when it awaits none.
   */
  awaiting?: Awaiting | null;
  /**
   * When a Board task was created, in epoch seconds; null or absent when unknown.
   */
  created?: number | null;
  /**
   * A Board task's acceptance criteria in file order; absent off the Board.
   */
  criteria?: TaskCriterion[] | null;
  /**
   * A Board task's Definition of Done items in file order; absent off the Board.
   */
  definition_of_done?: TaskCriterion[] | null;
  /**
   * A task's pull requests it has a `delivers` link to.
   */
  delivered?: string[] | null;
  /**
   * A task's dependencies, as task ids.
   */
  dependencies?: string[] | null;
  /**
   * A task's Backlog description.
   */
  description?: string | null;
  /**
   * How a Board task's duplicate search resolved its candidates; empty or absent when none.
   */
  duplicate_resolution?: string | null;
  /**
   * The queries a Board task's duplicate search ran; empty or absent when none.
   */
  duplicate_search?: string | null;
  /**
   * When a Board task entered its lane, epoch seconds; absent when the server holds no time for it.
   */
  entered?: number | null;
  /**
   * The id of the finished task a Board task follows up; empty or absent when none.
   */
  follows?: string | null;
  /**
   * The freeze the task actor holds the task in; no move of it lands until it is lifted.
   */
  frozen?: Frozen | null;
  /**
   * Why the board's holds hook withholds a task's move, one reason per blocking task as the hook printed it; null when it withholds none.
   */
  holds?: string[] | null;
  /**
   * The task's key, such as `TASK-45`; `uuid` is the identity a rename never changes.
   */
  id: string;
  /**
   * A Board task's Impact (low, medium or high); empty or absent when it has none.
   */
  impact?: string | null;
  /**
   * The kind of work a Board task is; absent until set.
   */
  kind?: ("mechanical" | "execute" | "diagnose" | "decide" | "spike" | "one-off") | null;
  labels?: string[] | null;
  /**
   * A Board task's milestone; empty or absent when it has none.
   */
  milestone?: string | null;
  /**
   * Whether a person attends a Board task's session; absent until set.
   */
  mode?: ("attended" | "unattended") | null;
  model: string;
  /**
   * The verdict on each Board column the task may move to, by state id; a snapshot keeps it for an active task only.
   */
  moves?: {
    [k: string]: Move;
  } | null;
  /**
   * Why a paused Board task waits for a person; empty when it is not paused, absent off the Board.
   */
  pause_reason?: string | null;
  /**
   * The Board lane the task left on its last move; absent before it has moved.
   */
  previous?: string | null;
  /**
   * The agent profile a Board task is routed to; empty when none, absent off the Board.
   */
  profile?: string | null;
  /**
   * A task's pull requests: the pages of the changes it has a `delivers` or `cites` link to.
   */
  prs?: string[] | null;
  /**
   * The first `readable` guard rule a Board task's description breaks, with its line; empty when it reads well, absent off the Board.
   */
  readable?: string | null;
  /**
   * A task's references: the links and paths its record names, a pull request among them.
   */
  references?: string[] | null;
  /**
   * The claim-TTL release a Board task's claim ended in; null when none ended it.
   */
  released?: ClaimRelease | null;
  /**
   * The reply a send-back hold still waits on from an In Progress task's holder; null when none holds it.
   */
  reply_owed?: string | null;
  /**
   * The task actor holds an In Progress task's resume, for the scheduler's admission or an awaited event; null when it holds none.
   */
  resume_held?: boolean | null;
  /**
   * A task's runs: those a runs adapter tags with its id.
   */
  runs?: TaskRun[] | null;
  /**
   * What a held In Progress task's holder session is doing; absent off that lane or when unheld.
   */
  session_activity?: SessionActivity | null;
  /**
   * A Board task's size in points; absent until set.
   */
  size?: (1 | 2 | 3 | 5 | 8) | null;
  /**
   * The skill machine an In Progress task is held in; absent off the held view.
   */
  skill?: HeldSkill | null;
  /**
   * A card whose start or resume the task actor holds until there is room for its session; null otherwise.
   */
  slot_held?: boolean | null;
  /**
   * The key the producer filed a Board task under (`task create --source`); empty or absent when none.
   */
  source?: string | null;
  /**
   * The events a Waiting Board task waits on, or an operator answer; absent off the Board.
   */
  start_criteria?: StartCriterion[] | null;
  state: string;
  steps?: number | null;
  /**
   * A task's phase, substate, skill and open-dependency count, as its read-model row stores them.
   */
  stored?: {
    [k: string]: unknown;
  } | null;
  /**
   * A machine's task: the id of the Backlog task its events name.
   */
  task?: string | null;
  /**
   * A Board task's tier (regression, bug, leverage, standard or decide); absent on a row an adapter does not tier.
   */
  tier?: string | null;
  title: string;
  /**
   * A machine task's steps, as points indexing the `names` of the flow or move delta.
   */
  trail?: ([unknown, unknown, unknown] | [unknown, unknown, unknown, unknown])[] | null;
  /**
   * A Board task's type; empty or absent when it has none.
   */
  type?: string | null;
  /**
   * When an open Board task was last written in any way, epoch seconds; absent on a Done task's card.
   */
  updated_at?: number | null;
  /**
   * A Board task's Urgency (low, medium or high); empty or absent when it has none.
   */
  urgency?: string | null;
  /**
   * The task's stored UUID; empty for a task with none yet.
   */
  uuid?: string;
  /**
   * Whether a Board task can be worked now.
   */
  workable?: boolean | null;
  /**
   * When a workable Board task entered its lane, epoch seconds: it has been workable since then.
   */
  workable_since?: number | null;
  [k: string]: unknown;
}
/**
 * The verdict on moving a task to one column: allowed, or guarded by a declared rule.
 */
export interface Move {
  /**
   * The verdict for an actor a guard treats apart from the rest, such as one it exempts or warns, by actor; any other actor meets the move's own.
   */
  actors?: {
    [k: string]: Verdict;
  };
  /**
   * False when a guard the board writer enforces would refuse the move.
   */
  allowed: boolean;
  /**
   * What the refusing guard needs; empty when the move is allowed.
   */
  reason?: string;
  /**
   * The skill that produces what the guard needs; empty when allowed.
   */
  skill?: string;
  /**
   * The lane rules the move breaks that the actor is warned of and may still make.
   */
  warnings?: RuleBreak[];
  /**
   * The actors the machine YAML declares for the event behind the move; empty when it declares none, and then any actor may make it.
   */
  writers?: string[];
}
/**
 * What a guard says to one actor about a move: allowed, or the reason and skill of the rule that refuses it.
 */
export interface Verdict {
  /**
   * False when a guard would refuse the move to this actor.
   */
  allowed: boolean;
  /**
   * What the refusing guard needs; empty when allowed.
   */
  reason?: string;
  /**
   * The skill that produces what the guard needs; empty when allowed.
   */
  skill?: string;
  /**
   * The lane rules the move breaks that this actor is warned of and may still make, each with its skill.
   */
  warnings?: RuleBreak[];
}
/**
 * The claim a Board task's claim-TTL sweep, or its idle holder's release, ended: when, and the session, last renewal and TTL.
 */
export interface ClaimRelease {
  /**
   * When the release was recorded, epoch seconds.
   */
  at: number;
  /**
   * The task actor ended this claim because its holder sat idle, not the TTL sweep.
   */
  idle?: boolean;
  /**
   * The session's last renewal before the release, epoch seconds.
   */
  last_renewal: number;
  session: string;
  /**
   * The claim TTL, in seconds, the session missed.
   */
  ttl: number;
  [k: string]: unknown;
}
/**
 * What a held working task's holder session is doing, read from its transcript when the snapshot is drawn.
 */
export interface SessionActivity {
  /**
   * Seconds idle when the snapshot was drawn; present only when idle.
   */
  idle_s?: number | null;
  /**
   * The holder session's latest assistant message with text, cut to 2000 characters with an ellipsis; absent when it has not reported.
   */
  last_message?: string | null;
  /**
   * When `last_message` was written, ISO 8601; present with it.
   */
  last_message_at?: string | null;
  /**
   * When the session's last turn was written, ISO 8601; absent when unknown.
   */
  last_turn_at?: string | null;
  /**
   * The holder session's local transcript id, the key its harness events carry; absent when no running session holds the task.
   */
  session?: string | null;
  /**
   * `working` mid-turn, `idle` after a finished turn, `unknown` when no running session with a transcript holds the task.
   */
  state: "working" | "idle" | "unknown";
  [k: string]: unknown;
}
export interface HeldSkill {
  /**
   * The state the task holds in the skill machine.
   */
  current?: string | null;
  /**
   * The skill machine the task is in.
   */
  name: string;
  /**
   * The edge the skill declares; null when none is declared.
   */
  next?: HeldNext | null;
  /**
   * The skill machine's state ids, in declared order.
   */
  states: string[];
  [k: string]: unknown;
}
export interface Machine {
  /**
   * Only the board machine: the writers that are runs workflows.
   */
  dagActors?: string[] | null;
  /**
   * Only the board machine: the skill machine each launching DAG starts.
   */
  launches?: {
    [k: string]: Launch;
  } | null;
  /**
   * Only the board machine: the state ids along its axis, in order (New to Done).
   */
  mainLine?: string[] | null;
  /**
   * The edge a finished skill hands to; null when the machine declares none.
   */
  next?: HeldNext | null;
  /**
   * The third party whose events move this machine ("GitHub"); absent for a machine StarPulse's own actors move.
   */
  source?: string | null;
  states: MachineState[];
  /**
   * The machines that open under this machine's states; the board's first is its In Progress delivery machine.
   */
  submachines?: Submachine[] | null;
  /**
   * Only the board machine: the state ids the Star Map draws at each stage, left to right, a tier's states stacked in its cell; a state no tier names is drawn with the tier at the mean of the tiers its transitions join it to, stacked in it or in a tier of its own after it, else in a tier of its own after the last, and with none the Board draws its own columns.
   */
  tiers?: string[][] | null;
  transitions: Transition[];
  /**
   * Its YAML-declared writers per event.
   */
  writers?: {
    [k: string]: Writer[];
  } | null;
  [k: string]: unknown;
}
/**
 * The longest-stuck task of a machine and every machine nested below it: idle over two hours outside a final state.
 */
export interface Stuck {
  machine: string;
  /**
   * When the task last moved, epoch seconds.
   */
  since: number;
  state: string;
  [k: string]: unknown;
}
/**
 * Where a lifecycle machine is entered from.
 *
 * `declared` is a Submachine on `machine`'s `state`; `dag` is a launch by `dag`, which names no machine or state.
 */
export interface Tie {
  dag: string | null;
  kind: "declared" | "dag";
  machine: string | null;
  state: string | null;
  /**
   * What has to hold for a declared tie to run; empty otherwise.
   */
  when: string;
  [k: string]: unknown;
}
/**
 * One merge occurrence: its pull request and commit, the runs paired with it by DAG, and, for another repository's
 * merge, the parent merge that pinned it.
 */
export interface LedgerRow {
  /**
   * The parent merge's key whose pin bump applied this one; null until one has; absent on a merge of the main repository.
   */
  appliedBy?: string | null;
  applies?: string[] | null;
  /**
   * Epoch seconds the merge landed.
   */
  at: number;
  fails: {
    [k: string]: LedgerFail;
  };
  key: string;
  pinned: boolean;
  pr?: LedgerPull | null;
  runs: {
    [k: string]: LedgerRun;
  };
  sha?: string | null;
  tasks: string[];
  [k: string]: unknown;
}
/**
 * A failed run of a cue the merge row holds open: the step it stopped at, and how the failure clears.
 */
export interface LedgerFail {
  finishedAt: string;
  resolved: LedgerResolved | null;
  resolves: ("forced" | "next") | null;
  runId: string;
  startedAt: string;
  step: string;
  [k: string]: unknown;
}
export interface LedgerResolved {
  at: string;
  runId: string;
  [k: string]: unknown;
}
export interface LedgerPull {
  number: number;
  repo: string;
  url: string;
  [k: string]: unknown;
}
/**
 * One DAG run a merge row carries: `inferred` when time, not the commit, paired it, and `ambiguous` how many other merges landed in its window.
 */
export interface LedgerRun {
  ambiguous: number;
  finishedAt: string;
  inferred: boolean;
  raw?: string | null;
  runId: string;
  startedAt: string;
  status: "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped";
  /**
   * The step running now, or "".
   */
  step: string;
  steps: {
    [k: string]: "not_started" | "queued" | "running" | "succeeded" | "failed" | "aborted" | "skipped";
  };
  [k: string]: unknown;
}
/**
 * One pull request a task cites, as GitHub last answered the server.
 */
export interface Pull {
  /**
   * Commits `main` holds that the PR's head lacks; null once the head branch is gone.
   */
  behind_main?: number | null;
  /**
   * The head commit's check rollup.
   */
  checks: "pass" | "failing" | "pending" | "none";
  /**
   * The PR closed without merging.
   */
  closed?: boolean;
  /**
   * The open PR conflicts with its base branch.
   */
  conflicting?: boolean;
  /**
   * The open PR is still a draft.
   */
  draft?: boolean;
  /**
   * The merge commit's SHA; null until the PR merges.
   */
  merge_sha: string | null;
  merged: boolean;
  /**
   * When the PR merged, ISO 8601 UTC; null until it does.
   */
  merged_at: string | null;
  number: number;
  /**
   * The `org/repo` the PR belongs to; a number alone repeats across repositories.
   */
  repo: string;
  /**
   * Always false: nothing polls GitHub, so a record is current until a newer event lands.
   */
  stale: boolean;
  /**
   * Unresolved review threads.
   */
  threads: number;
  url: string;
  [k: string]: unknown;
}
/**
 * A task that left the Board's lanes for good: where it settled, when, and the title, assignee, milestone and labels it settled with.
 */
export interface Settled {
  at: number | null;
  created: number | null;
  /**
   * The labels it settled with.
   */
  labels?: string[];
  /**
   * The milestone it settled in; empty when it had none.
   */
  milestone?: string;
  model: string;
  state: string;
  title: string;
  [k: string]: unknown;
}
/**
 * The analytics spend route's body: each task's tokens by phase, oldest task first.
 */
export interface Spend {
  now: number;
  spend: SpendPhase[];
  window_s: number;
  [k: string]: unknown;
}
/**
 * The trajectory analytics: the paths of the runs that ended in a terminal over a window.
 */
export interface Trajectories {
  betweenness: {
    [k: string]: number;
  };
  bottleneck: Bottleneck | null;
  calibration: Calibration;
  chain: {
    [k: string]: ChainState;
  };
  ended: number;
  forecast: Forecast[];
  gates: GateSummary[];
  goal: string;
  history_s: number;
  loops: LevelLoop[];
  machine: string;
  norm: Norm | null;
  now: number;
  outliers: Outlier[];
  runs: TrajectoryRun[];
  variants: Variant[];
  window_s: number;
  [k: string]: unknown;
}
export interface Bottleneck {
  path_days: number;
  state: string;
  [k: string]: unknown;
}
/**
 * The forecast scored on the latest fifth of the ended runs against a chain fitted on the others.
 */
export interface Calibration {
  calibrated: boolean | null;
  deciles: Decile[];
  fit: number;
  held_out: number;
  predictions: number;
  unscored: number;
  [k: string]: unknown;
}
/**
 * One decile of forecast chance of the goal on the held-out runs: its forecasts' mean against the share of
 * their runs that reached the goal, null when it holds none.
 */
export interface Decile {
  high: number;
  low: number;
  n: number;
  observed: number | null;
  predicted: number | null;
  runs: number;
  [k: string]: unknown;
}
export interface ChainState {
  expected_days: number;
  p_goal: number;
  [k: string]: unknown;
}
/**
 * One run still going: where it is, its loops so far, and from its state's row the chance of each terminal and
 * of the goal and its expected days to finish, with `n`, the times that row was seen leave. Null with no row.
 */
export interface Forecast {
  expected_days: number | null;
  loops: number;
  n: number;
  p: {
    [k: string]: number;
  } | null;
  p_goal: number | null;
  pooled: boolean;
  since: number;
  source: string;
  state: string;
  task: string;
  [k: string]: unknown;
}
export interface GateSummary {
  bypassable: boolean;
  bypassed: number;
  crossed: number;
  gate: string;
  mandatory: number;
  runs: number;
  witness: GateWitness | null;
  [k: string]: unknown;
}
export interface GateWitness {
  path: string[];
  task: string;
  [k: string]: unknown;
}
/**
 * One back-edge across the runs that took it, summed from the runs' own figures.
 */
export interface LevelLoop {
  days: number;
  from: string;
  runs: number;
  to: string;
  trips: number;
  [k: string]: unknown;
}
export interface Norm {
  count: number;
  path: string[];
  [k: string]: unknown;
}
export interface Outlier {
  distance: number;
  path: string[];
  source: string;
  task: string;
  [k: string]: unknown;
}
export interface TrajectoryRun {
  back_edges: number;
  gates: RunGate[];
  loops: RunLoop[];
  path: string[];
  reached_goal: boolean;
  sccs: number;
  source: string;
  task: string;
  [k: string]: unknown;
}
export interface RunGate {
  crossed: boolean;
  dominators: string[];
  gate: string;
  mandatory: boolean;
  post_dominators: string[];
  witness: string[] | null;
  [k: string]: unknown;
}
/**
 * One back-edge a run took: its trips and the days they took, from the target's previous visit to each return.
 */
export interface RunLoop {
  days: number;
  from: string;
  to: string;
  trips: number;
  [k: string]: unknown;
}
export interface Variant {
  count: number;
  path: string[];
  share: number;
  [k: string]: unknown;
}
/**
 * `GET /api/views/<id>`: the one GraphQL document a view stores in `starpulse.toml`.
 */
export interface ViewShown {
  name: string;
  query: string;
  [k: string]: unknown;
}
