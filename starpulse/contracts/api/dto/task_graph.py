"""The pydantic model of each type `POST /graphql` serves: the views build the schema from them, so a field is declared once, here.

A type an API response also draws is its DTO's; the rest are declared below, in the order they depend on each other.
"""

from typing import Any, Literal, NewType

from pydantic import Field

from starpulse.contracts.adapters import ActiveRun, RecentRun, Rerun, RuleBreak, RunStats, Step
from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.cue import Cue
from starpulse.contracts.api.dto.dag import DagBody, Domain, DomainDag, DomainProcess, Pool
from starpulse.contracts.api.dto.ledger import MergeStrip, StripBucket
from starpulse.contracts.api.dto.machine import HeldNext, Machine, MachineState
from starpulse.contracts.api.dto.scheduler import (
    QuietHours,
    SchedulerBlock,
    SchedulerCapacityLimits,
    SchedulerDimension,
    SchedulerGateRow,
    SchedulerHarnessSessions,
    SchedulerNext,
    SchedulerOperatorTask,
    SchedulerPause,
    SchedulerSession,
    SchedulerSessionCap,
)
from starpulse.contracts.api.dto.snapshot import Roles
from starpulse.contracts.api.dto.task import Awaiting, Frozen, TaskCriterion, TaskRun
from starpulse.contracts.api.dto.transitions import SpendPhase
from starpulse.contracts.harness import Harness, SessionId
from starpulse.contracts.task_rows import Checks, LinkRole, Mergeable, PullState

#: A GraphQL `ID`: a string the schema prints as `ID`, not `String`.
ID = NewType("ID", str)


class RequiredCheck(_Api):
    name: str
    result: str = Field(..., description="`pass`, `failing`, `pending` or `missing`.")


class UnresolvedThread(_Api):
    id: str
    author: str | None = Field(None, description="Null for a deleted account.")


class PullRequest(_Api):
    """A pull request the PR store holds, as of `fetchedAt`."""

    repo: str
    number: int
    state: PullState = Field(..., description="`OPEN`, `MERGED` or `CLOSED`.")
    isDraft: bool
    mergeable: Mergeable
    baseRefName: str
    headRefName: str | None = Field(None, description="Null for a record saved before the branch was kept.")
    headRefOid: str
    body: str
    checks: Checks = Field(..., description="`pass`, `failing`, `pending` or `none`.")
    requiredChecks: list[RequiredCheck]
    threads: int = Field(..., description="Open review threads.")
    unresolvedThreads: list[UnresolvedThread] | None = Field(
        None,
        description="Each open thread's id and its first comment's author, among the first 100 threads; null for a record saved before they were kept.",
    )
    mergedAt: str | None = None
    mergeSha: str | None = Field(None, description="The merge commit, null until merged.")
    updatedAt: str | None = Field(None, description="GitHub's last update of it, an ISO time.")
    fetchedAt: float = Field(..., description="Seconds since the epoch the store last read it.")
    files: list[str] | None = Field(
        None, description="The paths it changes, null for a record saved before they were kept."
    )


class GraphSessionActivity(_Api):
    """What a task's holder session is doing now."""

    state: str
    last_turn_at: str | None = None


class LaneStep(_Api):
    """One lane change of a task."""

    at: float = Field(..., description="Seconds since the epoch.")
    from_: str | None = Field(None, alias="from", description="The lane it left, null for the task's first.")
    to: str
    by: str | None = Field(
        None, description="The actor that made the change, null on a change recorded before actors were kept."
    )


class Creation(_Api):
    """Who created a task, and when."""

    at: float = Field(..., description="Seconds since the epoch.")
    by: str = Field(..., description="The session `created_by` names, else the actor that made the task.")


class GraphMachineEvent(_Api):
    """One machine event of a task, with the states it moved the task between."""

    at: float
    machine: str
    event: str
    from_: str = Field(..., alias="from")
    to: str


class MachineStep(_Api):
    """One event of a task on a lifecycle machine, with the state it left the task in."""

    at: float
    event: str
    state: str


class MachinePath(_Api):
    """A task's path on one machine, and how many steps it has taken."""

    path: list[MachineStep]
    steps: int


class ActorVerdict(_Api):
    """What a guard says to one actor about a move."""

    actor: str
    allowed: bool
    reason: str
    skill: str
    warnings: list[RuleBreak]


