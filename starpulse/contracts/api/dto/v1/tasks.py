# A subclass narrows `rel` to its view's shape.
# ty: ignore[incompatible-mutable-override]
"""The Task as `/api/v1` answers it: `BASIC`, what a list draws, and `FULL`, which adds everything the Task owns. A
record's UUID is `id` beside its `key`, a reference is that of the linked record, and a time ends in `On`."""

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, Field, JsonValue, NonNegativeInt, ValidationInfo, model_validator
from pydantic.config import JsonDict
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.api._base import REQUEST_ID_MAX, RequestId, _Api, _Request, _same
from starpulse.contracts.api.dto.requests import (
    BATCH_MAX,
    CreateRequest,
    NonBlank,
    PatchChangesV1,
    TaskPatchRequest,
    linked_backwards,
)
from starpulse.contracts.api.dto.results import Created
from starpulse.contracts.api.dto.task.detail import NumberedCriterion
from starpulse.contracts.api.dto.task.graph import PullRequestCard, StateTime
from starpulse.contracts.api.dto.task.parts import Awaiting, Frozen
from starpulse.contracts.sessions.harness import Harness, HolderId, SessionId
from starpulse.contracts.tasks.classification import Effort, Model
from starpulse.contracts.tasks.lens_note import LensNote
from starpulse.contracts.tasks.risk import Risk, RiskState
from starpulse.contracts.tasks.routing import Level
from starpulse.contracts.tasks.source import SourceRead
from starpulse.contracts.tasks.tiers import Tier
from starpulse.contracts.values.pull_values import TaskLinkRole
from starpulse.contracts.values.store_values import CheckVerdict, LinkRole

View = Literal["BASIC", "FULL"]
#: The mark of a field the server sets: no write takes it.
_SET: JsonDict = {"readOnly": True}
_UUID: JsonDict = {"format": "uuid"}


class TaskLinkRequestV1(_Request):
    """The pull request to link or unlink, and the session that asks."""

    url: str = Field(..., description="The pull request's URL.")
    role: LinkRole = Field(TaskLinkRole.DELIVERS, description="How the task relates to the pull request.")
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
    reason: str | None = Field(None, description="Why the task actor refused; null when it did not.")
    error: str | None = Field(None, description="The refusal in words; null when it did not refuse.")


class DependencyV1(_Api):
    """One thing a task waits on, and whether it has finished."""

    id: UUID = Field(..., description="The UUID of the wait's row. Output only.", json_schema_extra=_SET)
    kind: Literal["TASK", "INCIDENT", "OPERATOR"] = Field(
        ...,
        description="What it waits on: another task (`TASK`), the task that owns the incident that parked it "
        "(`INCIDENT`) or an answer from the operator (`OPERATOR`).",
    )
    taskId: UUID | None = Field(None, description="The task waited on; null when it waits on the operator.")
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
    question: str | None = Field(
        None, description="The question asked of the operator; null when it waits on a task or an incident."
    )
    source: SourceRead = Field(
        None,
        description="The incident that parked it: the `source` of the task that owns it; null when no incident did.",
    )
    done: bool = Field(False, description="Whether the wait is over: the task waited on is done or archived.")


class TaskSummaryRelV1(_Api):
    """What a `BASIC` Task links to."""

    pullRequests: list[PullRequestCard] = Field(
        ..., description="The pull requests it delivers or cites; empty when it has none."
    )


