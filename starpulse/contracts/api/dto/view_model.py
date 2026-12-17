"""The body of `GET /api/views/{key}/model`: what one View draws, already grouped, ordered and counted. Columns come in lane order,
their stacks and Cards in display order (the newest milestone first, none last), a Card holding the drawn fields of a
`TaskSummary` with an empty one left out, `off` holds the listed Tasks no column draws,
`rows` the rows of the machines a Card's status line reads, and a stream `from` `position` carries each later change.
The Jobs View model holds a row for each job and the two panes that name them in order; the change of its stream is the
whole model again. The Clusters View model holds the open tasks that link to one another as sectors of nested cells."""

from typing import Literal

from pydantic import AwareDatetime, Field, JsonValue

from starpulse.contracts.adapters import Pool, Rerun, RunStatus
from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.cue import Cue
from starpulse.contracts.api.dto.dag import DagBody, Domain
from starpulse.contracts.api.dto.snapshot import Roles
from starpulse.contracts.api.dto.task_graph import (
    BoardLevel,
    BoardPoint,
    BoardSunLine,
    GraphMachine,
    MachineTask,
    MilestoneCount,
    SettledTask,
)


class MilestoneStack(_Api):
    milestone: str | None
    cards: list[JsonValue]


class Column(_Api):
    state: str
    label: str
    count: int
    stacks: list[MilestoneStack]


class _Model(_Api):
    taskPrefix: str
    roles: Roles
    machines: list[GraphMachine]
    settled: list[SettledTask]
    milestoneDone: list[MilestoneCount]
    archivedToday: int


class WaitingStack(_Api):
    """Waiting tasks of one milestone folded under their first blocker: `top` waits on nothing else Waiting there,
    `members` (the top first) are in unblock order, `links` each member's Waiting dependencies in the milestone."""

    top: str
    members: list[str]
    links: dict[str, list[str]]


class Holder(_Api):
    """A task at the bottom of the Waiting chains and how many Waiting tasks it holds."""

    id: str
    holds: int


class OutlineRow(_Api):
    milestone: str
    done: int
    total: int


class ValueCount(_Api):
    value: str
    count: int


class LabelCount(_Api):
    label: str
    count: int


class FilterOptions(_Api):
    """What the filter menus offer, counted over the Cards the columns draw."""

    assignees: list[ValueCount]
    milestones: list[ValueCount]
    labels: list[LabelCount]


class KanbanDerived(_Api):
    """What the page once worked out from the Cards it held: the Kanban's derived values, which every Task change sends
    again whole. `holds` is each task's count of Waiting tasks held, `cross` each Waiting task's Waiting dependencies in
    other milestones."""

    stacks: list[WaitingStack]
    holds: dict[str, int]
    holders: list[Holder]
    outline: list[OutlineRow]
    options: FilterOptions
    cross: dict[str, list[str]]


class KanbanModel(_Model, KanbanDerived):
    columns: list[Column]
    off: list[JsonValue]
    rows: list[MachineTask]


class ReviewSun(_Api):
    x: float
    y: float
    r: float = Field(..., description="The sun's radius, in sky units.")
    lines: list[BoardSunLine] = Field(..., description="The name, then the count, whose text is the page's.")


class ReviewLine(_Api):
    """One way a task enters Review or leaves it, drawn from its dock on the sun to the edge of the canvas at height `y`."""

    state: str = Field(..., description="The Board state at the line's other end.")
    label: str
    events: list[str] = Field(..., description="The Board events the line carries.")
    into: bool = Field(..., description="True for the way in, false for a way out.")
    side: Literal[-1, 1] = Field(..., description="The side of the sky it reaches: -1 left, 1 right.")
    dock: BoardPoint
    y: float = Field(..., description="The height, in sky units, where it meets the edge of the canvas.")
    bend: float = Field(..., description="The curve's bend, as a share of the line's length, to the left of its way.")


class ReviewLevel(_Api):
    """The Review level on a reference sky: its sun, and its lines, the way in first, then the ways out in the order they draw. A Review task is a still dot round the sun, listed by the page from its tasks."""

    state: str = Field(..., description="The Review state's id.")
    width: float
    height: float
    sun: ReviewSun
    lines: list[ReviewLine]


