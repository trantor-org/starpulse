"""Docs, milestones, machines, policies, jobs and machine rows as `/api/v1` answers them: camelCase names, a time ending
in `On`, and each list's records under the resource's name."""

from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AliasChoices, AwareDatetime, ConfigDict, Field, JsonValue, StrictBool, model_validator
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.api._base import RequestId, _Api, _Request
from starpulse.contracts.api.dto.cue import Cue
from starpulse.contracts.api.dto.dag import Domain, JobFacts, JobPhase
from starpulse.contracts.api.dto.machine_definition import MachineLink, MachineNext, MachineRecord, MachineType
from starpulse.contracts.api.dto.pages import MachineRow
from starpulse.contracts.api.dto.policy_definition import (
    AddCriterionAction,
    ClosePullRequestsAction,
    Condition,
    ConditionHook,
    CreateTaskAction,
    EngineRoles,
    FreezeAction,
    Hook,
    LaunchAction,
    MakeWorkspaceAction,
    MergePullRequestsAction,
    OpenIncidentAction,
    PostEventAction,
    PostPullRequestStatusAction,
    Refusal,
    RemoveWorkspaceAction,
    RunCommandAction,
    SendMessageAction,
    SetTaskFieldAction,
    SleepAction,
    StopAction,
    TaskChangeHook,
    Text,
    ThawAction,
    TransitionHook,
    WakeAction,
    WriteCondition,
    WriteHook,
)
from starpulse.contracts.api.dto.requests import DocDetails, DocEdits, MilestoneCreateRequest, MilestoneEdits, no_null
from starpulse.contracts.api.dto.v1_tasks import RowFieldsV1, View
from starpulse.contracts.events.adapter_records import ActiveRun, Pool, RecentRun, Rerun, RunStatus, Step
from starpulse.contracts.tasks.task_events import StartCriteria
from starpulse.contracts.values.spelling import clash


def _etag() -> Any:
    return Field("", description="Covers the fields a caller can edit.", json_schema_extra={"readOnly": True})


