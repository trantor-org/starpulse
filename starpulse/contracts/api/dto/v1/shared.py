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
from starpulse.contracts.api.dto.report import ReadyComponent
from starpulse.contracts.api.dto.requests import HarnessesRequest
from starpulse.contracts.api.dto.snapshot import Roles
from starpulse.contracts.api.dto.task.graph import SchedulerChange
from starpulse.contracts.requests.refusals import ApiError
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.values.store_values import Ability, Effort, SessionState, UsagePeriod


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
    metadata: dict[str, Any] | None = Field(
        None, description="The facts of this refusal by name, which differ by `reason`; null when it carries none."
    )


class ErrorStatus(_Api):
    """What was refused: the HTTP status, its google.rpc.Code name, the message and the cause."""

    code: int = Field(description="The HTTP status.")
    status: str = Field(description="The google.rpc.Code name of that status, such as `NOT_FOUND`.")
    message: str = Field(description="Why it was refused, in words for a person.")
    details: list[ErrorDetail] = Field(description="The cause for a program to read: always one entry.")


class ErrorResponse(_Api):
    """AIP-193."""

    error: ErrorStatus = Field(description="What was refused and why.")


def error_response(status: int, refusal: ApiError) -> ErrorResponse:
    """`refusal` under `status` as AIP-193 words it: its cause the `reason`, its other fields the `metadata`, camelCase."""
    fields = refusal.__pydantic_serializer__.to_python(refusal, mode="json", by_alias=True, exclude_unset=True)
    reason, message = fields.pop("code").upper(), fields.pop("error")
    metadata = {to_camel(name): value for name, value in fields.items() if value is not None}
    detail = ErrorDetail(reason=reason, metadata=metadata or None)
    return ErrorResponse(
        error=ErrorStatus(
            code=status,
            status=getattr(refusal, "status_name", _STATUS_NAMES[status]),
            message=message,
            details=[detail],
        )
    )


class ReadListV1(_Api):
    """The list read a Template makes."""

    path: str = Field(description="The list's path, such as `/api/v1/tasks`.")
    filter: str | None = Field(None, description="The list's AIP-160 `filter`; left out when the View narrows nothing.")


class TemplateReadsV1(_Api):
    """What one page Template reads: its list and detail reads and the machines its Card's status line shows."""

    template: str = Field(description="The name of the page Template that draws the View.")
    machines: list[str] | None = Field(None, description="Left out when the View names none.")
    read: ReadListV1 = Field(..., alias="list", description="The list read that gives the View its records.")
    detail: str = Field(description="The path that reads one of those records, its id written as `{id}`.")


class BoardStateV1(_Api):
    """A State of the Board machine."""

    id: str = Field(description="The state's id, as a Task's `state` holds it.")
    label: str = Field(description="The name a person reads.")
    ended: bool = Field(
        description="Whether the machine marks this state as an end, final or resting. A Task in it has ended.",
        json_schema_extra={"readOnly": True},
    )


class BoardReadV1(_Api):
    """The prefix of the board's task keys, which State plays which part, its phase machine, its States and the
    Views it declares."""

    taskPrefix: str = Field(
        description="The prefix of the board's task keys (`CAP` in `CAP-12`), as its `task_prefix` sets it."
    )
    roles: Roles = Field(description="Which of the board's States plays which part, by state id.")
    phaseMachine: str | None = Field(
        description="The machine whose states are the phases of a Task in the working State, as the board's "
        "`phase_machine` names it. Null when the board declares none.",
        json_schema_extra={"readOnly": True},
    )
    states: list[BoardStateV1] = Field(
        description="The Board machine's states, in the order the machine lists them.",
        json_schema_extra={"readOnly": True},
    )
    views: dict[str, TemplateReadsV1] = Field(
        ..., description="The Views the board file declares, by name; empty when it declares none."
    )