class ProgressBranch(_Api):
    """A side machine's stations, in a row off the sun of the phase it runs beside."""

    machine: str
    phase: str
    stations: list[BoardPoint] = Field(
        ..., description="One for each state of the machine, in the order of its states."
    )


class ProgressEdge(_Api):
    """A Board state that enters the working state (`entry`, joined to the first phase) or is left for (`exit`, joined to the last), as a path to the pane's edge."""

    side: Literal["entry", "exit"]
    state: str = Field(..., description="The Board state's id.")
    name: str
    phase: str
    bends: list[BoardPoint] = Field(
        ...,
        description="The path's bends: from the pane's edge to the sun for an entry, from the sun to the edge for an exit.",
    )


class ProgressLayout(BoardLevel):
    """The phases laid out as the Board's states are: `states` are the phase suns and `paths` the flow lines between them."""

    branches: list[ProgressBranch]
    edges: list[ProgressEdge]


class ProgressTask(_Api):
    id: str
    phase: str = Field(
        ..., description="The phase machine's state the Task is in; a Task in none it draws is in its first."
    )
    branch: str | None = Field(
        ..., description="The side machine the Task is in, none when it is in no unfinished one."
    )
    station: str | None = Field(..., description="The state of `branch` the Task stands at.")
    round: int | None = Field(
        ...,
        description="In qa, the count of the `ROUND_STARTED` events recorded for the Task, at least one; none out of qa.",
    )
    lenses: dict[str, Literal["queued", "running", "PASS", "CHANGES", "TIMED_OUT", "skipped"]] | None = Field(
        ..., description="In qa, each lens's state in the last round, by lens; none out of qa."
    )


class ProgressModel(_Api):
    """The In Progress level: empty when the Board declares no phase machine."""

    layout: list[ProgressLayout]
    lenses: list[str] = Field(..., description="The qa machine's lenses, in the order it awaits them.")
    tasks: list[ProgressTask]


class StarStep(_Api):
    """A Task's step: the deepest machine linked down from its Board state that the Task has a row in, and that row's
    state and time."""

    machine: str
    state: str
    at: AwareDatetime


class StarMove(_Api):
    """One step of a row in the last hour: a line of the Recent rail."""

    machine: str
    task: str
    event: str
    from_: str | None = Field(
        ..., alias="from", description="The state before, none when the hour holds no earlier step."
    )
    to: str
    at: AwareDatetime


class StarMapModel(_Model):
    layout: list[BoardLevel]
    review: ReviewLevel | None = Field(
        default=None, description="The Review level: none where the board has no Review state."
    )
    stars: list[JsonValue] = Field(
        ..., description="Every card, each with its `step` (a `StarStep`), null when it has none."
    )
    counts: dict[str, dict[str, dict[str, int]]] = Field(
        ...,
        description="How many rows sit at each state of each machine, under the Board state of each row's Task (empty for a "
        "run's row or a Task off the Board): Board state, then machine, then state.",
    )
    recent: list[StarMove] = Field(..., description="The last hour's steps of every row: the Recent rail's lines.")


class ProgressViewModel(_Api):
    """`GET /api/views/in-progress/model`: the Star Map's In Progress level, drawn beside the Star Map's own model and read when the level opens."""

    view: str
    template: str
    position: int
    model: ProgressModel


class ViewModel(_Api):
    view: str
    template: str
    position: int
    model: KanbanModel | StarMapModel


class RowsModel(_Api):
    rows: list[MachineTask]


class RowsViewModel(_Api):
    """`GET /api/views/star-map/machines/{machine}/model`, a machine level's rows, read when the level opens, and
    `GET /api/views/star-map/tasks/{task}/model`, one task's rows with their whole trails, read when it is hovered."""

    view: str
    template: str
    position: int
    model: RowsModel


class JobFacts(_Api):
    """What a job's row says about its schedule and its past week; a figure the server left out stays none, never zero."""

    schedule: str
    runs: int | None
    hours: float | None
    medianSeconds: float | None
    p95Seconds: float | None
    failureShare: float | None
    rerun: Rerun | None


class JobRun(_Api):
    """One run in a job's Runs list. A live run has no `endedAt`: it has run since `startedAt`."""

    key: str
    status: RunStatus
    line: str
    url: str
    live: bool
    startedAt: float | None
    endedAt: float | None