class GraphMove(_Api):
    """The verdict on moving a task to one column: allowed, or guarded by a declared rule."""

    to: str = Field(..., description="The column's state id.")
    allowed: bool
    reason: str
    skill: str
    writers: list[str] = Field(
        ...,
        description="The actors the machine declares for the event behind the move; empty when any actor may make it.",
    )
    actors: list[ActorVerdict] = Field(
        ...,
        description="The verdict for an actor a guard treats apart from the rest; any other actor meets the move's own.",
    )
    warnings: list[RuleBreak]


class StaySpend(_Api):
    """What the Model steps of one model and effort pair spent during a Stay."""

    model: str
    effort: str | None = Field(None, description="Null when the harness recorded none.")
    steps: int = Field(..., description="Model steps.")
    input: int
    output: int
    cacheRead: int
    cacheWrite: int
    compactions: int = Field(..., description="Compactions of a session billed to the task during the Stay.")
    wte: float


class Stay(_Api):
    """One state a task held on a machine, with its length and the spend recorded while the task held it."""

    machine: str
    state: str
    enteredAt: float = Field(..., description="Seconds since the epoch the task entered the state.")
    seconds: float = Field(..., description="How long the task held the state.")
    reconstructed: bool = Field(
        ..., description="Written by the one-time conversion of history from before Stays were kept."
    )
    spend: list[StaySpend] | None = Field(
        None,
        description="One per model and effort pair: empty for a Stay no session spent in, null when its spend is unknown, never zero.",
    )


class Worked(_Api):
    """A task's closed stays in the working lane; the stay it is in now, if any, is not among them."""

    seconds: float = Field(..., description="Their total length in seconds.")
    stays: int = Field(..., description="How many there are.")


class TaskSession(_Api):
    """One session pinned to a task."""

    harness: Harness = Field(
        ..., description="The board's harness, the one every session runs in: a pin records none of its own."
    )
    session: SessionId
    pinned_at: float = Field(..., description="When the session was first pinned to the task, epoch seconds.")


class TaskSkill(_Api):
    """The skill a held task is in: its machine's states in order, the state it holds and the edge its machine hands to next."""

    name: str = Field(..., description="The skill machine's name.")
    states: list[str] = Field(..., description="The machine's state ids, in the order it declares them.")
    current: str | None = Field(None, description="The state the task holds, null when it holds none.")
    next: HeldNext | None = Field(
        None, description="The edge a finished skill hands to; null when the machine declares none."
    )


class Ref(_Api):
    """A reference to another board item: stored by `id`, its `key` filled in on read."""

    id: ID = Field(..., description="The item's UUID, its key for an item never stamped with one.")
    key: str


class Dependency(_Api):
    """One thing a task waits on."""

    kind: Literal["TASK", "INCIDENT", "OPERATOR"]
    task: Ref | None = Field(
        None, description="The task waited on, when `kind` is `TASK` or `INCIDENT`: an incident's owner."
    )
    criterion: int | None = Field(
        None,
        description="The one acceptance criterion of `task` waited on, such as 2 for `TASK-5#2`; null for the whole task.",
    )
    question: str | None = Field(None, description="The question asked, when `kind` is `OPERATOR`.")
    source: str | None = Field(
        None, description="The incident's source, such as `incident.ci.wedged`, when `kind` is `INCIDENT`."
    )


class Incident(_Api):
    """The incident a task owns, as the board stores it."""

    source: str = Field(..., description="The incident's source, such as `incident.ci.wedged`.")
    openedAt: float | None = Field(
        None, description="Seconds since the epoch it opened; null on a record kept before the time was."
    )
    finders: list[str] = Field(..., description="The sessions that opened or joined it.")
    kinds: list[str] = Field(..., description="The task kinds its scope reaches.")
    areas: list[str] = Field(..., description="The areas its scope reaches, none for every area.")
    failingPull: bool = Field(..., description="It holds only tasks whose pull request checks fail.")
    fixPulls: list[str] = Field(..., description="The pages of the pull requests the owner delivers its fix through.")
    parked: list[Ref] = Field(..., description="Every task it parked, oldest first, released ones included.")


class TaskMachineState(_Api):
    """Where a task stands now on one machine."""

    machine: str
    state: str
    since: float = Field(..., description="Seconds since the epoch the task entered `state`.")