class HarnessTierV1(HarnessTier):
    """A tier's model and efforts."""

    run_efforts: dict[str, str] | None = Field(
        None,
        alias="runEfforts",
        description="The effort a session for each board effort runs at; omitted when every session runs at its board "
        "effort.",
    )


class HarnessBodyV1(HarnessBody):
    """A harness and its tiers."""

    id: UUID = Field(description="The UUID of its row. Output only.", json_schema_extra={"readOnly": True})
    tiers: dict[str, HarnessTierV1] = Field(description="What each tier runs on this harness, by the tier's name.")
    usage_period: UsagePeriod | None = Field(
        None, alias="usagePeriod", description="How its usage renews; omitted when none is declared."
    )
    reset_day: int | None = Field(
        None,
        alias="resetDay",
        description="The day of the month a monthly period resets on, the last day of a month too short for it; omitted "
        "for any other period.",
    )


class HarnessesV1(Harnesses):
    """The tiers in order and each harness with its models and efforts."""

    harnesses: list[HarnessBodyV1] = Field(description="Every harness the server knows.")
    etag: str = Field("", description="Covers the fields a caller can edit.", json_schema_extra={"readOnly": True})


class HarnessTierRequestV1(HarnessTierRequest):
    """A tier as a PATCH takes it: an unknown key, `run_efforts` among them, is refused."""

    model_config = ConfigDict(extra="forbid", populate_by_name=False)
    run_efforts: dict[str, str] | None = Field(None, alias="runEfforts")


class HarnessBodyRequestV1(HarnessBodyRequest):
    """A harness as a PATCH takes it, whole, as GET answers it."""

    model_config = ConfigDict(extra="forbid", populate_by_name=False)
    id: JsonValue = Field(None, exclude=True, json_schema_extra={"readOnly": True})
    tiers: dict[str, HarnessTierRequestV1]
    usage_period: UsagePeriod | None = Field(None, alias="usagePeriod")
    reset_day: int | None = Field(None, alias="resetDay")


class HarnessesRequestV1(HarnessesRequest):
    """The tier names in order, the selected harness and/or each harness that changes, whole, by name; a harness left out
    keeps its config."""

    harnesses: list[HarnessBodyRequestV1] | None = None
    requestId: RequestId = None


class HarnessModelListRequestV1(_Request):
    """The query of `GET /api/v1/harnesses/{harness}/models`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    view: Literal["BASIC", "FULL"] = "BASIC"


class HarnessModelV1(_Api):
    """The `BASIC` view of a model a harness's own program lists."""

    name: str = Field(..., description="The name a person reads. Output only.", json_schema_extra={"readOnly": True})
    model: str = Field(
        ...,
        description="The id the harness takes for the model, no two alike in one harness's list. Output only.",
        json_schema_extra={"readOnly": True},
    )


class HarnessModelDetailV1(HarnessModelV1):
    """The `FULL` view of a harness's model."""

    models: dict[str, str] | None = Field(
        None,
        description="The model's id for each effort, where the harness holds effort in the id; omitted otherwise. "
        "Output only.",
        json_schema_extra={"readOnly": True},
    )


class HarnessModelsV1(_Api):
    """A page of a harness's models, in the order its program lists them."""

    models: list[HarnessModelV1 | HarnessModelDetailV1] = Field(
        ...,
        description="This page's models, each once; empty when they cannot be read. Output only.",
        json_schema_extra={"readOnly": True},
    )
    nextPageToken: str = Field(description="Empty on the last page. Output only.", json_schema_extra={"readOnly": True})
    totalSize: int = Field(
        ...,
        description="How many models the list has, over every page. Output only.",
        json_schema_extra={"readOnly": True},
    )
    modelsUnread: str | None = Field(
        None,
        description="Why the harness's models cannot be read; omitted when they can. Output only.",
        json_schema_extra={"readOnly": True},
    )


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

    adapters: list[AdapterConfigV1] = Field(description="Every adapter, one never configured included.")
    total: int = Field(description="How many adapters there are.")