class JobRow(_Api):
    """One job as the Jobs view draws it. `phase` is `running` for a job with a run in flight, `queued`, `failed`,
    `idle` before any run and `ok`; `note` the line its row carries in place of its schedule; `steps` each step's
    status in the run the row shows; `startedAt` and `finishedAt` epoch seconds, 0 for a job that has not run; `group`
    the adapter instance that lists the job, the caption its pane opens its group with."""

    name: str
    domain: str
    process: str | None
    phase: Literal["running", "queued", "failed", "idle", "ok"]
    group: str
    note: str
    steps: dict[str, RunStatus]
    startedAt: float
    finishedAt: float
    step: str
    facts: JobFacts
    runs: list[JobRun]
    job: DagBody


class JobPanes(_Api):
    """The names of the jobs in each pane, in the order the pane draws them."""

    processing: list[str]
    idle: list[str]


class DomainCount(_Api):
    domain: str
    count: int


class RunHours(_Api):
    name: str
    hours: float


class JobsModel(_Api):
    rows: list[JobRow]
    panes: JobPanes
    domainCounts: list[DomainCount]
    runHours: list[RunHours]
    domains: list[Domain]
    cues: list[Cue]
    pools: list[Pool]
    error: str | None


class JobsChange(_Api):
    """One change of the jobs: the rows of the jobs it changed, whole, the pools and the scheduler's error as they now are,
    and the stream position it is at. A page holds the rest of the Jobs View model and folds these into it."""

    position: int
    rows: list[JobRow]
    pools: list[Pool]
    error: str | None


class JobsViewModel(_Api):
    view: str
    template: str
    position: int
    model: JobsModel


class ClusterBlocker(_Api):
    """One entry of a Biggest blockers ranking: a task and the tasks drawn under it."""

    id: str
    held: int


class ClusterPlace(_Api):
    """Where a drill draws one task: `polygon` its outline on the unit circle and `own` its own cell inside it when it
    holds others (None when it holds none), as `ClusterCell` has them on the board."""

    id: str
    polygon: list[tuple[float, float]]
    own: list[tuple[float, float]] | None


class ClusterCell(_Api):
    """One linked open task, drawn once under the blocker it waits on that holds the most. `count` is the tasks in its
    group, itself included; `held` those under it, `heldDirect` the ones drawn directly under it. `waitsOn` are its open
    blockers, `alternates` those among them it is not drawn under, `upstream` and `downstream` every task it waits on
    or that waits on it through any depth. `blockers` ranks the tasks of its group, empty for a task holding none. `polygon` is its
    outline on the unit circle, and `own` the task's own cell inside it when it holds others (None when it holds none, its
    `polygon` being its cell). `drill` is the task and every task under it laid out again on the whole circle, a group
    before the cells inside it, drawn when the operator drills into it (empty for a task holding none)."""

    id: str
    title: str
    state: str
    lane: str
    type: str
    milestone: str | None
    count: int
    held: int
    heldDirect: int
    waitsOn: list[str]
    drawnUnder: str | None
    alternates: list[str]
    upstream: list[str]
    downstream: list[str]
    blockers: list[ClusterBlocker]
    polygon: list[tuple[float, float]]
    own: list[tuple[float, float]] | None
    drill: list[ClusterPlace]
    children: list[ClusterCell]


class ClusterSector(_Api):
    """One connected group of linked open work: `id` its largest root, `name` the milestone most of it shares else that
    root, `count` its tasks, `incident` set when a root owns an incident a task is parked on, `polygon` its outline on the
    unit circle, `drill` its roots and every task under them laid out again on the whole circle, a group before the cells
    inside it."""

    id: str
    name: str
    count: int
    incident: bool
    blockers: list[ClusterBlocker]
    polygon: list[tuple[float, float]]
    drill: list[ClusterPlace]
    roots: list[ClusterCell]


class ClustersModel(_Api):
    """`open` the Board's open tasks, `linked` those drawn, `blockers` the Biggest blockers of the whole Board."""

    open: int
    linked: int
    blockers: list[ClusterBlocker]
    sectors: list[ClusterSector]


class ClustersViewModel(_Api):
    view: str
    template: str
    position: int
    model: ClustersModel