class TaskLink(_Api):
    """One link a task holds, as stored."""

    role: LinkRole = Field(..., description="What the link says of what it names: `delivers`, `cites` or `holds`.")
    ref: str = Field(..., description="What the link names, as stored (`change:github:acme/widgets:7`).")
    requestedBy: str = Field(..., description="Who asked for the link.")
    at: float = Field(..., description="Seconds since the epoch the link was written.")


class TrailStep(_Api):
    """One step of a machine task's trail: the state it entered, the event that moved it and when."""

    state: str
    event: str
    at: float
    id: str | None = None


class MachineTask(_Api):
    """One task of a machine other than the board, as the stored body draws it under `machine`."""

    machine: str
    id: ID
    title: str
    model: str
    task: str | None = Field(None, description="The board task it is tied to, null when none.")
    state: str
    steps: int
    active: float
    trail: list[TrailStep]


class SpendSplit(_Api):
    """One member split out of a batch umbrella, whose spend up to the split stays billed to the umbrella."""

    umbrella: ID = Field(..., description="The batch umbrella that was billed.")
    member: str = Field(..., description="The key the member had in the umbrella, such as `M1`.")
    task: ID = Field(..., description="The task the member became.")


class GraphTask(_Api):
    """One open task as a card draws it."""

    id: ID = Field(
        ...,
        description="The task's current key, such as `TASK-12`, the name a card draws; select `uuid` for the identity a rename never changes.",
    )
    uuid: ID = Field(..., description="The task's immutable UUID, its key until the task is stamped.")
    key: str = Field(
        ...,
        description="The task's current handle, the same as `id`; `uuid`, this key and any of `aliases` name the task in `task(id:)`.",
    )
    aliases: list[str] = Field(..., description="Every key the task held before this one.")
    title: str
    state: str = Field(..., description="The state the task is in, lower-cased, spaces as `_`.")
    model: str | None = Field(
        None, description="The class of model the task's sessions run on; null when it names none."
    )
    effort: str | None = Field(None, description="The effort the task's sessions run at; null when it names none.")
    profile: str | None = Field(
        None,
        description="The one string `model` and `effort` make, for a reader that parses it; null with no model.",
    )
    impact: str
    urgency: str
    tier: str
    source: str = Field(
        ..., description="Where the task came from: the `source` its creation recorded, empty for none."
    )
    assignee: str | None = None
    labels: list[str]
    milestone: Ref | None = Field(None, description="The milestone the task is filed under; null for none.")
    type: str
    kind: str | None = Field(None, description="The task's kind field (`execute`, `decide`), null when it has none.")
    size: int | None = Field(None, description="The task's size field in points, null when it has none.")
    mode: str | None = Field(
        None, description="The task's mode field, `attended` or `unattended`; null when it has none."
    )
    dependencies: list[Dependency] = Field(
        ...,
        description="What the task waits on, in the order its record names them; an incident's park stays, last, after "
        "its owner's archive removed the dependency.",
    )
    incident: Incident | None = Field(
        None, description="The incident the task owns, null for none. It reaches an archived task as `record` does."
    )
    workable: bool
    created: float = Field(..., description="Seconds since the epoch the task was made.")
    entered: float = Field(
        ..., description="Seconds since the epoch the task entered its state: an archived task's last one."
    )
    description: str
    prs: list[PullRequest] = Field(..., description="The pull requests the task cites, as the PR store holds them.")
    links: list[TaskLink] = Field(
        ..., description="Each link the task holds, whatever its role, oldest first, as the link table stores it."
    )
    worked: Worked = Field(
        ...,
        description="The task's closed stays in the working lane, from its stored lane changes; add the time since "
        "`entered` while it is in that lane.",
    )
    previousLane: str | None = Field(
        None,
        description="The lane the task held before its last lane change, as `state` spells it; null for a task that never changed lane.",
    )
    lanePath: list[LaneStep] = Field(
        ..., description="The task's lane changes, oldest first; none for a task the history has never seen."
    )
    machinePath: MachinePath = Field(
        ..., description="The task's path on a machine the page draws, an error for any other."
    )
    machineTasks: list[MachineTask] = Field(
        ...,
        description="The task's rows on every machine the page draws but the board, as `TaskPage.machineTasks` lists them: the drawer reads them on open, so a view's first load need not.",
    )
    creation: Creation | None = Field(
        ..., description="The task's creation as its History records it; null for a task whose History records none."
    )
    planRevisions: int = Field(..., description="How many times the task's plan was rewritten after work began.")
    machineStates: list[TaskMachineState] = Field(
        ...,
        description="Where the task stands now: its lane on `board`, then each machine it took an event on, in the order it first did.",
    )
    events: list[GraphMachineEvent] = Field(
        ..., description="The task's events on every machine since the epoch second `since`, oldest first."
    )
    stays: list[Stay] = Field(
        ...,
        description="Each state the task has left on `machine`, or on every machine when null, oldest first; the state it holds is not one yet.",
    )
    moves: list[GraphMove] = Field(
        ..., description="The verdict on each column the task may move to, judged by the board's guards now."
    )
    spend: list[SpendPhase] | None = Field(
        None,
        description="The task's tokens by phase over the last week, none for a task that spent nothing in it; null, with an error, when\nthe telemetry cannot be read.",
    )
    phase: str | None = Field(
        None,
        description="An In Progress task's phase: the state of the submachine link it is held in, null for a task in no working lane or held by none.",
    )
    substate: str | None = Field(
        None, description="The state the task holds in the skill machine its phase opens, null when no skill holds it."
    )
    skill: TaskSkill | None = Field(None, description="The skill the task is in, null when none holds it.")
    sessionActivity: GraphSessionActivity | None = Field(
        None, description="What the holder's session is doing, for a held working task; null for any other."
    )
    awaiting: Awaiting | None = Field(
        None, description="What the task actor awaits for the task (checks, a record, a machine); null when nothing."
    )
    waitingForRoom: bool | None = Field(
        None, description="The task actor holds the task's start or resume until there is room for its session."
    )
    frozen: Frozen | None = Field(None, description="Who froze the task, when and why; null for a task no one froze.")
    resumeHeld: bool = Field(
        ...,
        description="The task's holder is gone and the task actor holds its resume: a session started over it would race the actor.",
    )
    replyOwed: str | None = Field(
        None, description="The reply a send-back hold still waits on from the task's holder; null when none holds it."
    )
    updatedAt: float = Field(..., description="Seconds since the epoch of the task's last write of any kind.")
    startCriteria: list[dict[str, Any]] = Field(
        ..., description="The events a Waiting task waits on, or an operator answer; empty for none."
    )
    ask: dict[str, Any] | None = Field(
        None,
        description="What a park for the operator asks: what happened, the blocker, the options and the question; null until a park asks.",
    )
    follows: str = Field(..., description="The key of the finished task this one follows up; empty when none.")
    released: dict[str, Any] | None = Field(
        None,
        description="The claim-TTL release the task's claim ended in: when, the session, its last renewal and the TTL; null when none ended it.",
    )
    criteria: list[TaskCriterion] = Field(..., description="The acceptance criteria, in order.")
    pauseReason: str = Field(
        ...,
        description="Why the task waits on a person: the first line of its `## Needs attention` section; empty in any other lane.",
    )
    readable: str = Field(
        ...,
        description="What the board's `readable` rules find broken in the description; empty when it reads well or the task is done.",
    )
    record: dict[str, Any] = Field(
        ...,
        description="Every field the task's file holds, as the board stores it, with the pull requests it cites as `pulls`: the base an\nedit names. A query selecting only `id`, `record`, `archived`, `entered` and `finishedDependencies` reaches an archived task too.",
    )
    archived: bool = Field(
        ...,
        description="The task holds the final Archived state, off the board's lanes. A Done task that was archived keeps Done, so it is not archived here.",
    )
    finishedDependencies: list[ID] = Field(
        ...,
        description="The `dependencies` of `record` a dependency no longer waits on: each task archived or Done of any age, as `finished` answers.",
    )
    runs: list[TaskRun] = Field(..., description="The scheduler runs that name the task, each once, newest first.")
    sessions: list[TaskSession] = Field(
        ..., description="The sessions pinned to the task, each once, in the order they were first pinned."
    )
    spendSplits: list[SpendSplit] = Field(
        ...,
        description="The members split out of this batch umbrella, and the split this task came from: the umbrella's "
        "`spend` still holds their work from before the split.",
    )