class TaskListedV1(_Api):
    """The `BASIC` view of a Task in a list."""

    id: UUID = Field(..., description="The identity a rename never changes.", json_schema_extra=_SET)
    key: str = Field(
        ...,
        description="The short name people use for it, such as `PROJ-45`. A rename changes it.",
        json_schema_extra=_SET,
    )
    title: str = Field(..., description="Its one-line name, as its writer gave it.")
    state: str = Field(..., description="The lane, lower-cased, spaces as `_`.", json_schema_extra=_SET)
    previousLane: str | None = Field(
        ...,
        description="The lane it was in before this one, spelled as `state` is; null before its first move.",
        json_schema_extra=_SET,
    )
    assignee: str = Field(..., description="The session holding the Task, empty for none.", json_schema_extra=_SET)
    sessionId: UUID | None = Field(
        ...,
        description="The `id` of the session holding the Task, which is working, settled or stopped; null when none does.",
        json_schema_extra=_SET,
    )
    milestoneId: UUID | None = Field(
        ..., description="The milestone it belongs to; null when it is in none.", json_schema_extra=_SET
    )
    tier: Tier = Field(
        ...,
        description="Which group the scheduler ranks it in: `regression` when it was marked as one, else `bug` for a "
        "task of type `bug`, `decide` for one of kind `decide`, and `standard` for the rest.",
    )
    type: str = Field(
        ..., description="What sort of change it is, such as `bug`: a key of the list `GET /api/v1/taskTypes` answers."
    )
    kind: str | None = Field(
        ...,
        description="What sort of work it takes, such as `execute` or `decide`, which sets the phases it goes through: "
        "a key of the list `GET /api/v1/taskKinds` answers. Null until one is set.",
    )
    size: int | None = Field(..., description="Its estimate in points: 1, 2, 3, 5 or 8. Null until it is sized.")
    timeBudget: float | None = Field(
        ...,
        description="Seconds a task of its kind and size is meant to take in the working lane; null when the board sets "
        "none.",
        json_schema_extra=_SET,
    )
    source: SourceRead = Field(
        ...,
        description="The task's deduplication key, and nothing else: the program that files tasks and its own key for "
        "the cause, so that it does not file the same task twice. Null when the task has none, as for a task a person "
        "files. Where a task came from is written in its description.",
    )
    model: Model | None = Field(
        ...,
        description="The class of model its sessions run on, `standard` or `deep`: its own, else the board's default "
        "for its kind and size. Null when neither names one.",
    )
    effort: Effort | None = Field(
        ...,
        description="How hard that model works, from `low` to `max`: the task's own when it names a model, else the "
        "board's default for its kind and size. Null when neither names one.",
    )
    labels: list[str] = Field(..., description="The labels on it; empty when it has none.")
    createdOn: AwareDatetime = Field(..., description="When it was filed.", json_schema_extra=_SET)
    enteredOn: AwareDatetime = Field(..., description="When the Task entered its lane.", json_schema_extra=_SET)
    updatedOn: AwareDatetime = Field(
        ..., description="When anything on it last changed, a comment or a move included.", json_schema_extra=_SET
    )
    workable: bool = Field(
        ...,
        description="Whether nothing it depends on holds it back: it has not ended, and every task it waits on is done "
        "or archived.",
        json_schema_extra=_SET,
    )
    awaiting: Awaiting | None = Field(
        ...,
        description="The event the task actor is waiting for before it acts on a task a session is working; null when "
        "it waits for none, or no session is working the task.",
        json_schema_extra=_SET,
    )
    blockedReason: str | None = Field(
        ...,
        description="Why the Task's move is refused, held or flagged; null when nothing is.",
        json_schema_extra=_SET,
    )
    frozen: Frozen | None = Field(
        ...,
        description="Who froze it, when and why: a frozen task stays in its lane until the freeze is lifted. Null when "
        "it is not frozen.",
        json_schema_extra=_SET,
    )
    startCriteria: list[JsonValue] = Field(
        ..., description="The open event waits alone: kind `event`, gate not `stop`, not met."
    )
    pauseReason: str = Field(
        ...,
        description="What it asks the operator, as one paragraph: what happened, the blocker, the options and the "
        "question. Empty when it asks nothing or has left the lane that waits on the operator.",
        json_schema_extra=_SET,
    )
    stateTime: StateTime = Field(
        ...,
        description="Its earlier, ended stays in the lane it is in now; both counts are 0 on its first stay there.",
        json_schema_extra=_SET,
    )
    completedOn: AwareDatetime | None = Field(
        ...,
        description="When its work was done; null while it is not, after a reopen, and for one archived undone.",
        json_schema_extra=_SET,
    )
    archivedOn: AwareDatetime | None = Field(
        ..., description="When it was archived; null while it is on the board.", json_schema_extra=_SET
    )
    rel: TaskSummaryRelV1 = Field(..., description="The records it links to.", json_schema_extra=_SET)


class TaskStreamedV1(TaskListedV1):
    """The `BASIC` view of a Task in a list's change stream."""

    dependencies: list[DependencyV1] = Field(
        ..., description="What it waits on, finished waits included; empty when it waits on nothing."
    )


