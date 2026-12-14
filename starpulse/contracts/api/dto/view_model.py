"""The body of `GET /api/views/{key}/model`: what one View draws, already grouped, ordered and counted. Columns come in lane order,
their stacks and Cards in display order (the newest milestone first, none last), a Card holding the drawn fields of a
`TaskSummary` with an empty one left out, `off` holds the listed Tasks no column draws,
`rows` the rows of the machines a Card's status line reads, and a stream `from` `position` carries each later change.
The Jobs View model holds a row for each job and the two panes that name them in order; the change of its stream is the
whole model again."""

from typing import Literal

from pydantic import JsonValue

from starpulse.contracts.adapters import Pool, Rerun, RunStatus
from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.cue import Cue
from starpulse.contracts.api.dto.dag import DagBody, Domain
from starpulse.contracts.api.dto.snapshot import Roles
from starpulse.contracts.api.dto.task_graph import GraphMachine, MachineTask, MilestoneCount, SettledTask


class MilestoneStack(_Api):
    milestone: str | None
    cards: list[JsonValue]


class Column(_Api):
    state: str
    label: str
    count: int
    stacks: list[MilestoneStack]


class KanbanModel(_Api):
    taskPrefix: str
    roles: Roles
    machines: list[GraphMachine]
    columns: list[Column]
    off: list[JsonValue]
    settled: list[SettledTask]
    milestoneDone: list[MilestoneCount]
    archivedToday: int
    rows: list[MachineTask]


class ViewModel(_Api):
    view: str
    template: str
    shaper: Literal["group-by-state", "layout", "list", "raw"]
    position: int
    model: KanbanModel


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
    the caption its pane opens its group with."""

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


class JobsViewModel(_Api):
    view: str
    template: str
    shaper: Literal["group-by-state", "layout", "list", "raw"]
    position: int
    model: JobsModel