class SettledTask(_Api):
    """One finished task of the last day, as the stored board body's `settled` map holds it. `state` is `completed` or the other settled state, `at` when it settled and `created` when it was made (null when the read model does not hold it)."""

    id: ID
    state: str
    at: float | None = None
    created: float | None = None
    title: str
    model: str
    effort: str = ""
    profile: str | None = None
    milestone: str
    labels: list[str]


class MilestoneCount(_Api):
    """One milestone's count of tasks completed in the last day."""

    milestone: str
    done: int


class TaskPage(_Api):
    """A page of the tasks a read found, how many it found, and the stream position it was read at: a `tasks` subscription from it carries each change after the read. `settled`, `milestoneDone`, `archivedToday` and `machineTasks` hold the whole board, never narrowed by the filter; `machineTasks(only:)` keeps one machine's, and `part` of `parts` one share of the tasks."""

    position: int
    items: list[GraphTask]
    total: int = Field(
        ...,
        description="Every task the filter keeps, whatever page `offset` and `limit` cut from them.",
    )
    settled: list[SettledTask] = Field(
        ..., description="The finished window: each task settled or created in the last 24 hours."
    )
    milestoneDone: list[MilestoneCount] = Field(
        ...,
        description="Each milestone's completed count: its settled tasks plus the completed ones older than the window.",
    )
    archivedToday: int = Field(..., description="The tasks archived since local midnight.")
    machineTasks: list[MachineTask] = Field(
        ...,
        description="The tasks of every machine but the board; `only` keeps that machine's, and `part` (from 0) of `parts` keeps that share of the tasks, so the parts together hold each row once.",
    )


