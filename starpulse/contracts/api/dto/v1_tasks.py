# A subclass narrows `rel` to its view's shape.
# ty: ignore[incompatible-mutable-override]
"""The Task as `/api/v1` answers it: `BASIC`, what a list draws, and `FULL`, which adds everything the Task owns. A
record's UUID is `id` beside its `key`, a reference is that of the linked record, and a time ends in `On`."""

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, ConfigDict, Field, JsonValue, NonNegativeInt, model_validator
from pydantic.alias_generators import to_camel
from pydantic.config import JsonDict
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.api._base import REQUEST_ID_MAX, RequestId, _Api, _Request
from starpulse.contracts.api.dto.requests import (
    BATCH_MAX,
    CreateRequest,
    LinkRole,
    NonBlank,
    PatchChangesV1,
    TaskPatchRequest,
    linked_backwards,
)
from starpulse.contracts.api.dto.task import Awaiting, Frozen
from starpulse.contracts.api.dto.task_detail import NumberedCriterion
from starpulse.contracts.api.dto.task_graph import PullRequestCard, StateTime
from starpulse.contracts.api.dto.transitions import SpendPhase
from starpulse.contracts.sessions.harness import Harness, HolderId, SessionId
from starpulse.contracts.tasks.classification import Effort, Model
from starpulse.contracts.tasks.lens_note import LensNote
from starpulse.contracts.tasks.risk import Risk, RiskState
from starpulse.contracts.tasks.routing import Level
from starpulse.contracts.tasks.tiers import Tier
from starpulse.contracts.values.store_values import Effort as SpentEffort

View = Literal["BASIC", "FULL"]
#: The mark of a field the server sets: no write takes it.
_SET: JsonDict = {"readOnly": True}
_UUID: JsonDict = {"format": "uuid"}


class TaskLinkRequestV1(_Request):
    """The pull request to link or unlink, and the session that asks."""

    url: str = Field(..., description="The pull request's URL.")
    role: LinkRole = Field("delivers", description="How the task relates to the pull request.")
    session: SessionId
    harness: Harness
    requestId: RequestId = None


class TaskTakeRequestV1(_Request):
    """The session that asks to hold the task."""

    session: SessionId = Field(..., description="The session's own id, as its harness names it.")
    harness: Harness | None = Field(None, description="Null for a session whose harness nothing names.")
    account: str | None = Field(None, description="The harness's account the session runs on.")
    requestId: RequestId = None


class TaskSwitchRequestV1(_Request):
    """The account to move the task's session to."""

    account: str | None = Field(None, description="Null for the one the pick chooses.")
    requestId: RequestId = None


class TaskLinkAnswerV1(_Api):
    """What the task actor did with the ask."""

    written: bool = Field(..., description="Whether the link was written or removed.")
    reason: str | None = Field(None, description="Why the task actor refused, when it did.")
    error: str | None = Field(None, description="The refusal in words, when it refused.")


class DependencyV1(_Api):
    """One thing a task waits on, and whether it has finished."""

    kind: Literal["TASK", "INCIDENT", "OPERATOR"]
    taskId: UUID | None = None
    taskKey: str | None = Field(
        None, description="The key of the task `taskId` names; null when it names none.", json_schema_extra=_SET
    )
    taskTitle: str | None = Field(
        None,
        description="The title of that task, an archived one's too; null when it names none.",
        json_schema_extra=_SET,
    )
    taskState: str | None = Field(
        None, description="The lane of that task, as its own `state`; null when it names none.", json_schema_extra=_SET
    )
    criterion: int | None = Field(None, description="The one acceptance criterion waited on; null for the whole task.")
    question: str | None = None
    source: str | None = None
    done: bool = False


class TaskSummaryRelV1(_Api):
    """What a `BASIC` Task links to."""

    pullRequests: list[PullRequestCard]


