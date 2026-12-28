# A subclass narrows a field to its v1 model or renames it on the wire.
# ty: ignore[incompatible-attribute-override, incompatible-mutable-override]
"""The `/api/v1` bodies that word a shared model their own way: camelCase names, times ending in `On`, a reference as
`<table>Id`, a page named after its resource, and AIP-193's refusal. A body that needs none of these is the shared model."""

from typing import Any, ClassVar, Literal, get_args
from uuid import UUID

from pydantic import AwareDatetime, ConfigDict, Field, JsonValue
from pydantic.alias_generators import to_camel

from starpulse.contracts.api._base import RequestId, _Api, _Request
from starpulse.contracts.api.dto.adapters import AdapterConfig
from starpulse.contracts.api.dto.admin import AccountPick, Admin
from starpulse.contracts.api.dto.errors import REFUSED, BadRequest, DeadlineExceeded, Gone, Unavailable
from starpulse.contracts.api.dto.harnesses import (
    HarnessBody,
    HarnessBodyRequest,
    Harnesses,
    HarnessTier,
    HarnessTierRequest,
)
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.report import ReadyComponent
from starpulse.contracts.api.dto.requests import HarnessesRequest
from starpulse.contracts.api.dto.snapshot import Roles
from starpulse.contracts.api.dto.task import Awaiting, Frozen
from starpulse.contracts.api.dto.task_graph import SchedulerChange, StateTime
from starpulse.contracts.api.dto.v1_tasks import TaskSummaryRelV1
from starpulse.contracts.requests.refusals import ApiError
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.tasks.classification import Effort, Model


class MethodNotAllowed(ApiError):
    """A 405: a method the path does not take."""

    status: ClassVar[int] = 405
    code: Literal["method_not_allowed"] = "method_not_allowed"

    def _message(self) -> str:
        return "Method Not Allowed"


class NotReady(Unavailable):
    """A 503: the server cannot serve the board; `components` says which part and why."""

    code: Literal["not_ready"] = "not_ready"
    components: dict[str, ReadyComponent]
    migration: str | None = None

    def _message(self) -> str:
        down = ", ".join(name for name, part in self.components.items() if not part.ready)
        return f"the server is not ready: {down}"


class Internal(ApiError):
    """A 500: the server built a body its contract refuses."""

    status: ClassVar[int] = 500
    code: Literal["internal"] = "internal"

    def _message(self) -> str:
        return "the server built a body its contract refuses"


class InvalidFilter(BadRequest):
    """A `filter` string the list cannot read, and why."""

    code: Literal["invalid_filter"] = "invalid_filter"
    filter: str
    fault: str

    def _message(self) -> str:
        return f"invalid filter {self.filter!r}: {self.fault}"


class InvalidPageToken(BadRequest):
    """A `pageToken` this list did not answer for the same `filter`."""

    code: Literal["invalid_page_token"] = "invalid_page_token"

    def _message(self) -> str:
        return "pageToken is not a nextPageToken of this list and filter: read the first page again"


class InvalidView(BadRequest):
    """A `view` that is neither `BASIC` nor `FULL`."""

    code: Literal["invalid_view"] = "invalid_view"
    view: str

    def _message(self) -> str:
        return f"view takes BASIC or FULL, not {self.view!r}"


_CAUSES = (
    *(cause for causes in REFUSED.values() for cause in causes),
    Gone,
    MethodNotAllowed,
    NotReady,
    Internal,
    DeadlineExceeded,
    InvalidFilter,
    InvalidPageToken,
    InvalidView,
)
#: Every `reason` a refusal can carry.
REASONS = sorted({code.upper() for cause in _CAUSES for code in get_args(cause.model_fields["code"].annotation)})

#: The google.rpc.Code name of each refused HTTP status.
_STATUS_NAMES = {
    400: "INVALID_ARGUMENT",
    401: "UNAUTHENTICATED",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    405: "UNIMPLEMENTED",
    409: "ABORTED",
    410: "FAILED_PRECONDITION",
    413: "INVALID_ARGUMENT",
    415: "INVALID_ARGUMENT",
    422: "INVALID_ARGUMENT",
    500: "INTERNAL",
    501: "UNIMPLEMENTED",
    502: "UNAVAILABLE",
    503: "UNAVAILABLE",
    504: "DEADLINE_EXCEEDED",
}


class ErrorDetail(_Api):
    """The StarPulse cause of a refusal, with the fields that cause carries."""

    reason: str = Field(description="The StarPulse cause.", json_schema_extra={"enum": REASONS})
    metadata: dict[str, Any] | None = None


class ErrorStatus(_Api):
    """What was refused: the HTTP status, its google.rpc.Code name, the message and the cause."""

    code: int = Field(description="The HTTP status.")
    status: str
    message: str
    details: list[ErrorDetail]