class TaskSummaryV1(TaskStreamedV1):
    """The `BASIC` view of a Task read alone or answered by a write."""

    startCriteria: list[JsonValue] = Field(
        ...,
        description="What must happen before work on it starts or goes on, met entries included; empty when it waits on "
        "nothing.",
    )
    etag: str = Field(..., description="Covers the fields a caller can edit.", json_schema_extra=_SET)


class TaskCommentV1(_Api):
    """One comment on a Task."""

    id: UUID = Field(..., description="The UUID of the comment's row. Output only.", json_schema_extra=_SET)
    n: int = Field(..., description="Its place among the task's comments, from 1.")
    at: AwareDatetime = Field(..., description="When it was written; the epoch for one that kept no time.")
    actor: str = Field(..., description="Who wrote it; empty for one that names none.")
    text: str = Field(..., description="What it says, as written.")
    parkNote: bool = Field(..., description="Whether it is where a park left the work and its next step.")
    harness: str = Field(
        ...,
        description="The harness of the request that wrote it, such as `claude-code` or `claude-cloud`; empty for one "
        "no harness's request wrote, or written before harnesses were kept.",
    )


class CommentListRequestV1(_Request):
    """The query of `GET /api/v1/tasks/{id}/comments`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""


class CommentsV1(_Api):
    """A page of a Task's comments, oldest first."""

    comments: list[TaskCommentV1] = Field(..., description="This page's comments; empty when the filter keeps none.")
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(..., description="How many comments the filter keeps, over every page.")


