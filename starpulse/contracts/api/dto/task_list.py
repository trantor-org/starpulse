"""The bodies of `GET /api/tasks`: a page of Tasks in the fixed Summary shape, or with `limit=0` only their count, and
each change its event stream sends."""

from pydantic import AwareDatetime, Field, JsonValue

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.task import Awaiting, Frozen
from starpulse.contracts.api.dto.task_graph import Dependency, PullRequestCard, StateTime


class SummaryDependency(Dependency):
    """One thing a task waits on, and whether it has finished."""

    done: bool = Field(False, description="Whether the task waited on is finished: done or archived.")


class TaskSummaryRel(_Api):
    """What a Task in the Summary shape links to, keyed by relation."""

    pull_requests: list[PullRequestCard]


class TaskFields(_Api):
    """What a Task answers in every shape, but its `rel`, which each shape types as far as it serves it."""

    id: str = Field(..., description="The Task's key, such as `TASK-12`.")
    uuid: str = Field(..., description="The identity a rename never changes.")
    key: str
    title: str
    state: str = Field(..., description="The lane, lower-cased, spaces as `_`.")
    previousLane: str | None
    assignee: str = Field(..., description="The session holding the Task, empty for none.")
    milestone: str | None
    tier: str
    type: str
    size: int | None
    follows: str | None = Field(..., description="The Task this one follows, null for none.")
    source: str
    model: str | None
    effort: str | None
    labels: list[str]
    dependencies: list[SummaryDependency]
    created: AwareDatetime
    entered: AwareDatetime = Field(..., description="When the Task entered its lane.")
    updatedAt: AwareDatetime
    workable: bool
    awaiting: Awaiting | None
    blockedReason: str | None = Field(
        ..., description="Why the Task's move is refused, held or flagged; null when nothing is."
    )
    frozen: Frozen | None
    startCriteria: list[JsonValue]
    pauseReason: str
    stateTime: StateTime = Field(..., description="The closed stays in the lane the Task is in now.")
    completeTime: AwareDatetime | None = Field(..., description="When the Task reached a done lane, null for none.")
    archiveTime: AwareDatetime | None = Field(..., description="When the Task was archived, null for none.")


class TaskSummary(TaskFields):
    """A Task as a list answers it: what the Board writes of it. It holds no record, history or other context's data."""

    rel: TaskSummaryRel
    timeBudget: float | None = Field(
        ...,
        description="Seconds a Task of its kind and size is meant to take in the working lane, null when the board sets none.",
    )


class TaskSummaryPage(_Api):
    """A page of the Tasks a filter keeps, in id order (the archived alone: newest first)."""

    items: list[TaskSummary]
    next: str | None = Field(..., description="The `cursor` of the following page, null on the last.")
    position: int = Field(
        ..., description="The stream position the page was read at: a stream `from` it carries each later change."
    )


class TaskEvent(_Api):
    """The machine event that moved a Task."""

    task: str
    machine: str
    event: str
    from_: str = Field(..., alias="from")
    to: str
    at: AwareDatetime
    id: str | None = None


class TaskChange(_Api):
    """One change to a Task on the Tasks stream."""

    position: int = Field(..., description="The stream position of the change: `from` it resumes after this one.")
    id: str = Field(..., description="The Task's key.")
    event: TaskEvent | None = Field(..., description="The machine event that moved the Task, null when none did.")
    card: TaskSummary | None = Field(
        ...,
        description="The Task as the list draws it now; null when `event` is set, or when the Task left the list.",
    )


class TaskCount(_Api):
    """`limit=0`: how many Tasks the filter keeps."""

    total: int
