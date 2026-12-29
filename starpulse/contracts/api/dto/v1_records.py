"""Docs, milestones, machines, policies, jobs and machine rows as `/api/v1` answers them: camelCase names, a time ending
in `On`, and each list's records under the resource's name."""

from collections.abc import Sequence
from functools import partial
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AliasChoices, AwareDatetime, ConfigDict, Field, JsonValue, StrictBool, model_validator
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.api._base import RequestId, _Api, _old_items, _or_items, _Request, _same, _takes_items
from starpulse.contracts.api.dto.cue import Cue
from starpulse.contracts.api.dto.dag import Domain, JobFacts, JobItem
from starpulse.contracts.api.dto.machine_definition import (
    MACHINE_ARCHIVE_REASON,
    MachineLink,
    MachineNext,
    MachineRecord,
    MachineType,
)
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
from starpulse.contracts.values.store_values import JobPhase


def _etag() -> Any:
    return Field("", description="Covers the fields a caller can edit.", json_schema_extra={"readOnly": True})


def _archived_on() -> Any:
    return Field(
        None,
        description="When it was archived; null while it is not, and for one archived before the time was kept.",
        json_schema_extra={"readOnly": True},
    )


def _archive_reason() -> Any:
    return Field(
        None,
        description=MACHINE_ARCHIVE_REASON,
        json_schema_extra={"readOnly": True},
    )


def _created_by() -> Any:
    return Field("", description="Who filed it; empty when nobody was recorded.", json_schema_extra={"readOnly": True})


def _updated_by() -> Any:
    return Field(
        "", description="Who last wrote it; empty when nobody was recorded.", json_schema_extra={"readOnly": True}
    )


