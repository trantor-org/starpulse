"""Docs, milestones, machines, policies, jobs and machine rows as `/api/v1` answers them: camelCase names, a time ending
in `On`, and each list's records under the resource's name."""

from typing import Annotated, Any
from uuid import UUID

from pydantic import AliasChoices, AwareDatetime, Field

from starpulse.contracts.adapters import ActiveRun, Pool, RecentRun, Rerun, RunStatus, Step
from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.api.dto.cue import Cue
from starpulse.contracts.api.dto.dag import Domain, JobFacts, JobPhase
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.pages import MachineRow
from starpulse.contracts.api.dto.policy_definition import (
    ClosePullRequestsAction,
    Condition,
    CreateTaskAction,
    Expression,
    FactHook,
    MergePullRequestsAction,
    OpenIncidentAction,
    PauseSessionAction,
    PostEventAction,
    PostPullRequestStatusAction,
    Refusal,
    ResumeSessionAction,
    RunCommandAction,
    SendMessageAction,
    SetTaskFieldAction,
    StartSessionAction,
    StopSessionAction,
    TaskChangeHook,
    Text,
    TransitionHook,
    WriteHook,
)
from starpulse.contracts.api.dto.task_detail import DetailMachineTask
from starpulse.contracts.api.dto.v1_tasks import View
from starpulse.contracts.classification import Kind
from starpulse.contracts.task_events import StartCriteria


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


class ClosePullRequestsActionV1(ClosePullRequestsAction):
    drafts_only: bool = Field(False, alias="draftsOnly")


class CreateTaskActionV1(CreateTaskAction):
    task_kind: Kind = Field(alias="taskKind")
    start_criteria: StartCriteria = Field(default_factory=list, alias="startCriteria")


class PostEventActionV1(PostEventAction):
    wake_holder: bool = Field(True, alias="wakeHolder")


class RefusalV1(Refusal):
    unless_actor: list[Text] = Field(default_factory=list, alias="unlessActor")


class BindingV1(_Api):
    """A `Binding`, its action's and refusal's fields in camelCase."""

    name: Text
    hook: Annotated[TransitionHook | TaskChangeHook | FactHook | WriteHook, Field(discriminator="point")]
    condition: Condition | Expression | None = None
    action: (
        Annotated[
            SendMessageAction
            | StartSessionAction
            | PostEventActionV1
            | SetTaskFieldAction
            | OpenIncidentAction
            | PauseSessionAction
            | ResumeSessionAction
            | StopSessionAction
            | PostPullRequestStatusAction
            | ClosePullRequestsActionV1
            | MergePullRequestsAction
            | RunCommandAction
            | CreateTaskActionV1,
            Field(discriminator="kind"),
        ]
        | None
    ) = None
    refuse: RefusalV1 | None = None


class PolicyV1(_Api):
    """A policy as the version that governs holds it; `BASIC` and `FULL` hold the same."""

    id: str
    name: str
    on: bool
    requires: list[str] | None = None
    missing: list[str] | None = None
    bindings: list[BindingV1]
    version: str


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


class MachineRowV1(DetailMachineTask):
    task: _Uuid | None = _task_id()


class MachineRowsV1(_Api):
    """One page of a machine's rows, none with a trail."""

    position: int = Field(description="The stream position the rows were read at.")
    rows: list[MachineRowV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int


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