class DocSummaryV1(_Api):
    """The `BASIC` view of a doc."""

    id: str = Field(description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str
    aliases: list[str] = []
    title: str
    type: str
    createdOn: AwareDatetime | None
    updatedOn: AwareDatetime | None
    path: str
    taskId: UUID | None = Field(None, description="The id of the task that owns the doc, null for a milestone's doc.")
    milestoneId: UUID | None = Field(None, description="The id of the milestone that owns it, null for a task's doc.")
    etag: str = _etag()
    archivedOn: AwareDatetime | None = Field(None, json_schema_extra={"readOnly": True})
    archiveReason: str | None = Field(None, json_schema_extra={"readOnly": True})
    createdBy: str = Field("", json_schema_extra={"readOnly": True})
    updatedBy: str = Field("", json_schema_extra={"readOnly": True})


class DocRecordV1(DocSummaryV1):
    """The `FULL` view of a doc: the summary and its body."""

    body: str


class MilestoneV1(_Api):
    """A milestone; `BASIC` and `FULL` hold the same."""

    id: str
    key: str
    aliases: list[str] = []
    title: str
    outcome: str
    specs: list[str]
    adrs: list[str]
    retro: str
    description: str
    done: int = Field(0, json_schema_extra={"readOnly": True})
    total: int = Field(0, json_schema_extra={"readOnly": True})
    etag: str = _etag()
    createdOn: AwareDatetime | None = Field(None, json_schema_extra={"readOnly": True})
    updatedOn: AwareDatetime | None = Field(None, json_schema_extra={"readOnly": True})
    archivedOn: AwareDatetime | None = Field(None, json_schema_extra={"readOnly": True})
    archiveReason: str | None = Field(None, json_schema_extra={"readOnly": True})
    closedOn: AwareDatetime | None = Field(
        None,
        json_schema_extra={"readOnly": True},
        description="When the milestone's last open Task ended; null while a Task in it has not ended, or it never had "
        "one. It stays set after the retention deletion of its Tasks.",
    )
    createdBy: str = Field("", json_schema_extra={"readOnly": True})
    updatedBy: str = Field("", json_schema_extra={"readOnly": True})


class DocCreateRequestV1(DocDetails):
    """`POST /api/v1/docs`: file a doc owned by one task (`task`, `TASK-N`) or one milestone (`milestone`, `m-N`)."""

    requestId: RequestId = None


class MilestoneCreateRequestV1(MilestoneCreateRequest):
    """`POST /api/v1/milestones`: open a milestone; only the title is required."""

    requestId: RequestId = None


class _PatchV1[Fields: _Request](_Request):
    etag: str = Field(description="The etag the caller read; 409 ABORTED when the record changed since.")
    fields: Fields
    requestId: RequestId = None

    @model_validator(mode="after")  # noqa: V105 -- pydantic runs it
    def _names_no_null(self) -> Self:
        no_null(self.fields)
        return self


class DocPatchRequestV1(_PatchV1[DocEdits]):
    """`PATCH /api/v1/docs/{id}`: write the `fields` named, over the `etag` read."""


class MilestonePatchRequestV1(_PatchV1[MilestoneEdits]):
    """`PATCH /api/v1/milestones/{id}`: write the `fields` named, over the `etag` read."""


class ClosePullRequestsActionV1(ClosePullRequestsAction):
    drafts_only: bool = Field(False, alias="draftsOnly")


class CreateTaskActionV1(CreateTaskAction):
    task_kind: str = Field(alias="taskKind")
    start_criteria: StartCriteria = Field(default_factory=list, alias="startCriteria")


class PostEventActionV1(PostEventAction):
    wake_holder: bool = Field(True, alias="wakeHolder")


class RefusalV1(Refusal):
    unless_actor: list[Text] = Field(default_factory=list, alias="unlessActor")


class StoredFactHook(_Request):
    """A `ConditionHook` as a version stored before the rename holds it: read as history, never written."""

    point: Literal["fact"]
    lane: Text
    fact: Text


class _BindingFieldsV1[Point](_Api):
    name: Text
    hook: Point
    condition: Condition | WriteCondition | None = None
    action: (
        Annotated[
            MakeWorkspaceAction
            | LaunchAction
            | SendMessageAction
            | SleepAction
            | WakeAction
            | FreezeAction
            | ThawAction
            | StopAction
            | RemoveWorkspaceAction
            | PostEventActionV1
            | SetTaskFieldAction
            | OpenIncidentAction
            | PostPullRequestStatusAction
            | ClosePullRequestsActionV1
            | MergePullRequestsAction
            | RunCommandAction
            | CreateTaskActionV1
            | AddCriterionAction,
            Field(discriminator="kind"),
        ]
        | None
    ) = None
    refuse: RefusalV1 | None = None


class BindingV1(
    _BindingFieldsV1[
        Annotated[
            TransitionHook | TaskChangeHook | ConditionHook | WriteHook | StoredFactHook, Field(discriminator="point")
        ]
    ]
):
    """A `Binding`, its action's and refusal's fields in camelCase."""


class UnreadWatchV1(_Api):
    """A watch row of a policy: the lane it waits in and the fact it watches."""

    lane: str
    fact: str


class PolicyV1(_Api):
    """A policy as the version that governs holds it; `BASIC` and `FULL` hold the same."""

    id: str
    name: str
    on: bool
    requires: list[str] | None = None
    missing: list[str] | None = None
    bindings: list[BindingV1]
    roles: EngineRoles | None = None
    version: str
    etag: str = Field(description="Covers the fields a caller can edit.", json_schema_extra={"readOnly": True})
    archiveReason: str | None = Field(None, json_schema_extra={"readOnly": True})
    unreadWatches: list[UnreadWatchV1] | None = Field(
        None,
        description="The watch rows the task actor never reads: an unknown fact, or one its lane order already supplies. "
        "They refuse nothing.",
        json_schema_extra={"readOnly": True},
    )


class BindingWriteV1(_BindingFieldsV1[Hook]):
    """A `BindingV1` as a request sends it: a misspelt field is refused."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class PolicyCreateV1(_Request):
    """`POST /api/v1/policies`: the whole policy."""

    name: Text
    on: StrictBool
    requires: list[Text] | None = None
    bindings: list[BindingWriteV1]
    roles: EngineRoles | None = None
    requestId: RequestId = None


#: A field an answer holds and a PATCH ignores, so a record read can be sent back.
_Ignored = Annotated[JsonValue, Field(exclude=True, json_schema_extra={"readOnly": True})]


class PolicyPatchV1(_Request):
    """`PATCH /api/v1/policies/{name}`: the fields that change, each replacing the whole field. An edit that sends no
    `etag` overwrites a change made since the policy was read."""

    etag: str | None = Field(None, description="The etag the caller read; 409 ABORTED when the policy changed since.")
    name: Text | SkipJsonSchema[None] = None
    on: StrictBool | SkipJsonSchema[None] = None
    requires: list[Text] | None = None
    bindings: list[BindingWriteV1] | SkipJsonSchema[None] = None
    roles: EngineRoles | None = None
    requestId: RequestId = None
    id: _Ignored = None
    version: _Ignored = None
    missing: _Ignored = None
    unreadWatches: _Ignored = None


class MachinePatchV1(_Request):
    """`PATCH /api/v1/machines/{name}`: the fields that change, each replacing the whole field, over the `etag` read."""

    etag: str = Field(description="The etag the caller read; 409 ABORTED when the machine changed since.")
    name: str | SkipJsonSchema[None] = None
    type: MachineType | SkipJsonSchema[None] = None
    source: str | SkipJsonSchema[None] = None
    states: list[dict[str, JsonValue]] | SkipJsonSchema[None] = None
    transitions: list[dict[str, JsonValue]] | SkipJsonSchema[None] = None
    writers: list[dict[str, JsonValue]] | SkipJsonSchema[None] = None
    launches: list[dict[str, JsonValue]] | SkipJsonSchema[None] = None
    parents: list[MachineLink] | SkipJsonSchema[None] = None
    children: list[MachineLink] | SkipJsonSchema[None] = None
    layout: dict[str, JsonValue] | SkipJsonSchema[None] = None
    next: MachineNext | None = None
    requestId: RequestId = None
    skill: _Ignored = None
    starMap: _Ignored = None
    hash: _Ignored = None
    geometry: _Ignored = None


def _renamed(was: str, name: str) -> Any:
    """A field `/api/v1` answers as `name`, read from the record that names it `was`."""
    return Field(validation_alias=AliasChoices(was, name), serialization_alias=name)


#: A UUID the document names as one; typed `str`, as the `task` key it replaces is.
_Uuid = Annotated[str, Field(json_schema_extra={"format": "uuid"})]


def _task_id() -> Any:
    """A record's `task` as `/api/v1` answers it: `taskId`, holding the Task's id in place of its key."""
    return Field(
        None,
        validation_alias="taskId",
        serialization_alias="taskId",
        description="The id of the Task it is tied to, null for none.",
    )


class ActiveRunV1(ActiveRun):
    task: _Uuid | None = _task_id()
    started_at: str = _renamed("startedAt", "startedOn")
    step_started_at: str = _renamed("stepStartedAt", "stepStartedOn")


class RecentRunV1(RecentRun):
    task: _Uuid | None = _task_id()
    started_at: str = _renamed("startedAt", "startedOn")
    finished_at: str = _renamed("finishedAt", "finishedOn")


class JobItemV1(_Api):
    """The `BASIC` view of a job: a runs workflow with what its runs say of it now, without the runs."""

    name: str
    status: RunStatus
    raw: str | None = None
    runId: str
    startUrl: str
    startedOn: str = _renamed("startedAt", "startedOn")
    finishedOn: str = _renamed("finishedAt", "finishedOn")
    steps: list[Step]
    schedule: list[str]
    rerun: Rerun | None
    pool: str | None = None
    phase: JobPhase
    note: str
    stepStatus: dict[str, RunStatus]
    step: str
    runStartedOn: str = _renamed("runStartedAt", "runStartedOn")
    runCount: int
    failureShare: float | None


class JobRunV1(_Api):
    """One run in a job's Runs list; a live run has no `endedOn`."""

    key: str
    status: RunStatus
    line: str
    url: str
    live: bool
    startedOn: float | None = _renamed("startedAt", "startedOn")
    endedOn: float | None = _renamed("endedAt", "endedOn")


class JobBodyV1(JobItemV1):
    """The `FULL` view of a job: the item with its runs and its last day's 95th percentile duration."""

    active: list[ActiveRunV1] | None = None
    failed: list[RecentRunV1] | None = None
    closed: list[RecentRunV1] | None = None
    runs: list[JobRunV1]
    p95Seconds: float | None


class TiedJobV1(_Api):
    name: str
    status: RunStatus
    finishedOn: str = _renamed("finishedAt", "finishedOn")


class JobRowV1(_Api):
    """One job as its row draws it; `startedOn` and `finishedOn` epoch seconds, 0 for a job that has not run."""

    name: str
    domain: str
    process: str | None
    phase: JobPhase
    group: str
    note: str
    steps: dict[str, RunStatus]
    startedOn: float = _renamed("startedAt", "startedOn")
    finishedOn: float = _renamed("finishedAt", "finishedOn")
    step: str
    facts: JobFacts
    job: JobItemV1


class DocsV1(_Api):
    docs: list[DocRecordV1 | DocSummaryV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class MilestonesV1(_Api):
    milestones: list[MilestoneV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class MachinesV1(_Api):
    machines: list[MachineRecord | MachineRow]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class PoliciesV1(_Api):
    policies: list[PolicyV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class JobsV1(_Api):
    """One page of the jobs active or run in the last 24 hours, with what the Jobs page draws beside them."""

    jobs: list[JobBodyV1 | JobItemV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int
    position: int = Field(description="The stream position the page was read at.")
    workflows: list[str]
    tied: list[TiedJobV1]
    error: str | None
    domains: list[Domain]
    cues: list[Cue]
    pools: list[Pool]


class JobsChangeV1(_Api):
    """One change of the jobs: the rows of the jobs it changed, whole, the pools and the scheduler's error."""

    position: int
    rows: list[JobRowV1]
    pools: list[Pool]
    error: str | None


class MachineRowV1(RowFieldsV1):
    """A machine row as the machine's rows list it: no trail, which is read from its task's rows."""


class MachineRowsV1(_Api):
    """One page of a machine's rows, none with a trail."""

    position: int = Field(description="The stream position the rows were read at.")
    rows: list[MachineRowV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class MachineRowCountV1(_Api):
    machine: str
    state: str
    count: int
    runs: int = Field(description="How many of `count` are runs of no Task.")


class MachineRowCountsV1(_Api):
    """How many rows sit in each state of each machine read."""

    position: int = Field(description="The stream position the rows were counted at.")
    counts: list[MachineRowCountV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class KeyedItemV1(_Api):
    key: str = Field(description="Never changes once used.")
    label: str = Field(description="What people see; may change.")
    retired: bool = Field(description="Dropped from the list and kept for history.")


class KeyedListV1(_Api):
    """An owner's list: the listed items in their order, then the dropped ones."""

    items: list[KeyedItemV1]
    version: int = Field(description="One more after each apply.")


class KeyedItemWriteV1(_Request):
    key: str = Field(min_length=1)
    label: str = Field(min_length=1)


class KeyedListWriteV1(_Request):
    """An owner's list as it is applied: whole, in its order."""

    items: list[KeyedItemWriteV1]
    requestId: RequestId = None

    @model_validator(mode="after")
    def _keys(self) -> Self:
        keys = [item.key for item in self.items]
        if len(set(keys)) != len(keys):
            raise ValueError("a list names a key once")
        if pair := clash(keys):
            raise ValueError(f"{pair[0]} and {pair[1]} read as one name: keep one")
        if flagged := next((key for key in keys if key in ("initial", "final")), None):
            raise ValueError(f"{flagged} is what a state's flag gives it, so no list names it")
        return self


class RowCountsRequestV1(_Request):
    """The query of `GET /api/v1/machines/{name}/rowCounts`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""


class RecordRequestV1(_Request):
    """The query of one record's read."""

    view: View = "FULL"


class RecordsRequestV1(_Request):
    """The query of a list."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""
    view: View = "BASIC"


class JobsStreamRequestV1(RecordsRequestV1):
    """The query of the event stream of `GET /api/v1/jobs`: it reads `from` and no page."""

    from_: int = Field(alias="from", ge=0)


class RowsRequestV1(_Request):
    """The query of `GET /api/v1/machines/{name}/rows`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""


class AlertOwnerTaskV1(_Api):
    """An alert and an open task that answers it."""

    alert: str = Field(description="The alert's name, the owner label with its configured prefix removed.")
    taskId: UUID
    key: str = Field(description="The task's key, such as TASK-1.")
    title: str
    state: str
    createdOn: AwareDatetime


class AlertOwnerTaskListV1(_Api):
    """A page of the open tasks that answer an alert, by alert then key."""

    items: list[AlertOwnerTaskV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


class AlertOwnerTaskListRequestV1(_Request):
    """The query of `GET /api/v1/alertOwnerTasks`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