class DocSummaryV1(_Api):
    """The `BASIC` view of a doc."""

    id: str = Field(description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field(description="The key it is filed under, such as `doc-7`. A rename changes it.")
    aliases: list[str] = Field(
        [], description="The keys it had before a rename, each of which still finds it; empty when it had none."
    )
    title: str = Field(description="Its one-line name.")
    type: str = Field(description="What sort of doc it is, such as `specification`.")
    createdOn: AwareDatetime | None = Field(description="When it was filed; null when no time was kept.")
    updatedOn: AwareDatetime | None = Field(description="When it was last written; null when no time was kept.")
    path: str = Field(description="Where its file is, relative to the board's folder.")
    taskId: UUID | None = Field(None, description="The id of the task that owns the doc, null for a milestone's doc.")
    milestoneId: UUID | None = Field(None, description="The id of the milestone that owns it, null for a task's doc.")
    etag: str = _etag()
    archivedOn: AwareDatetime | None = _archived_on()
    archiveReason: str | None = _archive_reason()
    createdBy: str = _created_by()
    updatedBy: str = _updated_by()


class DocRecordV1(DocSummaryV1):
    """The `FULL` view of a doc: the summary and its body."""

    body: str = Field(description="Its text, in Markdown; empty when it has none.")


class MilestoneV1(_Api):
    """A milestone; `BASIC` and `FULL` hold the same."""

    id: str = Field(description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field(description="The key it is filed under, such as `m-3`. A rename changes it.")
    aliases: list[str] = Field(
        [], description="The keys it had before a rename, each of which still finds it; empty when it had none."
    )
    title: str = Field(description="Its one-line name.")
    outcome: str = Field(description="What will be true once it is reached; empty until it is written.")
    specs: list[str] = Field(description="The keys of the docs it owns, by number; empty when it owns none.")
    adrs: list[str] = Field(description="The decision records it names; empty when it names none.")
    retro: str = Field(description="What was learned from it; empty until it is written.")
    description: str = Field(
        description="Its own text, then its outcome, specs, decision records and retro as headed sections, in Markdown; "
        "empty when it has none of them."
    )
    done: int = Field(
        0, description="How many of its tasks are done; 0 for none.", json_schema_extra={"readOnly": True}
    )
    total: int = Field(
        0, description="How many tasks it has, open and done; 0 for none.", json_schema_extra={"readOnly": True}
    )
    etag: str = _etag()
    createdOn: AwareDatetime | None = Field(
        None, description="When it was opened; null when no time was kept.", json_schema_extra={"readOnly": True}
    )
    updatedOn: AwareDatetime | None = Field(
        None, description="When it was last written; null when no time was kept.", json_schema_extra={"readOnly": True}
    )
    archivedOn: AwareDatetime | None = _archived_on()
    archiveReason: str | None = _archive_reason()
    closedOn: AwareDatetime | None = Field(
        None,
        json_schema_extra={"readOnly": True},
        description="When the milestone's last open Task ended; null while a Task in it has not ended, or it never had "
        "one. It stays set after the retention deletion of its Tasks.",
    )
    createdBy: str = _created_by()
    updatedBy: str = _updated_by()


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
    drafts_only: bool = Field(
        False, alias="draftsOnly", description="Whether it closes only the drafts among them, not every open one."
    )


class CreateTaskActionV1(CreateTaskAction):
    task_kind: str = Field(alias="taskKind", description="The new task's `kind`, such as `execute`.")
    start_criteria: StartCriteria = Field(
        default_factory=list,
        alias="startCriteria",
        description="What the new task waits on before it can start; empty files it ready to start.",
    )


class PostEventActionV1(PostEventAction):
    wake_holder: bool = Field(
        True,
        alias="wakeHolder",
        description="Whether a move out of review tells the session holding the task; false tells no session.",
    )


class RefusalV1(Refusal):
    unless_actor: list[Text] = Field(
        default_factory=list,
        alias="unlessActor",
        description="The writers the rule never refuses; empty when it refuses every writer.",
    )


class StoredFactHook(_Request):
    """A `ConditionHook` as a version stored before the rename holds it: read as history, never written."""

    point: Literal["fact"] = Field(description="Always `fact`: which kind of hook this is.")
    lane: Text = Field(description="The key of the lane the task is in while the fact is watched.")
    fact: Text = Field(description="The name of the fact the task actor works out about the task.")


class _BindingFieldsV1[Point](_Api):
    name: Text = Field(description="The binding's name, used once in its policy.")
    hook: Point = Field(description="The moment the binding acts at.")
    condition: Condition | WriteCondition | None = Field(
        None,
        description="What must also hold then: for an action, when it runs; for a refusal, when it refuses. Null when "
        "the moment is enough.",
    )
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
    ) = Field(None, description="The one step the engine takes; null when the binding refuses a write instead.")
    refuse: RefusalV1 | None = Field(
        None, description="The refusal that stops the write; null when the binding takes an action instead."
    )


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

    lane: str = Field(description="The key of the lane the task is in while the fact is watched.")
    fact: str = Field(description="The name of the fact it watches.")


class PolicyV1(_Api):
    """A policy as the version that governs holds it; `BASIC` and `FULL` hold the same."""

    id: str = Field(
        description="The policy's id, which stays the same through every version, an archive and a restore."
    )
    name: str = Field(description="The policy's name, which no other policy has.")
    on: bool = Field(description="Whether it is switched on; off, none of its bindings act.")
    requires: list[str] | None = Field(
        None, description="The adapters it needs, by name; while one is not enabled it does nothing. Null for none."
    )
    missing: list[str] | None = Field(
        None, description="Those of `requires` that are not enabled, so the policy is skipped; null for none."
    )
    bindings: list[BindingV1] = Field(
        description="Its rules, each a moment, a condition and what is done then; empty when it has none."
    )
    roles: EngineRoles | None = Field(
        None, description="The role key it gives each meaning the engine acts on; null when it gives none."
    )
    version: str = Field(description="The hash of the policy as written, which each change of it replaces.")
    etag: str = Field(description="Covers the fields a caller can edit.", json_schema_extra={"readOnly": True})
    archiveReason: str | None = _archive_reason()
    unreadWatches: list[UnreadWatchV1] | None = Field(
        None,
        description="The watch rows the task actor never reads: an unknown fact, or a task field only a condition tests. "
        "They refuse nothing. Null when it reads them all.",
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


def _renamed(was: str, name: str, description: str) -> Any:
    """A field `/api/v1` answers as `name`, read from the record that names it `was`."""
    return Field(validation_alias=AliasChoices(was, name), serialization_alias=name, description=description)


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
    started_at: str = _renamed(
        "startedAt", "startedOn", "When the run started, or was queued while it waits, as ISO 8601 text in UTC."
    )
    step_started_at: str = _renamed(
        "stepStartedAt", "stepStartedOn", "When the run entered `step`, as ISO 8601 text; empty when it is in none."
    )


class RecentRunV1(RecentRun):
    task: _Uuid | None = _task_id()
    started_at: str = _renamed("startedAt", "startedOn", "When the run started, as ISO 8601 text in UTC.")
    finished_at: str = _renamed("finishedAt", "finishedOn", "When the run ended, as ISO 8601 text in UTC.")


_job = partial(_same, JobItem)
_ERROR = "Why the runs could not be read from the scheduler that keeps them; null when they could."


class JobItemV1(_Api):
    """The `BASIC` view of a job: a runs workflow with what its runs say of it now, without the runs."""

    name: str = _job("name")
    status: RunStatus = _job("status")
    raw: str | None = _job("raw", default=None)
    runId: str = _job("runId")
    startUrl: str = _job("startUrl")
    startedOn: str = _renamed(
        "startedAt", "startedOn", "When the latest run started, as ISO 8601 text; empty before any run."
    )
    finishedOn: str = _renamed(
        "finishedAt", "finishedOn", "When the latest run ended, as ISO 8601 text; empty while none has."
    )
    steps: list[Step] = _job("steps")
    schedule: list[str] = _job("schedule")
    rerun: Rerun | None = _job("rerun")
    pool: str | None = _job("pool", default=None)
    phase: JobPhase = _job("phase")
    note: str = _job("note")
    stepStatus: dict[str, RunStatus] = _job("stepStatus")
    step: str = _job("step")
    runStartedOn: str = _renamed(
        "runStartedAt",
        "runStartedOn",
        "When the first run in flight began, else the latest run, as ISO 8601 text; empty before any run.",
    )
    runCount: int = _job("runCount")
    failureShare: float | None = _job("failureShare")


class JobRunV1(_Api):
    """One run in a job's Runs list; a live run has no `endedOn`."""

    key: str = Field(description="The run's id.")
    status: RunStatus = Field(description="How the run stands, or how it ended.")
    line: str = Field(
        description="What the run says of itself: the task, pull request, commit, step, attempt and failure it names; "
        "empty when it names none."
    )
    url: str = Field(description="The run's page at the scheduler that ran it; empty when it has none.")
    live: bool = Field(description="Whether the run is running or queued now.")
    startedOn: float | None = _renamed(
        "startedAt", "startedOn", "When the run started, in epoch seconds; null when no time was reported."
    )
    endedOn: float | None = _renamed(
        "endedAt", "endedOn", "When the run ended, in epoch seconds; null while it is live."
    )


class JobBodyV1(JobItemV1):
    """The `FULL` view of a job: the item with its runs and its last day's 95th percentile duration."""

    active: list[ActiveRunV1] | None = Field(
        None, description="Every run of it running or queued now; null when none is."
    )
    failed: list[RecentRunV1] | None = Field(
        None, description="Its newest failed runs, newest first; null when none failed."
    )
    closed: list[RecentRunV1] | None = Field(
        None, description="Its newest finished runs, however they ended, newest first; null when none has."
    )
    runs: list[JobRunV1] = Field(
        description="Its live runs and its finished ones as one list, each a line to show; empty before any run."
    )
    p95Seconds: float | None = Field(
        description="The seconds 95 of 100 of its runs in the last 24 hours finished within; null when none finished."
    )


class TiedJobV1(_Api):
    name: str = Field(description="The job's name, as `<instance>/<workflow>`.")
    status: RunStatus = Field(description="How its latest run stands, or how it ended.")
    finishedOn: str = _renamed(
        "finishedAt", "finishedOn", "When its latest run ended, as ISO 8601 text; empty while none has."
    )


class JobRowV1(_Api):
    """One job as its row draws it; `startedOn` and `finishedOn` epoch seconds, 0 for a job that has not run."""

    name: str = _job("name")
    domain: str = Field(description="The name of the domain it is in; `Other` when the config puts it in none.")
    process: str | None = Field(
        description="The process of that domain it is in; `Other` when it is in none of them, and null when the domain "
        "has none."
    )
    phase: JobPhase = _job("phase")
    group: str = Field(description="The adapter instance that lists it: the part of its name before the `/`.")
    note: str = _job("note")
    steps: dict[str, RunStatus] = _job("stepStatus")
    startedOn: float = _renamed(
        "startedAt",
        "startedOn",
        "When the first run in flight began, else the latest run, in epoch seconds; 0 before any run.",
    )
    finishedOn: float = _renamed(
        "finishedAt", "finishedOn", "When the latest run ended, in epoch seconds; 0 while none has."
    )
    step: str = _job("step")
    facts: JobFacts = Field(description="Its schedule and what its last 24 hours of runs came to.")
    job: JobItemV1 = Field(description="The job as the list answers it.")


class DocsV1(_Api):
    docs: list[DocRecordV1 | DocSummaryV1] = Field(
        description="This page's docs, each in the `view` asked for; empty when the filter keeps none."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many docs the filter keeps, over every page.")


class MilestonesV1(_Api):
    milestones: list[MilestoneV1] = Field(description="This page's milestones; empty when the filter keeps none.")
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many milestones the filter keeps, over every page.")


class MachinesV1(_Api):
    machines: list[MachineRecord | MachineRow] = Field(
        description="This page's machines, each in the `view` asked for, by name; empty when the filter keeps none."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many machines the filter keeps, over every page.")


class PoliciesV1(_Api):
    policies: list[PolicyV1] = Field(description="This page's policies, by name; empty when the filter keeps none.")
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many policies the filter keeps, over every page.")


class JobsV1(_Api):
    """One page of the jobs active or run in the last 24 hours, with what the Jobs page draws beside them."""

    jobs: list[JobBodyV1 | JobItemV1] = Field(
        description="This page's jobs, each in the `view` asked for; empty when the filter keeps none."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many jobs the filter keeps, over every page.")
    position: int = Field(description="The stream position the page was read at.")
    workflows: list[str] = Field(
        description="Every workflow the runs adapters report, listed or not, as `<instance>/<workflow>`."
    )
    tied: list[TiedJobV1] = Field(
        description="The jobs that write a Board event, or are cued by one, and are not listed; empty when none is."
    )
    error: str | None = Field(description=_ERROR)
    domains: list[Domain] = Field(description="The domains the config groups the jobs in; empty when it has none.")
    cues: list[Cue] = Field(description="The jobs a Board event sets off; empty when none is.")
    pools: list[Pool] = Field(
        description="The pools that limit how many jobs run at once, each named `<instance>/<pool>`; empty when none."
    )


class JobsChangeV1(_Api):
    """One change of the jobs: the rows of the jobs it changed, whole, the pools and the scheduler's error."""

    position: int = Field(description="The change's stream position: a stream opened from it starts after it.")
    rows: list[JobRowV1] = Field(description="The jobs that changed, each whole; empty when only the rest did.")
    pools: list[Pool] = Field(description="Every pool as it now stands; empty beside an `error` that came alone.")
    error: str | None = Field(description=_ERROR)


class MachineRowV1(RowFieldsV1):
    """A machine row as the machine's rows list it: no trail, which is read from its task's rows."""


class MachineRowsV1(_Api):
    """One page of a machine's rows, none with a trail."""

    position: int = Field(description="The stream position the rows were read at.")
    rows: list[MachineRowV1] = Field(description="This page's rows; empty when the filter keeps none.")
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many rows the filter keeps, over every page.")


class MachineRowCountV1(_Api):
    machine: str = Field(description="The machine's name.")
    state: str = Field(description="The id of the machine's state the rows are in.")
    count: int = Field(description="How many rows are in that state now.")
    runs: int = Field(description="How many of `count` are runs of no Task.")


class MachineRowCountsV1(_Api):
    """How many rows sit in each state of each machine read."""

    position: int = Field(description="The stream position the rows were counted at.")
    counts: list[MachineRowCountV1] = Field(
        description="This page's counts, one for each machine and state that holds a row; empty when none does."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many counts there are, over every page.")


class MachineStateCountV1(_Api):
    machine: str = Field(description="The machine's name.")
    state: str = Field(description="The id of the machine's state.")
    count: int = Field(description="How many things are in that state now.")
    runs: int = Field(description="How many of `count` are no task's.")


class MachineStateCountsV1(_Api):
    """How many things are in each state of each machine."""

    position: int = Field(description="The stream position they were counted at.")
    counts: list[MachineStateCountV1] = Field(
        description="This page's counts, one for each machine and state that holds a thing; empty when none does."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many counts there are, over every page.")


class MachineHistoryEntryV1(_Api):
    """One event a machine recorded of one thing, and the move it made."""

    machine: str = Field(description="The name of the machine that recorded it.")
    key: str = Field(description="The task's key, or the thing's own id where there is no task.")
    taskId: UUID | None = Field(description="The task's id; null for a thing that is no task.")
    from_: str | None = Field(
        alias="from", description="The id of the state it was in before; null when no earlier state is kept."
    )
    to: str | None = Field(
        description="The id of the state the event left it in, the same as `from` when it moved nothing; null when none "
        "was recorded."
    )
    event: str = Field(description="The event's name.")
    by: str | None = Field(description="Who sent the event; null when that was not recorded.")
    occurredOn: AwareDatetime = Field(description="When it happened.")
    latest: bool = Field(description="Whether it is the thing's newest entry in this machine: where it is now.")
    final: bool = Field(description="Whether `to` is a final state of the machine.")


class MachineHistoryV1(_Api):
    """One page of what happened in a machine, newest first."""

    position: int = Field(description="The stream position the history was read at.")
    history: list[MachineHistoryEntryV1] = Field(
        description="This page's entries, newest first; empty when the filter keeps none."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(
        description="How many entries the filter keeps, over every page. An estimate for `latest=true` with no "
        "filter beside it but `final=true` or `occurredOn`, across every machine: it counts the things that are somewhere now, and "
        "a few of those keep no entry. With `final=true` it can read a few percent high, and more over events recorded "
        "before StarPulse stored an event's state. An empty `nextPageToken`, never this count, says a page is the last."
    )


class KeyedItemV1(_Api):
    key: str = Field(description="Never changes once used.")
    label: str = Field(description="What people see; may change.")
    retired: bool = Field(description="Dropped from the list and kept for history.")


class RoleListV1(_Api):
    """The owner's roles: the listed ones in their order, then the dropped ones."""

    roles: list[KeyedItemV1] = Field(description="The roles; empty when none was ever applied.")
    items: list[KeyedItemV1] = _old_items("roles")
    version: int = Field(description="One more after each apply.")


class TaskTypeListV1(_Api):
    """The owner's task types: the listed ones in their order, then the dropped ones."""

    taskTypes: list[KeyedItemV1] = Field(description="The types; empty when none was ever applied.")
    items: list[KeyedItemV1] = _old_items("taskTypes")
    version: int = Field(description="One more after each apply.")


class KeyedItemWriteV1(_Request):
    key: str = Field(min_length=1)
    label: str = Field(min_length=1)


def distinct_keys(listed: Sequence[KeyedItemWriteV1]) -> list[str]:
    """The keys of `listed`, a `ValueError` when it names one twice or two that read as one name."""
    keys = [item.key for item in listed]
    if len(set(keys)) != len(keys):
        raise ValueError("a list names a key once")
    if pair := clash(keys):
        raise ValueError(f"{pair[0]} and {pair[1]} read as one name: keep one")
    return keys


def _unflagged(listed: Sequence[KeyedItemWriteV1]) -> None:
    if flagged := next((key for key in distinct_keys(listed) if key in ("initial", "final")), None):
        raise ValueError(f"{flagged} is what a state's flag gives it, so no list names it")


class RoleListWriteV1(_Request):
    """The roles as they are applied: whole, in their order."""

    model_config = _takes_items("roles")
    roles: list[KeyedItemWriteV1] = _or_items("roles")
    requestId: RequestId = None

    @model_validator(mode="after")
    def _keys(self) -> Self:
        _unflagged(self.roles)
        return self


class TaskTypeListWriteV1(_Request):
    """The task types as they are applied: whole, in their order."""

    model_config = _takes_items("taskTypes")
    taskTypes: list[KeyedItemWriteV1] = _or_items("taskTypes")
    requestId: RequestId = None

    @model_validator(mode="after")
    def _keys(self) -> Self:
        _unflagged(self.taskTypes)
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


class HistoryRequestV1(_Request):
    """The query of `GET /api/v1/machines/{name}/history`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""


class AlertOwnerTaskV1(_Api):
    """An alert and an open task that answers it."""

    alert: str = Field(description="The alert's name, the owner label with its configured prefix removed.")
    taskId: UUID = Field(description="The task that answers it.")
    key: str = Field(description="The task's key, such as TASK-1.")
    title: str = Field(description="The task's title.")
    state: str = Field(description="The lane the task is in, by state id.")
    createdOn: AwareDatetime = Field(description="When the task was filed.")


class AlertOwnerTaskListV1(_Api):
    """A page of the open tasks that answer an alert, by alert then key."""

    items: list[AlertOwnerTaskV1] = Field(
        description="This page's pairs of an alert and a task; empty when no open task answers an alert."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many such pairs there are, over every page.")


class AlertOwnerTaskListRequestV1(_Request):
    """The query of `GET /api/v1/alertOwnerTasks`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