class ErrorResponse(_Api):
    """AIP-193."""

    error: ErrorStatus


def error_response(status: int, refusal: ApiError) -> ErrorResponse:
    """`refusal` under `status` as AIP-193 words it: its cause the `reason`, its other fields the `metadata`, camelCase."""
    fields = refusal.__pydantic_serializer__.to_python(refusal, mode="json", by_alias=True, exclude_unset=True)
    reason, message = fields.pop("code").upper(), fields.pop("error")
    metadata = {to_camel(name): value for name, value in fields.items() if value is not None}
    detail = ErrorDetail(reason=reason, metadata=metadata or None)
    return ErrorResponse(
        error=ErrorStatus(code=status, status=_STATUS_NAMES[status], message=message, details=[detail])
    )


class ReadListV1(_Api):
    """The list read a Template makes."""

    path: str
    filter: str | None = Field(None, description="The list's AIP-160 `filter`; left out when the View narrows nothing.")


class TemplateReadsV1(_Api):
    """What one page Template reads: its list and detail reads and the machines its Card's status line shows."""

    template: str
    machines: list[str] | None = Field(None, description="Left out when the View names none.")
    read: ReadListV1 = Field(..., alias="list")
    detail: str


class BoardStateV1(_Api):
    """A State of the Board machine."""

    id: str = Field(description="The state's id, as a Task's `state` holds it.")
    label: str = Field(description="The name a person reads.")
    ended: bool = Field(
        description="Whether the machine marks this state as an end, final or resting. A Task in it has ended.",
        json_schema_extra={"readOnly": True},
    )


class BoardReadV1(_Api):
    """The prefix of the board's task keys, which State plays which part, its States and the Views the board declares."""

    taskPrefix: str = Field(
        description="The prefix of the board's task keys (`CAP` in `CAP-12`), as its `task_prefix` sets it."
    )
    roles: Roles
    states: list[BoardStateV1] = Field(
        description="The Board machine's states, in the order the machine lists them.",
        json_schema_extra={"readOnly": True},
    )
    views: dict[str, TemplateReadsV1] = Field(
        ..., description="The Views the board file declares, by name; empty when it declares none."
    )


class HarnessTierV1(HarnessTier):
    """A tier's model and efforts."""

    run_efforts: dict[str, str] | None = Field(None, alias="runEfforts")
    """The effort a session for each board effort runs at; omitted when every session runs at its board effort."""


class HarnessBodyV1(HarnessBody):
    """A harness and its tiers."""

    tiers: dict[str, HarnessTierV1]


class HarnessesV1(Harnesses):
    """The tiers in order and each harness with its models and efforts."""

    harnesses: list[HarnessBodyV1]
    etag: str = Field("", description="Covers the fields a caller can edit.", json_schema_extra={"readOnly": True})


class HarnessTierRequestV1(HarnessTierRequest):
    """A tier as a PATCH takes it: an unknown key, `run_efforts` among them, is refused."""

    model_config = ConfigDict(extra="forbid", populate_by_name=False)
    run_efforts: dict[str, str] | None = Field(None, alias="runEfforts")


class HarnessBodyRequestV1(HarnessBodyRequest):
    """A harness as a PATCH takes it, whole, as GET answers it."""

    tiers: dict[str, HarnessTierRequestV1]


class HarnessesRequestV1(HarnessesRequest):
    """The tier names in order, the selected harness and/or each harness that changes, whole, by name; a harness left out
    keeps its config."""

    harnesses: list[HarnessBodyRequestV1] | None = None
    requestId: RequestId = None


class AdminV1(Admin):
    """Every setting the Admin view governs."""

    etag: str = Field("", description="Covers the fields a caller can edit.", json_schema_extra={"readOnly": True})


class AccountPickV1(AccountPick):
    """Which account takes the next session."""

    etag: str = Field("", description="Covers the fields a caller can edit.", json_schema_extra={"readOnly": True})


class AdapterConfigV1(AdapterConfig):
    """One adapter as stored: off with no settings for one never configured."""

    etag: str = Field("", description="Covers the fields a caller can edit.", json_schema_extra={"readOnly": True})


class AdapterConfigsV1(_Api):
    """Every adapter the server knows, by name."""

    items: list[AdapterConfigV1]
    total: int


class SessionV1(_Api):
    """A harness session and the task it works."""

    session: str
    harness: Harness
    taskId: UUID | None = None
    state: Literal["working", "settled", "stopped", "ended"] = Field(
        description="`stopped` is a session that ended while its task kept it."
    )
    lastTurnOn: AwareDatetime | None = None
    settledOn: AwareDatetime | None = None
    endedOn: AwareDatetime | None = None
    lastHeardOn: AwareDatetime | None = None
    account: str | None = None
    terminal: str | None = Field(None, description="The terminal adapter and its handle; null in a harness's own app.")
    abilities: list[Literal["launch", "stop", "freeze", "watch", "push"]] = []


