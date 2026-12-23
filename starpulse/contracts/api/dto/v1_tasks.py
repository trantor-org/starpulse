# A subclass narrows `rel` to its view's shape.
# ty: ignore[incompatible-mutable-override]
"""The Task as `/api/v1` answers it: `BASIC`, what a list draws, and `FULL`, which adds everything the Task owns. A
record's UUID is `id` beside its `key`, a reference is that of the linked record, and a time ends in `On`."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, ConfigDict, Field, JsonValue
from pydantic.alias_generators import to_camel

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.api.dto.pages import TaskRow
from starpulse.contracts.api.dto.task import Awaiting, Frozen
from starpulse.contracts.api.dto.task_detail import NumberedCriterion
from starpulse.contracts.api.dto.task_graph import PullRequestCard, StateTime
from starpulse.contracts.api.dto.transitions import SpendPhase
from starpulse.contracts.harness import Harness, HolderId, SessionId

View = Literal["BASIC", "FULL"]


class DependencyV1(_Api):
    """One thing a task waits on, and whether it has finished."""

    kind: Literal["TASK", "INCIDENT", "OPERATOR"]
    taskId: UUID | None = None
    criterion: int | None = Field(None, description="The one acceptance criterion waited on; null for the whole task.")
    question: str | None = None
    source: str | None = None
    done: bool = False


class TaskSummaryRelV1(_Api):
    """What a `BASIC` Task links to."""

    pullRequests: list[PullRequestCard]


class TaskSummaryV1(_Api):
    """The `BASIC` view of a Task."""

    id: UUID = Field(..., description="The identity a rename never changes.")
    key: str
    title: str
    state: str = Field(..., description="The lane, lower-cased, spaces as `_`.")
    previousLane: str | None
    assignee: str = Field(..., description="The session holding the Task, empty for none.")
    milestoneId: UUID | None
    tier: str
    type: str
    size: int | None
    followsId: UUID | None
    source: str
    model: str | None
    effort: str | None
    labels: list[str]
    dependencies: list[DependencyV1]
    createdOn: AwareDatetime
    enteredOn: AwareDatetime = Field(..., description="When the Task entered its lane.")
    updatedOn: AwareDatetime
    workable: bool
    awaiting: Awaiting | None
    frozen: Frozen | None
    startCriteria: list[JsonValue]
    pauseReason: str
    stateTime: StateTime = Field(..., description="The closed stays in the lane the Task is in now.")
    completedOn: AwareDatetime | None
    archivedOn: AwareDatetime | None
    rel: TaskSummaryRelV1


class TaskCommentV1(_Api):
    """One comment on a Task."""

    n: int
    at: AwareDatetime
    actor: str
    text: str


class SessionLinkV1(_Api):
    """A harness session bound to a Task."""

    session: SessionId
    harness: Harness
    boundOn: AwareDatetime | None = Field(..., description="Null for a binding that kept no time.")
    replaces: HolderId | None


class IncidentV1(_Api):
    """The incident a task owns."""

    source: str
    openedOn: AwareDatetime | None = None
    finders: list[str]
    topic: str
    failingPull: bool
    fixPulls: list[str]
    parkedIds: list[UUID]


class TaskOwnedRelV1(_Api):
    """What the `FULL` view links to beside the `BASIC` links."""

    sessions: list[SessionLinkV1]
    incident: IncidentV1 | None


class TaskOwnedV1(_Api):
    """What the `FULL` view adds to the `BASIC` one."""

    impact: str
    urgency: str
    kind: str | None
    description: str
    notes: str
    plan: str
    finalSummary: str
    comments: list[TaskCommentV1] = Field(..., description="Oldest first.")
    references: list[str]
    documentation: list[str]
    criteria: list[NumberedCriterion]
    definitionOfDone: list[NumberedCriterion]
    stateTimes: dict[str, StateTime] = Field(..., description="By lane, the closed stays the Task made there.")
    planRevisions: int
    rel: TaskOwnedRelV1


class TaskDetailRelV1(TaskSummaryRelV1, TaskOwnedRelV1):
    """What a `FULL` Task links to."""


class TaskDetailV1(TaskSummaryV1, TaskOwnedV1):
    """The `FULL` view of a Task."""

    rel: TaskDetailRelV1


class TasksV1(_Api):
    """One page of the Tasks a filter keeps and the stream position it was read at."""

    tasks: list[TaskSummaryV1 | TaskDetailV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int
    position: int


class TaskEventV1(_Api):
    """The machine event that moved a Task."""

    taskId: UUID
    machine: str
    event: str
    from_: str = Field(..., alias="from")
    to: str
    at: AwareDatetime
    id: str | None = None


class TaskChangeV1(_Api):
    """One change to a Task on the Tasks stream."""

    position: int
    id: UUID = Field(..., description="The Task's UUID.")
    event: TaskEventV1 | None
    card: TaskSummaryV1 | None = Field(..., description="Null when `event` is set, or when the Task left the list.")


class MachineTaskPageV1(_Api):
    """One page of a Task's machine rows, the Board's first, and the stream position they were read at."""

    position: int = Field(..., description="The stream position the rows were read at.")
    rows: list[TaskRow]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class MachineTaskListRequestV1(_Request):
    """The query of `GET /api/v1/tasks/{id}/rows`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""


class SpendPhaseV1(SpendPhase):
    """One phase of one task: the tokens its steps burned, and the task's total against its cell's norm."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class TaskSpendV1(_Api):
    """A Task's tokens by phase."""

    items: list[SpendPhaseV1]


class TaskReadRequestV1(_Request):
    """The query of `GET /api/v1/tasks/{id}`."""

    view: View = "FULL"


class TaskListRequestV1(_Request):
    """The query of `GET /api/v1/tasks`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""
    view: View = "BASIC"


class TaskStreamRequestV1(TaskListRequestV1):
    """The query of the event stream of `GET /api/v1/tasks`; it takes `filter` and no page."""

    from_: int = Field(..., ge=0, alias="from")