class ProfileChangeV1(_Api):
    """One change of a session's model or effort, or a redispatch of it with a new reason."""

    id: UUID = Field(description="The UUID of the change's row. Output only.", json_schema_extra={"readOnly": True})
    previousModel: str | None = Field(None, description="The model before; null when none was known.")
    previousEffort: Effort | None = Field(None, description="The effort before; null when none was known.")
    model: str | None = Field(None, description="The model from then on.")
    effort: Effort | None = Field(None, description="The effort from then on.")
    changedOn: AwareDatetime = Field(description="When the session was seen on it.")
    reason: str = Field(
        description="Why, such as `operator_changed`, `usage_limit` or the words given with the change."
    )


class SessionV1(_Api):
    """A harness session and the task it works."""

    id: UUID = Field(description="The session's UUID, which StarPulse gives it and never changes.")
    replacesId: UUID | None = Field(
        None, description="The record of the session it took the task over from; null when it replaced none."
    )
    dispatchedOn: AwareDatetime | None = Field(None, description="Its newest dispatch; null when none dispatched it.")
    model: str | None = Field(
        None, description="The model it runs on now, as its harness names it; null before either is known."
    )
    effort: Effort | None = Field(None, description="The effort it runs at now; null when its harness recorded none.")
    reason: str | None = Field(None, description="Why it started; null for a session the board drove no start of.")
    profileChanges: list[ProfileChangeV1] = Field(
        [], description="Each change of its model or effort, oldest first.", json_schema_extra={"readOnly": True}
    )
    offDefault: bool = Field(
        False,
        description="Whether it runs another model or effort than today's default for its task's kind and size, as its "
        "harness maps that default. It is measured against the current matrix, so an edit of the matrix or of the task's "
        "kind or size changes it with no session changing. False with no task or no default.",
        json_schema_extra={"readOnly": True},
    )

    session: str = Field(description="The session's id, as its harness names it: a value external to StarPulse.")
    harness: Harness = Field(description="The program the session runs in, such as `claude-code`.")
    taskId: UUID | None = Field(None, description="The task it is bound to; null when it is bound to none.")
    state: SessionState = Field(description="`stopped` is a session that ended while its task kept it.")
    lastTurnOn: AwareDatetime | None = Field(
        None, description="When it last took a turn; null when its harness has no turn of it to read."
    )
    settledOn: AwareDatetime | None = Field(
        None, description="When it last finished a turn and went idle; null when it never has."
    )
    endedOn: AwareDatetime | None = Field(None, description="When it ended; null while it has not.")
    stopsOn: AwareDatetime | None = Field(
        None,
        description="When StarPulse will stop this session, unless something keeps it open first; null when no stop is "
        "planned.",
    )
    lastHeardOn: AwareDatetime | None = Field(None, description="Never filled: no session holds it.")
    account: str | None = Field(
        None, description="The name of the harness account it runs on; null when none was recorded."
    )
    terminal: str | None = Field(None, description="The terminal adapter and its handle; null in a harness's own app.")
    unreachable: str | None = Field(
        None,
        description="Why StarPulse cannot tell the account the session runs on, so no event reaches it; null while one can, "
        "as far as is known.",
    )
    abilities: list[Ability] = Field(
        [],
        description="What StarPulse can do with a session of its harness: `launch` opens one, `stop` ends it, `freeze` "
        "halts and resumes it, `watch` follows it, `push` sends it a message. Empty when it can do none.",
    )


class SessionsV1(_Api):
    """One page of every harness's sessions and the stream position it was read at."""

    sessions: list[SessionV1] = Field(description="This page's sessions; empty when the filter keeps none.")
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many sessions the filter keeps, over every page.")
    position: int = Field(
        description="The stream position the page was read at: a stream opened from it misses no change."
    )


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

    position: int = Field(description="The stream position the status was read at.")
    status: SchedulerChangeV1 = Field(description="Whether it admits tasks, and what holds them back.")