class TaskChange(_Api):
    """One task that changed: `task` is its card now, null when the board no longer holds it. `machine` names the machine it moved on (`board` for a board task); `settled` is its settled entry when it is one, and `machineTask` the machine task a move on another machine left."""

    id: ID
    machine: str
    task: GraphTask | None = None
    settled: SettledTask | None = None
    machineTask: MachineTask | None = None


class OccurrencePull(_Api):
    """The pull request a merge came from."""

    repo: str
    number: int
    url: str


class Occurrence(_Api):
    """One occurrence of a ledger's event: the merge (or event) and what each workflow did with it."""

    key: str
    at: float
    tasks: list[str]
    sha: str | None = None
    pr: OccurrencePull | None = None
    child: bool = Field(
        ...,
        description="The merge is in a repository the parent pins: `appliedBy` is the parent merge whose pin bump applied it, null until one has.",
    )
    appliedBy: str | None = None
    applies: list[str] | None = None
    runs: dict[str, Any]
    fails: dict[str, Any]
    pinned: bool


class OccurrencePage(_Api):
    """A page of a ledger's occurrences, newest first, whether older ones remain inside the 24-hour window, and how many the window holds."""

    rows: list[Occurrence]
    more: bool
    total: int
    mergeStrip: MergeStrip | None = Field(
        None, description="The merge ledger's 24-hour strip, counted over every row; null on any other event."
    )
    mergePins: list[Occurrence] = Field(
        ...,
        description="The pinned merge rows of the last day that the newest page leaves out; empty on any other event.",
    )


class OccurrenceChange(_Api):
    """One `occurrences` event: the newest page when `head` (the first event of a connection), then only the rows that changed."""

    head: bool
    rows: list[Occurrence]
    more: bool
    mergeStrip: MergeStrip | None = Field(
        None, description="The merge ledger's strip, sent whole with each change; null on any other event."
    )
    mergePins: list[Occurrence] = Field(
        ..., description="The merge ledger's pins, sent whole with each change; empty on any other event."
    )


class JobChange(_Api):
    """The jobs after one change: every job now, each as `GET /api/jobs` lists it, and the error a runs instance reported."""

    jobs: list[DagBody]
    error: str | None = None
    domains: list[Domain]
    cues: list[Cue]
    pools: list[Pool]


class GraphSchedulerHarnessSessions(SchedulerHarnessSessions):
    """One harness's sessions in flight against its own session cap."""

    harness: Harness


class SchedulerChange(_Api):
    """The scheduler's status after one change, as `GET /api/admin` serves it: whether it admits tasks and the capacity strip's readings.
    A field a server without a dispatch loop does not serve is null."""

    enabled: bool
    harness: Harness
    quietHours: QuietHours | None = None
    sessionCap: SchedulerSessionCap | None = None
    capacityLimits: SchedulerCapacityLimits | None = None
    fullAccounts: bool = False
    sampledAt: float | None = Field(
        None, description="Seconds since the epoch of the last sample, null before the first."
    )
    dimensions: list[SchedulerDimension]
    inFlight: list[SchedulerSession] | None = None
    next: SchedulerNext | None = None
    pauses: list[SchedulerPause] | None = None
    sessionsByHarness: list[GraphSchedulerHarnessSessions] | None = None
    blockedBy: list[SchedulerBlock] | None = None
    gateHistory: list[SchedulerGateRow] | None = None
    needsOperator: list[SchedulerOperatorTask] | None = None