class TaskListedV1(_Api):
    """The `BASIC` view of a Task in a list and its change stream."""

    id: UUID = Field(..., description="The identity a rename never changes.", json_schema_extra=_SET)
    key: str = Field(..., json_schema_extra=_SET)
    title: str
    state: str = Field(..., description="The lane, lower-cased, spaces as `_`.", json_schema_extra=_SET)
    previousLane: str | None = Field(..., json_schema_extra=_SET)
    assignee: str = Field(..., description="The session holding the Task, empty for none.", json_schema_extra=_SET)
    milestoneId: UUID | None = Field(..., json_schema_extra=_SET)
    tier: Tier
    type: str
    kind: str | None
    size: int | None
    followsId: UUID | None = Field(..., json_schema_extra=_SET)
    followsKey: str | None = Field(
        ..., description="The key of the task `followsId` names; null for none.", json_schema_extra=_SET
    )
    timeBudget: float | None = Field(
        ...,
        description="Seconds a task of its kind and size is meant to take in the working lane; null when the board sets "
        "none.",
        json_schema_extra=_SET,
    )
    source: str
    model: Model | None
    effort: Effort | None
    labels: list[str]
    dependencies: list[DependencyV1]
    createdOn: AwareDatetime = Field(..., json_schema_extra=_SET)
    enteredOn: AwareDatetime = Field(..., description="When the Task entered its lane.", json_schema_extra=_SET)
    updatedOn: AwareDatetime = Field(..., json_schema_extra=_SET)
    workable: bool = Field(..., json_schema_extra=_SET)
    awaiting: Awaiting | None = Field(..., json_schema_extra=_SET)
    blockedReason: str | None = Field(
        ...,
        description="Why the Task's move is refused, held or flagged; null when nothing is.",
        json_schema_extra=_SET,
    )
    frozen: Frozen | None = Field(..., json_schema_extra=_SET)
    startCriteria: list[JsonValue] = Field(
        ..., description="The open event waits alone: kind `event`, gate not `stop`, not met."
    )
    pauseReason: str = Field(..., json_schema_extra=_SET)
    stateTime: StateTime = Field(
        ..., description="The closed stays in the lane the Task is in now.", json_schema_extra=_SET
    )
    completedOn: AwareDatetime | None = Field(..., json_schema_extra=_SET)
    archivedOn: AwareDatetime | None = Field(..., json_schema_extra=_SET)
    rel: TaskSummaryRelV1 = Field(..., json_schema_extra=_SET)


class TaskSummaryV1(TaskListedV1):
    """The `BASIC` view of a Task read alone or answered by a write."""

    startCriteria: list[JsonValue] = Field(..., description="Every entry.")
    etag: str = Field(..., description="Covers the fields a caller can edit.", json_schema_extra=_SET)


class TaskCommentV1(_Api):
    """One comment on a Task."""

    n: int
    at: AwareDatetime
    actor: str
    text: str
    parkNote: bool = Field(..., description="Whether it is where a park left the work and its next step.")