class SessionsV1(_Api):
    """One page of every harness's sessions and the stream position it was read at."""

    sessions: list[SessionV1]
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int
    position: int


class SessionListRequestV1(_Request):
    """The query of `GET /api/v1/sessions`; `stream` asks for the event stream, which takes `filter` and no page."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""
    stream: bool = False


class SchedulerChangeV1(SchedulerChange):
    """The scheduler's status: whether it admits tasks and the capacity strip's readings."""

    sampledAt: AwareDatetime | None = Field(
        None, alias="sampledOn", description="When the loop last sampled, null before the first."
    )


class SchedulerReadV1(_Api):
    """The scheduler's status and the stream position it was read at."""

    position: int
    status: SchedulerChangeV1


class StarMapRequestV1(_Request):
    """The query of `GET /api/v1/starMap`."""

    shape: float = Field(gt=0, allow_inf_nan=False, description="The canvas's width over its height.")


class StarMapTaskV1(_Api):
    """What the Star Map's first draw shows of an open task."""

    key: str
    state: str
    model: Model | None
    createdOn: AwareDatetime
    enteredOn: AwareDatetime
    frozen: Frozen | None


class StarMapArchivedTaskV1(_Api):
    """What the Star Map's first draw shows of a task off the board that ended in the last 24 hours."""

    key: str
    state: str
    model: Model | None
    createdOn: AwareDatetime
    completedOn: AwareDatetime | None
    archivedOn: AwareDatetime | None


class StarMapRowV1(_Api):
    """An open task's row on one machine, none with a trail."""

    machine: str
    key: str = Field(description="The task's key, or the run's own id where there is no task.")
    taskId: UUID | None
    state: str
    steps: int
    activeOn: AwareDatetime


class KanbanDependencyV1(_Api):
    """A thing a card's task waits on whose task has not ended."""

    kind: Literal["TASK", "INCIDENT", "OPERATOR"]
    source: str | None
    criterion: int | None = Field(description="The one acceptance criterion waited on; null for the whole task.")
    taskKey: str | None
    done: bool


class KanbanTaskV1(_Api):
    """What a Kanban card shows of a task, each field as `TaskListedV1` answers it."""

    id: UUID
    key: str
    title: str
    state: str
    assignee: str
    milestoneId: UUID | None
    kind: str | None
    timeBudget: float | None
    model: Model | None
    effort: Effort | None
    labels: list[str]
    dependencies: list[KanbanDependencyV1] = Field(description="Those whose task has not ended.")
    createdOn: AwareDatetime
    enteredOn: AwareDatetime
    updatedOn: AwareDatetime
    workable: bool
    awaiting: Awaiting | None
    frozen: Frozen | None
    startCriteria: list[JsonValue] = Field(description="The open event waits alone.")
    pauseReason: str
    rel: TaskSummaryRelV1
    stateTime: StateTime


class KanbanArchivedTaskV1(_Api):
    """What the Kanban counts a task off the board by, one finished in the last 24 hours."""

    key: str
    state: str
    milestoneId: UUID | None
    createdOn: AwareDatetime
    enteredOn: AwareDatetime
    archivedOn: AwareDatetime | None


class KanbanMilestoneV1(_Api):
    """A milestone a task of the answer names."""

    id: UUID
    key: str


class KanbanV1(_Api):
    """What the Kanban's first cards show and nothing else."""

    position: int = Field(description="The stream position all of it was read at.")
    taskPrefix: str
    roles: Roles
    view: TemplateReadsV1 | None = Field(description="The Board's `kanban` View; null when it declares none.")
    machine: MachineRecord | None = Field(
        description="The Board's machine, with no layout levels; null when the server holds no definition of it."
    )
    tasks: list[KanbanTaskV1] = Field(description="The tasks the View keeps that have not ended.")
    finishedTasks: list[KanbanTaskV1] = Field(description="Those done in the last 24 hours and still on the board.")
    archivedTasks: list[KanbanArchivedTaskV1] = Field(description="Those done in the last 24 hours and off the board.")
    milestones: list[KanbanMilestoneV1]


class StarMapV1(_Api):
    """What the Star Map's first draw shows and nothing else."""

    position: int = Field(description="The stream position all of it was read at.")
    taskPrefix: str
    roles: Roles
    tasks: list[StarMapTaskV1]
    archivedTasks: list[StarMapArchivedTaskV1]
    rows: list[StarMapRowV1]
    machines: list[MachineRecord] = Field(
        description="Every machine's definition: the Board's with the layouts nearest `shape`, any other's with none."
    )