class CheckResultListRequestV1(_Request):
    """The query of `GET /api/v1/tasks/{id}/checkResults`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    view: View = "BASIC"


class CheckResultV1(_Api):
    """The `BASIC` view of what one run of a policy command recorded for a pull request of a Task."""

    id: UUID = Field(..., description="The result's UUID. Output only.", json_schema_extra=_SET)
    taskId: UUID = Field(..., description="The Task it was recorded on. Output only.", json_schema_extra=_SET)
    pullRequestId: UUID | None = Field(
        ...,
        description="The pull request it is for; null while the Task has none it can be bound to. Output only.",
        json_schema_extra=_SET,
    )
    name: str = Field(..., description="The name the policy action records under. Output only.", json_schema_extra=_SET)
    verdict: CheckVerdict = Field(
        ...,
        description="`ERROR` for a run that gave neither `PASS` nor `FAIL` for the pull request. Output only.",
        json_schema_extra=_SET,
    )
    headSha: str | None = Field(
        ..., description="The head commit it judged; null where none is known. Output only.", json_schema_extra=_SET
    )
    current: bool = Field(
        ...,
        description="Whether it counts: the newest of its name for its pull request, and for that request's current "
        "head. Output only.",
        json_schema_extra=_SET,
    )
    recordedOn: AwareDatetime = Field(..., description="When it was recorded. Output only.", json_schema_extra=_SET)


class CheckResultDetailV1(CheckResultV1):
    """The `FULL` view of a check result."""

    details: str | None = Field(
        ..., description="What the command said of it, or why it is `ERROR`. Output only.", json_schema_extra=_SET
    )


class CheckResultsV1(_Api):
    """A page of a Task's check results, oldest first."""

    checkResults: list[CheckResultV1 | CheckResultDetailV1] = Field(
        ..., description="This page's results, each with `details` in the `FULL` view."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(..., description="How many results the Task has, over every page.")


class SessionLinkV1(_Api):
    """A harness session bound to a Task."""

    id: UUID = Field(..., description="The session's UUID, which StarPulse gives it and never changes.")
    session: HolderId = Field(..., description="The session's id, as its harness names it.")
    harness: Harness = Field(..., description="The program the session runs in, such as `claude-code`.")
    boundOn: AwareDatetime | None = Field(..., description="Null for a binding that kept no time.")
    replaces: UUID | None = Field(
        ...,
        description="The `id` of the session it took the task over from; null when it replaced none, or a holder "
        "StarPulse keeps no session of.",
    )
    model: str | None = Field(
        ..., description="The model it runs on now, as its harness names it; null before either is known."
    )
    effort: Effort | None = Field(..., description="The effort it runs at now; null when its harness recorded none.")
    reason: str | None = Field(..., description="Why it started; null for a session the board drove no start of.")
    offDefault: bool = Field(
        False,
        description="Whether it runs another model or effort than today's default for the task's kind and size, as its "
        "harness maps that default; false with no default. The current matrix, kind and size decide it.",
        json_schema_extra={"readOnly": True},
    )


class IncidentV1(_Api):
    """The incident a task owns."""

    source: SourceRead = Field(
        ...,
        description="The owning task's `source`, its deduplication key: producer `incident` and key `<topic>.<key>`, such "
        "as `ci.wedged` for the incident whose messages go to `incident.ci.wedged`.",
    )
    openedOn: AwareDatetime | None = Field(
        None, description="When it opened; null on a record kept before the time was."
    )
    finders: list[str] = Field(..., description="The sessions that opened or joined it.")
    topic: str = Field(..., description="The topic it was posted to, the second part of `source`, such as `ci`.")
    failingPull: bool = Field(..., description="Whether it holds only tasks whose pull request checks fail.")
    fixPulls: list[str] = Field(
        ..., description="The pages of the pull requests the task delivers the fix through; empty before one is open."
    )
    parkedIds: list[UUID] = Field(
        ..., description="The tasks it parked, released ones included, oldest first; empty when it parked none."
    )
    parkedKeys: list[str] = Field(
        ..., description="The keys of the tasks `parkedIds` names, in its order.", json_schema_extra=_SET
    )


class TaskOwnedRelV1(_Api):
    """What the `FULL` view links to beside the `BASIC` links."""

    sessions: list[SessionLinkV1] = Field(
        ..., description="The harness sessions bound to it, oldest first; empty when none ever was."
    )
    incident: IncidentV1 | None = Field(..., description="The incident it owns; null when it owns none.")


class NumberedCriterionV1(NumberedCriterion):
    """A checklist item with the UUID of its row."""

    id: UUID = Field(..., description="The UUID of its row. Output only.", json_schema_extra=_SET)


class TaskOwnedV1(_Api):
    """What the `FULL` view adds to the `BASIC` one."""

    impact: Level | Literal[""] = Field(
        ..., description="How much it matters, `low`, `medium` or `high`; empty until it is set."
    )
    urgency: Level | Literal[""] = Field(
        ..., description="How soon it is needed, `low`, `medium` or `high`; empty until it is set."
    )
    kind: str | None = Field(
        ...,
        description="What sort of work it takes, such as `execute` or `decide`, which sets the phases it goes through: "
        "a key of the list `GET /api/v1/taskKinds` answers. Null until one is set.",
    )
    risks: list[Risk] | None = Field(..., description="The named risks; null while the list was never written.")
    riskState: RiskState = Field(
        ...,
        description="What `risks` comes to, for a policy to test: `UNRECORDED` when it was never written, `NONE` when it "
        "is empty, `OPEN` while any risk is open, else `CLEARED`.",
        json_schema_extra=_SET,
    )
    lensNotes: list[LensNote] = Field(
        ..., description="Each review lens's short note, one a lens and round; empty before any."
    )
    description: str = Field(..., description="Its brief, in Markdown; empty when it has none.")
    notes: str = Field(..., description="The working notes kept while it is worked, in Markdown; empty when none.")
    plan: str = Field(..., description="How its holder means to do it, in Markdown; empty until one is written.")
    finalSummary: str = Field(
        ..., description="What was done, in Markdown, written as the work ends; empty until then."
    )
    references: list[str] = Field(
        ..., description="The links and paths it names, a pull request's page among them; empty when none."
    )
    documentation: list[str] = Field(
        ..., description="The docs it names, each a doc's key or a file path; empty when none."
    )
    criteria: list[NumberedCriterionV1] = Field(
        ...,
        description="Its acceptance criteria, in order: what must be true for it to be done. Empty when it has none.",
        json_schema_extra=_SET,
    )
    definitionOfDone: list[NumberedCriterionV1] = Field(
        [], description="Always empty: a definition-of-done item a write sends is one of its `criteria`."
    )
    stateTimes: dict[str, StateTime] = Field(
        ...,
        description="Its ended stays in each lane, by the lane's key; empty until it first leaves a lane.",
        json_schema_extra=_SET,
    )
    planRevisions: int = Field(
        ..., description="How many times `plan` was rewritten with a reason given; 0 for never.", json_schema_extra=_SET
    )
    rel: TaskOwnedRelV1 = Field(..., description="The records it links to.")


class TaskOwnedListedV1(TaskOwnedV1):
    """What a list's `FULL` view adds to the `BASIC` one."""

    comments: list[TaskCommentV1] = Field(..., description="Oldest first.", json_schema_extra=_SET)


class TaskDetailRelV1(TaskSummaryRelV1, TaskOwnedRelV1):
    """What a `FULL` Task links to."""


class TaskDetailV1(TaskSummaryV1, TaskOwnedV1):
    """The `FULL` view of a Task."""

    rel: TaskDetailRelV1 = Field(..., description="The records it links to.")


class TaskListedDetailV1(TaskDetailV1, TaskOwnedListedV1):
    """The `FULL` view of a Task in a list."""

    rel: TaskDetailRelV1 = Field(..., description="The records it links to.")


class TaskWrittenV1(TaskSummaryV1):
    """What a task write answers: the `BASIC` view, the lane rules an operator's move broke, and what a create asked for
    beside the task that could not be done."""

    warnings: list[str] = Field(
        [],
        description="The lane rules an operator's move broke and was still allowed to; empty when it broke none.",
        json_schema_extra=_SET,
    )
    lane: str | None = _same(Created, "lane", default=None, json_schema_extra=_SET)
    waitsOn: list[str] | None = _same(Created, "waitsOn", default=None, json_schema_extra=_SET)
    unblocked: dict[str, str] | None = _same(Created, "unblocked", default=None, json_schema_extra=_SET)
    unheld: str | None = _same(Created, "unheld", default=None, json_schema_extra=_SET)


def _refuse_unversioned(data: Any) -> Any:
    if isinstance(data, dict) and (old := sorted({"base", "request_key", "move_to"} & data.keys())):
        raise ValueError(f"/api/v1 takes no {', '.join(old)}")
    return data


def _refuse_moves(data: Any) -> Any:
    if isinstance(data, dict):
        changes = data.get("changes")
        sent = [name for name in ("moveTo", "reason") if data.get(name) is not None]
        sent += ["changes.status"] if isinstance(changes, dict) and "status" in changes else []
        if sent:
            raise ValueError(
                f"a task edit takes no {', '.join(sent)}: move the task with "
                "POST /api/v1/machines/board:transition, its why as `comment`, or archive it with DELETE, its why as "
                "`reason`"
            )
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
    move_to: SkipJsonSchema[None] = None
    reason: SkipJsonSchema[None] = None

    unversioned = model_validator(mode="before")(_refuse_unversioned)
    unmoved = model_validator(mode="before")(_refuse_moves)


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

    @model_validator(mode="before")
    @classmethod
    def _named(cls, data: Any, info: ValidationInfo) -> Any:
        """Give the validation context the task this item edits, which its fields' profile check reads."""
        if info.context is not None and isinstance(data, dict):
            task = data.get("task")
            info.context["task"] = task if isinstance(task, str) else None  # any other is refused as no text
        return data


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

    tasks: list[TaskWrittenV1] = Field(..., description="Each task as its request left it, one for each request.")


class TasksV1(_Api):
    """One page of the Tasks a filter keeps and the stream position it was read at."""

    tasks: list[TaskListedV1 | TaskListedDetailV1] = Field(
        ..., description="This page's tasks, each in the `view` asked for; empty when the filter keeps none."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(..., description="How many tasks the filter keeps, over every page.")
    position: int = Field(
        ..., description="The stream position the page was read at: a stream opened `from` it misses no change."
    )


class TaskEventV1(_Api):
    """The machine event that moved a Task."""

    taskId: UUID = Field(..., description="The task that moved.")
    machine: str = Field(..., description="The machine it moved on; `board` for a lane change.")
    event: str = Field(..., description="The machine's event that moved it.")
    from_: str = Field(..., alias="from", description="The state it left, by id.")
    to: str = Field(..., description="The state it entered, by id.")
    at: AwareDatetime = Field(..., description="When it moved.")
    id: str | None = Field(
        None, description="What the step itself is about, such as the pull request it moved; null when it names none."
    )


class TaskChangeV1(_Api):
    """One change to a Task on the Tasks stream."""

    position: int = Field(..., description="The change's stream position: a stream opened `from` it starts after it.")
    id: UUID = Field(..., description="The Task's UUID.")
    event: TaskEventV1 | None = Field(
        ..., description="The machine event that moved the Task; null for any other change."
    )
    card: TaskStreamedV1 | None = Field(
        ..., description="Null when `event` is set, or when the list does not keep the Task."
    )


class RowFieldsV1(_Api):
    """One machine row: its subject by `key`, the Task it is tied to by id."""

    id: UUID = Field(..., description="The UUID of the row. Output only.", json_schema_extra=_SET)
    machine: str = Field(..., description="The name of the machine the row is on.")
    key: str = Field(..., description="The Task's key, or the run's own id where there is no Task.")
    taskId: str | None = Field(..., description="The Task's id, null for a run of no Task.", json_schema_extra=_UUID)
    state: str = Field(..., description="The id of the machine's state the row is in now.")
    steps: int = Field(..., description="How many steps it has taken on the machine.")
    activeOn: AwareDatetime = Field(..., description="When it last took a step on the machine.")


class TaskRowStepV1(_Api):
    """One step of a task's trail on one machine, and who made it."""

    state: str = Field(..., description="The id of the state the step entered.")
    event: str = Field(..., description="The machine's event that made the step.")
    occurredOn: AwareDatetime = Field(..., description="When the step was made.")
    id: str | None = Field(
        None, description="What the step itself is about, such as the pull request it moved; null when it names none."
    )
    by: str | None = Field(None, description="The actor that made the step, null where none was kept.")


class TaskRowV1(RowFieldsV1):
    """One task's row on one machine."""

    trail: list[TaskRowStepV1] = Field(..., description="Every step it took on the machine, oldest first.")
    finishedRounds: int = Field(0, description="The rounds of this machine the task finished.")


class TaskRelationV1(_Api):
    """How one task relates to another: it waits on it, follows it or was caused by it."""

    id: UUID = Field(..., description="The relation's own id.")
    type: Literal["WAITS_ON", "FOLLOWS", "CAUSED_BY"] = Field(
        ..., description="How the first task relates to the other."
    )
    taskId: UUID = Field(..., description="The task that waits, follows or was caused.")
    taskKey: str = Field(..., description="The key of the task `taskId` names.")
    relatedTaskId: UUID = Field(..., description="The task it waits on or follows, or that caused it.")
    relatedTaskKey: str = Field(..., description="The key of the task `relatedTaskId` names.")
    criterion: int | None = Field(..., description="The one acceptance criterion waited on; null for the whole task.")
    source: SourceRead = Field(..., description="The incident that parked the task on the other; null for none.")
    done: bool | None = Field(
        ..., description="Whether the wait no longer holds the task back; null for a relation that blocks nothing."
    )


class TaskRelationsV1(_Api):
    """One page of the relations between tasks, by the first task's key."""

    taskRelations: list[TaskRelationV1] = Field(
        ...,
        description="This page's relations, one for each pair of tasks and `type`; empty when the filter keeps none.",
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(..., description="How many relations the filter keeps, over every page.")
    position: int = Field(..., description="The stream position the relations were read at.")


class TaskRelationListRequestV1(_Request):
    """The query of `GET /api/v1/taskRelations`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""


#: What a `wte` counts, as `TaskSpendRecordPhaseV1.wte` words it.
_WTE = "in weighted tokens: uncached input + output, cache reads and cache writes at their model's published price, 5 x output except 3 on Grok 4.7"


class TaskSpendRecordPhaseV1(_Api):
    """One phase of a task's spend."""

    phase: str = Field(
        description="`setup`, `discovery`, `implement`, `qa`, `deliver` or `review_fix`: `setup` is what was spent "
        "before the WORKTREE_READY of the task's `build` rows plus each session's opening step, `discovery` its `discovery` Stays, `qa`, `deliver` and `review_fix` "
        "the in-progress machine's, and `implement` the rest of the board machine's, with the fixes made after an "
        "`advised` qa round and before delivery's first gate, the main session's `qa` steps outside a review round "
        "(before a subagent launch, or from an edit until the next one) and the `qa` steps of a subagent that is no "
        "reviewer; see `docs/sources.md`."
    )
    steps: int = Field(description="Model requests, a subagent's included.")
    input: int = Field(description="Tokens sent to the model that its cache did not hold.")
    output: int = Field(description="Tokens the model wrote.")
    cacheRead: int = Field(description="Tokens sent to the model that it read from its cache.")
    cacheWrite: int = Field(description="Tokens sent to the model that it wrote to its cache.")
    wte: float = Field(
        description="Uncached input + output, cache reads and cache writes at their model's published price, 5 x output except 3 on Grok 4.7."
    )
    compactions: int = Field(description="The compactions that fell in the phase.")
    models: list[str] = Field(description="The ids of the models that made the phase's requests.")
    backgroundModels: list[str] = Field(
        description="The `models` every request of which was a background call: one Claude Code makes beside the work, "
        "with no subagent behind it (a prompt suggestion, a session title). Still counted in `steps`, the tokens and `wte`."
    )
    overcounted: bool = Field(
        description="The task holds spend recorded before `[analytics] counted_once_since`, when a model call was stored "
        "once per machine tracking the task: its steps, tokens and `wte` read high."
    )
    phaseNormWte: float | None = Field(
        description="The median `wte` of this phase over the tasks of the task's kind and size that ran it on the same "
        "model and effort, or of its kind and size when those have under five; null under five."
    )
    normProfile: str | None = Field(
        description="The `<model>-<effort>` of the cell `phase_norm_wte` came from, or `mixed` for the kind and "
        "size cell pooling every one; null when there is no norm."
    )
    noNormReason: str | None = Field(
        description="Why `phase_norm_wte` is null: `no kind or size`, or `under 5 peers in kind × size`; "
        "null when there is a norm."
    )
    phaseAboveNorm: bool = Field(description="`wte` is over three times `phase_norm_wte`.")


class TaskSpendRecordV1(_Api):
    """What one Task spent, every phase together, beside the norm of its kind and size."""

    id: UUID | None = Field(
        ...,
        description="The UUID of the stored record's row; null while the task holds none, as an open one. Output only.",
        json_schema_extra=_SET,
    )
    taskId: UUID = Field(..., description="The Task that spent it.")
    key: str = Field(..., description="The task's key, such as `PROJ-45`.")
    title: str = Field(..., description="The task's title.")
    kind: str | None = Field(..., description="The task's kind, such as `execute`; null when it has none.")
    size: int | None = Field(..., description="The task's size in points; null when it was never sized.")
    profile: str | None = Field(
        ...,
        description="The model and effort that spent the most building `wte` (not its reviewers'), else, with no "
        "building spend, the one whose phases sum the most, as `<model>-<effort>`; null when none was recorded.",
    )
    completedOn: AwareDatetime | None = Field(..., description="When the task was completed; null while it is open.")
    sessions: int = Field(..., description="The sessions bound to the Task.")
    steps: int = Field(..., description="How many requests were made to the model, a subagent's included.")
    wte: float = Field(..., description=f"What the whole task spent, {_WTE}.")
    normWte: float | None = Field(
        ...,
        description="The norm of the Task's cell, its kind and size, in weighted tokens. Null with no norm: no kind or "
        "size, too few peers, or no task of the cell finished in the last 168 hours.",
    )
    normRatio: float | None = Field(..., description="`wte` over `normWte`; null with no norm.")
    stepsRatio: float | None = Field(
        ...,
        description="`steps` over the median steps of the Task's cell, among the tasks on the same `profile` when at "
        "least five ran on it; null with no such median.",
    )
    wtePerStepRatio: float | None = Field(
        ...,
        description="`wte` per step over the median of the same tasks as `stepsRatio`; null with no such median.",
    )


class TaskSpendRecordDetailV1(TaskSpendRecordV1):
    """A Task's spend record in the `FULL` view, with each phase of it."""

    phases: list[TaskSpendRecordPhaseV1] = Field(
        ..., description="One entry for each phase that spent tokens; empty when the task spent none."
    )


class TaskSpendRecordListV1(_Api):
    """A page of what finished Tasks spent, oldest finish first, or what the one Task a filter names did."""

    spend: list[TaskSpendRecordV1 | TaskSpendRecordDetailV1] = Field(
        ...,
        description="This page's records, one for each finished task or the one task `taskId` names, with `phases` in the `FULL` view; empty when the "
        "filter keeps none.",
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(..., description="How many records the filter keeps, over every page.")


class TaskSpendRecordListRequestV1(_Request):
    """The query of `GET /api/v1/spend`."""

    view: View = "BASIC"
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