class CommentListRequestV1(_Request):
    """The query of `GET /api/v1/tasks/{id}/comments`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""


class CommentsV1(_Api):
    """A page of a Task's comments, oldest first."""

    comments: list[TaskCommentV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class SessionLinkV1(_Api):
    """A harness session bound to a Task."""

    session: HolderId
    harness: Harness
    boundOn: AwareDatetime | None = Field(..., description="Null for a binding that kept no time.")
    replaces: HolderId | None
    model: str | None = Field(
        ..., description="The model that did most of its main-thread work; null before its telemetry named one."
    )
    effort: Effort | None = Field(..., description="The effort that model ran at; null when the harness recorded none.")
    reason: str | None = Field(..., description="Why it started; null for a session the board drove no start of.")


class IncidentV1(_Api):
    """The incident a task owns."""

    source: str
    openedOn: AwareDatetime | None = None
    finders: list[str]
    topic: str
    failingPull: bool
    fixPulls: list[str]
    parkedIds: list[UUID]
    parkedKeys: list[str] = Field(
        ..., description="The keys of the tasks `parkedIds` names, in its order.", json_schema_extra=_SET
    )


class TaskOwnedRelV1(_Api):
    """What the `FULL` view links to beside the `BASIC` links."""

    sessions: list[SessionLinkV1]
    incident: IncidentV1 | None


class TaskOwnedV1(_Api):
    """What the `FULL` view adds to the `BASIC` one."""

    impact: Level | Literal[""]
    urgency: Level | Literal[""]
    kind: str | None
    causedBy: str = Field(..., description="The task or pull request that caused it; empty when none is named.")
    risks: list[Risk] | None = Field(..., description="The named risks; null while the list was never written.")
    riskState: RiskState = Field(
        ..., description="One value of `risks` for a policy condition on `risk_state`.", json_schema_extra=_SET
    )
    lensNotes: list[LensNote] = Field(..., description="Each review lens's short note, one a lens and round.")
    description: str
    notes: str
    plan: str
    finalSummary: str
    references: list[str]
    documentation: list[str]
    criteria: list[NumberedCriterion] = Field(..., json_schema_extra=_SET)
    definitionOfDone: list[NumberedCriterion]
    stateTimes: dict[str, StateTime] = Field(
        ..., description="By lane, the closed stays the Task made there.", json_schema_extra=_SET
    )
    planRevisions: int = Field(..., json_schema_extra=_SET)
    rel: TaskOwnedRelV1


class TaskOwnedListedV1(TaskOwnedV1):
    """What a list's `FULL` view adds to the `BASIC` one."""

    comments: list[TaskCommentV1] = Field(..., description="Oldest first.", json_schema_extra=_SET)


class TaskDetailRelV1(TaskSummaryRelV1, TaskOwnedRelV1):
    """What a `FULL` Task links to."""


class TaskDetailV1(TaskSummaryV1, TaskOwnedV1):
    """The `FULL` view of a Task."""

    rel: TaskDetailRelV1


class TaskListedDetailV1(TaskDetailV1, TaskOwnedListedV1):
    """The `FULL` view of a Task in a list."""

    rel: TaskDetailRelV1


class TaskWrittenV1(TaskSummaryV1):
    """What a task write answers: the `BASIC` view, the lane rules an operator's move broke, and what a create asked for
    beside the task that could not be done."""

    warnings: list[str] = Field([], json_schema_extra=_SET)
    lane: str | None = Field(
        None,
        description="The lane the task actor moves a task filed Ready on unfinished work to.",
        json_schema_extra=_SET,
    )
    waitsOn: list[str] | None = Field(
        None, description="The unfinished dependencies it waits on there.", json_schema_extra=_SET
    )
    unblocked: dict[str, str] | None = Field(
        None, description="Each task `blocks` named that was not made to wait, and why.", json_schema_extra=_SET
    )
    unheld: str | None = Field(
        None,
        description="Why a `claim` did not reach the task actor: the task is filed and no session holds it.",
        json_schema_extra=_SET,
    )


def _refuse_unversioned(data: Any) -> Any:
    if isinstance(data, dict) and (old := sorted({"base", "request_key", "move_to"} & data.keys())):
        raise ValueError(f"/api/v1 takes no {', '.join(old)}")
    return data


class TaskPatchRequestV1(TaskPatchRequest):
    """`PATCH /api/v1/tasks/{id}`: the fields that change. An edit of a field sends back the `etag` it read and is
    refused 409 when a field a caller can edit changed since. A wait named alone with no `etag` parks the task on it.
    """

    request_key: SkipJsonSchema[None] = None
    # fewer keys than the parent's, every one optional, so a reader of the parent's type reads a subset
    changes: PatchChangesV1 = Field(default_factory=dict)  # ty: ignore[incompatible-attribute-override]
    requestId: str | None = Field(
        None,
        min_length=1,
        max_length=REQUEST_ID_MAX,
        description="The client's key for this send: an edit sent again with it answers the first send's answer.",
    )
    move_to: str | None = Field(
        None, alias="moveTo", description="The lane the task actor is asked to move the task to."
    )

    unversioned = model_validator(mode="before")(_refuse_unversioned)


class CreateRequestV1(CreateRequest):
    """`POST /api/v1/tasks`: create one task."""

    request_key: SkipJsonSchema[None] = None
    requestId: str | None = Field(
        None,
        min_length=1,
        max_length=REQUEST_ID_MAX,
        description="The client's key for this send: a create sent again with it answers the first send's answer.",
    )


class BatchCreateV1(CreateRequestV1):
    """One create of a batch: what `POST /api/v1/tasks` takes, and the earlier creates of the batch it waits on."""

    dependsOnNew: list[NonNegativeInt] = Field(
        [],
        description="The positions in `requests` of the earlier new tasks this one waits on, each below its own.",
    )


class BatchPatchV1(TaskPatchRequestV1):
    """One edit of a batch: what `PATCH /api/v1/tasks/{id}` takes, for the task `task` names."""

    task: NonBlank


_BatchKey = Annotated[
    str | None,
    Field(
        min_length=1,
        max_length=REQUEST_ID_MAX,
        description="The client's key for this send: a batch sent again with it answers the first send's answer.",
    ),
]


class BatchCreateRequestV1(_Request):
    """`POST /api/v1/tasks:batchCreate`: the tasks to create, all of them or none."""

    requests: Annotated[list[BatchCreateV1], AfterValidator(linked_backwards)] = Field(max_length=BATCH_MAX)
    requestId: _BatchKey = None


class BatchUpdateRequestV1(_Request):
    """`POST /api/v1/tasks:batchUpdate`: the edits to make, all of them or none, each of a task of its own."""

    requests: list[BatchPatchV1] = Field(max_length=BATCH_MAX)
    requestId: _BatchKey = None


class TasksWrittenV1(_Api):
    """What a batch of task writes answers: each task's `BASIC` view, in the order of the requests."""

    tasks: list[TaskWrittenV1]


class TasksV1(_Api):
    """One page of the Tasks a filter keeps and the stream position it was read at."""

    tasks: list[TaskListedV1 | TaskListedDetailV1]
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
    card: TaskListedV1 | None = Field(
        ..., description="Null when `event` is set, or when the list does not keep the Task."
    )


class RowFieldsV1(_Api):
    """One machine row: its subject by `key`, the Task it is tied to by id."""

    machine: str
    key: str = Field(..., description="The Task's key, or the run's own id where there is no Task.")
    taskId: str | None = Field(..., description="The Task's id, null for a run of no Task.", json_schema_extra=_UUID)
    state: str
    steps: int
    activeOn: AwareDatetime


class TaskRowStepV1(_Api):
    """One step of a task's trail on one machine, the Board's lanes included, and who made it."""

    state: str
    event: str
    occurredOn: AwareDatetime
    id: str | None = None
    by: str | None = Field(None, description="The actor that made the step, null where none was kept.")


class TaskRowV1(RowFieldsV1):
    """One task's row on one machine, the Board's lanes included."""

    trail: list[TaskRowStepV1]
    finishedRounds: int = Field(0, description="The rounds of this machine the task finished; a lane is none.")


class MachineTaskPageV1(_Api):
    """One page of a Task's machine rows, the Board's first, and the stream position they were read at."""

    position: int = Field(..., description="The stream position the rows were read at.")
    rows: list[TaskRowV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class TaskRelationV1(_Api):
    """How one task relates to another: it waits on it or follows it."""

    type: Literal["WAITS_ON", "FOLLOWS"] = Field(..., description="How the first task relates to the other.")
    taskId: UUID = Field(..., description="The task that waits or follows.")
    taskKey: str
    relatedTaskId: UUID = Field(..., description="The task it waits on or follows.")
    relatedTaskKey: str
    criterion: int | None = Field(..., description="The one acceptance criterion waited on; null for the whole task.")
    source: str | None = Field(..., description="The incident that parked the task on the other; null for none.")
    done: bool | None = Field(..., description="Whether the wait no longer holds the task back; null for `FOLLOWS`.")


class TaskRelationsV1(_Api):
    """One page of the relations between tasks, by the first task's key."""

    taskRelations: list[TaskRelationV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int
    position: int = Field(..., description="The stream position the relations were read at.")


class TaskRelationListRequestV1(_Request):
    """The query of `GET /api/v1/taskRelations`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""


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


class CompletedSpendV1(_Api):
    """What one completed task spent on one model at one effort."""

    taskId: UUID
    kind: str | None
    size: int | None
    completedOn: AwareDatetime
    model: str
    effort: SpentEffort | None
    steps: int
    wte: float
    firstSpendOn: AwareDatetime = Field(..., description="When the task's first event holding this spend occurred.")
    sessions: int = Field(..., description="The sessions bound to the task by the time it was completed.")


class SpendListV1(_Api):
    """A page of the spend of completed tasks, oldest completion first."""

    spend: list[CompletedSpendV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class SpendListRequestV1(_Request):
    """The query of `GET /api/v1/spend`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""


class TaskSpendV1Row(_Api):
    """A completed Task's spend against the norm of its kind and size, as it stood when the Task settled."""

    taskId: UUID
    key: str
    title: str
    kind: str
    size: int | None
    profile: str | None
    completedOn: AwareDatetime
    steps: int
    wte: float
    normWte: float | None = Field(..., description="The norm of the Task's cell; null for a Task that spent nothing.")
    normRatio: float | None = Field(..., description="The Task's spend over its cell's norm.")
    stepsRatio: float | None = Field(..., description="The Task's steps over its cell's median.")
    wtePerStepRatio: float | None = Field(..., description="The Task's spend per step over its cell's median.")


class TaskSpendListV1(_Api):
    """A page of the spend completed Tasks settled with against the norm, oldest completion first. It holds the Tasks
    that settled with a norm in the last 30 days."""

    items: list[TaskSpendV1Row]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class TaskSpendListRequestV1(_Request):
    """The query of `GET /api/v1/taskSpend`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""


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