class SchedulerRead(_Api):
    """The scheduler's status and the stream position it was read at."""

    position: int
    status: SchedulerChange


class GraphMachine(Machine):
    """A machine the page draws: its states, transitions and the machines that open under it. `name` is the machine's key; the rest match the REST `Machine`."""

    name: str


class BoardPoint(_Api):
    x: float
    y: float


class BoardSunLine(_Api):
    text: str
    size: float = Field(..., description="The line's text size, in sky units.")
    y: float = Field(..., description="The line's centre, as an offset from the sun's centre.")
    sub: bool = Field(..., description="True for the task count's line, false for a name's.")


class BoardPlace(_Api):
    id: str = Field(..., description="The Board state's id.")
    x: float
    y: float
    r: float = Field(..., description="The sun's radius, in sky units.")
    R: float = Field(..., description="The state's footprint radius, in sky units.")
    lines: list[BoardSunLine] = Field(..., description="The state's name broken into lines, then its count's.")


class BoardRoute(_Api):
    source: str
    target: str
    bends: list[BoardPoint] = Field(..., description="The Board path's bends from its source's edge to its target's.")


class BoardLevel(_Api):
    """The Board laid out in `lines` lines of states."""

    lines: int
    shape: float = Field(..., description="The canvas shape this layout was made for: its width over its height.")
    width: float = Field(..., description="The sky's width, in sky units.")
    height: float = Field(..., description="The sky's height, in sky units.")
    zoom: float = Field(..., description="The zoom this line count holds down to.")
    states: list[BoardPlace]
    paths: list[BoardRoute]


class GraphBoard(_Api):
    """What the board, task show and snapshot views draw beside the tasks: the board's columns and roles, every machine and every job."""

    columns: list[MachineState] = Field(
        ..., description="The board machine's states, in the order its columns are drawn."
    )
    roles: Roles
    taskPrefix: str = Field(
        ..., description="The prefix of the board's task keys (`CAP` in `CAP-12`), as its `task_prefix` sets it."
    )
    machines: list[GraphMachine] = Field(
        ..., description="Every machine the page draws, the board's first; `only` keeps the one of that name."
    )
    dags: list[DagBody] = Field(..., description="Every runs workflow, as `GET /api/jobs` lists it.")
    error: str | None = Field(None, description="The error a runs instance reported, null when none.")
    layout: list[BoardLevel] = Field(
        ..., description="The Board laid out for each line count; empty until the server computes it."
    )


class HealthComponent(_Api):
    name: str
    ready: bool
    detail: str


class Health(_Api):
    """What a page reads of the server: whether it can serve the board, which build it runs, whether it announced a restart."""

    components: list[HealthComponent] = Field(
        ..., description="Each readiness component, as `GET /api/health` reports it."
    )
    build: str | None = Field(None, description="The build id the server runs, or null when it names none.")
    restarting: bool = Field(
        ..., description="True once the server announced it is restarting: the stream ends soon after."
    )
    at: float = Field(..., description="The server's clock, in epoch seconds, when this event was made.")


#: The GraphQL type each model draws where it is not named for the model.
TYPE_NAMES: dict[type[_Api], str] = {
    ActiveRun: "JobActiveRun",
    Cue: "JobCue",
    DagBody: "Job",
    Domain: "JobDomain",
    DomainDag: "JobDagName",
    DomainProcess: "JobProcess",
    GraphBoard: "Board",
    GraphMachine: "Machine",
    GraphMachineEvent: "MachineEvent",
    GraphMove: "Move",
    GraphSchedulerHarnessSessions: "SchedulerHarnessSessions",
    GraphSessionActivity: "SessionActivity",
    GraphTask: "Task",
    Pool: "JobPool",
    QuietHours: "SchedulerQuietHours",
    RecentRun: "JobRecentRun",
    Rerun: "JobRerun",
    Roles: "StateRoles",
    RunStats: "JobStats",
    Step: "JobStep",
    StripBucket: "MergeBucket",
    TaskCriterion: "Criterion",
}
