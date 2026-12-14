# Each class narrows `code` to its own literal, which OpenAPI tells a status's causes apart by.
# ty: ignore[incompatible-attribute-override, incompatible-mutable-override]
"""The bodies a route answers with when it refuses: one class per status, and under it one per cause. A cause states
its `code` and typed fields, and renders `error` from them; nothing parses `error`."""

from typing import Any, ClassVar, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from starpulse.contracts.api._base import _Api
from starpulse.contracts.tool_arguments import FieldFault


def _always_sent(schema: dict[str, Any]) -> None:
    schema["required"] = sorted({*schema.get("required", []), "code", "error"})


class ApiError(_Api):
    """Every refusal: its cause's `code` and what went wrong. A 422 for a body its request model refuses also names that
    `model` and the JSON `schema` a valid value of the refused field meets."""

    model_config = ConfigDict(json_schema_extra=_always_sent)
    status: ClassVar[int]

    code: str = "refused"
    error: str = ""
    model: str | None = None
    field_schema: dict[str, Any] | None = Field(None, alias="schema")

    @model_validator(mode="after")
    def _sent(self) -> Self:
        # assigned even when unchanged: the routes dump with `exclude_unset`, so an assignment is what sends them
        self.code, self.error = self.code, self.error if "error" in self.model_fields_set else self._message()
        return self

    def _message(self) -> str:
        raise ValueError("a refusal with no cause states its `error`")

    def refused(self) -> Refusal:
        """This refusal, to raise."""
        return Refusal(self.status, self)


class SkillRefusal(ApiError):
    """A refusal a skill satisfies: the skill that produces what the guard needs. A refused create the server searched
    for duplicates also carries that search's record, which names the open candidates."""

    skill: str
    duplicateSearch: str | None = None


class BadRequest(ApiError):
    """A 400: a request the server cannot act on."""

    status: ClassVar[int] = 400
    code: Literal["bad_request"] = "bad_request"


class SkillBadRequest(SkillRefusal, BadRequest):
    """A 400 a skill satisfies."""

    code: Literal["skill_needed"] = "skill_needed"


class MissingReason(BadRequest):
    """A park on the operator with no reason."""

    code: Literal["missing_reason"] = "missing_reason"

    def _message(self) -> str:
        return "operator needs the reason, in text, that only the operator can clear"


class NoHarness(BadRequest):
    """A start naming no harness."""

    code: Literal["no_harness"] = "no_harness"

    def _message(self) -> str:
        return "harness must be a non-empty name from agent-harnesses.toml"


class UnknownStartMode(BadRequest):
    """A start in a mode no session runs in."""

    code: Literal["unknown_start_mode"] = "unknown_start_mode"

    def _message(self) -> str:
        return 'mode must be "interactive" or "headless"'


class ReasonWithoutDone(BadRequest):
    """A reason sent with a move to another lane than Done."""

    code: Literal["reason_without_done"] = "reason_without_done"

    def _message(self) -> str:
        return "a reason goes only with a move to Done"


class NotEditable(BadRequest):
    """An edit of a field the task does not hold."""

    code: Literal["not_editable"] = "not_editable"
    task: str
    field: str

    def _message(self) -> str:
        return f"{self.field} is not an editable field of {self.task}"


class NoBase(BadRequest):
    """An edit that does not name the value it changes from."""

    code: Literal["no_base"] = "no_base"
    field: str

    def _message(self) -> str:
        return f"the edit has no base for {self.field}"


class EmptyPatch(BadRequest):
    """A patch with no change and no comment."""

    code: Literal["empty_patch"] = "empty_patch"

    def _message(self) -> str:
        return 'a patch needs {"base": {...}, "changes": {...}} or a "comment"'


class ReopenWithOthers(BadRequest):
    """A reopen that changes more than a reopen may."""

    code: Literal["reopen_with_others"] = "reopen_with_others"

    def _message(self) -> str:
        return "a reopen changes only `status`, and `archived` when it was archived"


class Unauthorized(ApiError):
    """A 401: a push whose bearer token is missing or wrong."""

    status: ClassVar[int] = 401
    code: Literal["unauthorized"] = "unauthorized"


class Forbidden(ApiError):
    """A 403: a write from a source that may not write, or another web page."""

    status: ClassVar[int] = 403
    code: Literal["forbidden"] = "forbidden"


class MoveRequestRefused(Forbidden):
    """A session asking for a move it may not request."""

    code: Literal["move_request_refused"] = "move_request_refused"

    def _message(self) -> str:
        return "a session asks for a move only to hand a Waiting task back to Ready"


class NotFound(ApiError):
    """A 404: the record the route names does not exist."""

    status: ClassVar[int] = 404
    code: Literal["not_found"] = "not_found"


class NotARecord(NotFound):
    """A 404: `ref` names no `noun`, open or archived."""

    code: Literal["not_a_record"] = "not_a_record"
    noun: str
    ref: str

    def _message(self) -> str:
        return f"{self.ref} is not a {self.noun}"


class NotOpen(NotFound):
    """A 404: `ref` names no open `noun`."""

    code: Literal["not_open"] = "not_open"
    noun: str
    ref: str

    def _message(self) -> str:
        return f"{self.ref} is not an open {self.noun}"


class NoRecord(NotFound):
    """A task with no record to read."""

    code: Literal["no_record"] = "no_record"
    task: str

    def _message(self) -> str:
        return f"{self.task} has no record to read"


class NoSessionStart(NotFound):
    """A start on a deployment with no session-start service."""

    code: Literal["no_session_start"] = "no_session_start"

    def _message(self) -> str:
        return "no session-start service is configured (session_start_url)"


class Conflict(ApiError):
    """A 409: a request the state of the board refuses."""

    status: ClassVar[int] = 409
    code: Literal["conflict"] = "conflict"


class SkillConflict(SkillRefusal, Conflict):
    """A 409 a skill satisfies."""

    code: Literal["skill_conflict"] = "skill_conflict"


class StaleEdit(Conflict):
    """An edit refused because a field changed since the page read it: those fields with their current values."""

    code: Literal["stale_edit"] = "stale_edit"
    ident: str | None = None
    opened: str | None = None
    answered: str | None = None
    stale: list[str]
    current: dict[str, Any]

    def _message(self) -> str:
        if self.opened is not None:
            return f"{self.opened} changed since it was opened: {', '.join(self.stale)}"
        if self.answered is not None:
            return f"{self.answered} no longer stores the ask this answer answers"
        if self.ident is None:
            return super()._message()
        return f"{self.ident} changed since you read its {', '.join(self.stale)}: read it again"


class NotLive(Conflict):
    """A dispatch refused because no harness confirms the session live: that session, which a caller may replace."""

    code: Literal["not_live"] = "not_live"
    task: str | None = None
    not_live: str

    def _message(self) -> str:
        if self.task is None:
            return super()._message()
        return f"{self.not_live} is not a session its harness confirms live: only a running session holds {self.task}"


class AskRepeated(Conflict):
    """An ask the operator has already answered, with the answer's `evidence`."""

    code: Literal["ask_repeated"] = "ask_repeated"
    evidence: str

    def _message(self) -> str:
        return f"this ask is already recorded on the task; act on its answer: {self.evidence}"


class StartedNotReady(Conflict):
    """A move into Ready of a task that was started."""

    code: Literal["started_not_ready"] = "started_not_ready"
    task: str

    def _message(self) -> str:
        only = f"{self.task} was started, and Ready holds only new work"
        return f"{only}: move it to In Progress or Needs attention"


class NoSuchMove(Conflict):
    """A move the machine does not offer from the task's state, with those it does."""

    code: Literal["no_such_move"] = "no_such_move"
    task: str
    state: str
    column: str
    moves: list[str]

    def _message(self) -> str:
        offered = f"its moves are {', '.join(self.moves)}" if self.moves else "it has no moves"
        return f"{self.task} cannot move from {self.state} to {self.column}: {offered}"


class CloseNotAllowed(Conflict):
    """A close with a reason by a role the board's `policy.close_with_reason` does not name."""

    code: Literal["close_not_allowed"] = "close_not_allowed"
    task: str
    allowed: list[str]
    role: str

    def _message(self) -> str:
        named = ", ".join(self.allowed) or "no one"
        only = f"a close of {self.task} with a reason is for {named} (its board's policy.close_with_reason): "
        return f"{only}this write is {self.role or 'no named role'}"


class RemoteControlClaim(Conflict):
    """A claim by a project-thread session; a started task names another way on."""

    code: Literal["remote_control_claim"] = "remote_control_claim"
    task: str
    session: str
    started: bool

    def _message(self) -> str:
        way = (
            "it was started: from Waiting move it to In Progress and the task actor resumes its session, "
            "from any other lane the operator moves it"
            if self.started
            else "file it Ready and the scheduler dispatches a VM session, which can then claim it"
        )
        only = f"{self.session} is a Remote Control project-thread session"
        return f"{only}, and only a board-dispatched session claims {self.task}: {way}"


class SessionHolds(Conflict):
    """A session that already holds another task In Progress."""

    code: Literal["session_holds"] = "session_holds"
    task: str
    holds: str

    def _message(self) -> str:
        held = f"this session already holds {self.holds} In Progress"
        return f"{held}: park it, defer it or finish it before dispatching to {self.task}"


class TaskFrozen(Conflict):
    """A dispatch to a frozen task."""

    code: Literal["task_frozen"] = "task_frozen"
    task: str
    by: str
    reason: str

    def _message(self) -> str:
        why = f"{self.task} is frozen by {self.by}: {self.reason}"
        return f"{why}; it takes no dispatch until they or the operator lift the freeze"


class NotDispatchable(Conflict):
    """A dispatch to a task in a lane that takes none."""

    code: Literal["not_dispatchable"] = "not_dispatchable"
    task: str
    state: str

    def _message(self) -> str:
        only = (
            "a session is dispatched only to a Ready, Needs attention or In Progress task, or a Review one it resumes"
        )
        return f"{self.task} is in {self.state}: {only}"


class AlreadyHeld(Conflict):
    """A dispatch to a task another session holds."""

    code: Literal["already_held"] = "already_held"
    task: str
    holder: str

    def _message(self) -> str:
        return f"{self.task} is already In Progress, held by {self.holder}"


class StartHeld(Conflict):
    """A start on a task whose holder has not ended."""

    code: Literal["start_held"] = "start_held"
    task: str
    holder: str

    def _message(self) -> str:
        only = "a session starts an In Progress task only once its holder's session ended"
        return f"{self.task} is held by {self.holder}: {only}"


class NotStartable(Conflict):
    """A start on a task outside the startable lanes."""

    code: Literal["not_startable"] = "not_startable"
    task: str
    state: str
    startable: list[str]

    def _message(self) -> str:
        names = " or ".join(filter(None, [", ".join(self.startable[:-1]), *self.startable[-1:]]))
        return f"{self.task} is in {self.state}: a session starts only a {names} task"


class StartBlocked(Conflict):
    """A start on a task with open dependencies; `returns_to` is the lane the task actor moves it back to."""

    code: Literal["start_blocked"] = "start_blocked"
    task: str
    state: str
    open: list[str]
    returns_to: str | None

    def _message(self) -> str:
        on = f"{self.task} is in {self.state} on {', '.join(self.open)}"
        if self.returns_to is None:
            return f"{on}: it starts once that is done"
        return f"{on}: the task actor returns it to {self.returns_to}"


class StartAwaitsEvent(Conflict):
    """A start on a Waiting task whose Start Criteria are unmet."""

    code: Literal["start_awaits_event"] = "start_awaits_event"
    task: str
    state: str
    waits: list[str]

    def _message(self) -> str:
        return f"{self.task} is in {self.state} until {' or '.join(self.waits)}: it starts once the event arrives"


class UnknownHarness(Conflict):
    """A start on a harness the deployment does not configure."""

    code: Literal["unknown_harness"] = "unknown_harness"
    harness: str

    def _message(self) -> str:
        return f"{self.harness} is not a configured harness"


class HarnessCannotStart(Conflict):
    """A start on a harness that starts no session, with the reason it gives."""

    code: Literal["harness_cannot_start"] = "harness_cannot_start"
    harness: str
    reason: str

    def _message(self) -> str:
        return self.reason or f"{self.harness} cannot start a session"


class UnfreezeRefused(Conflict):
    """A request to lift a freeze that the freeze does not allow."""

    code: Literal["unfreeze_refused"] = "unfreeze_refused"
    task: str
    reason: str

    def _message(self) -> str:
        return self.reason


class WorkShipped(Conflict):
    """A reopen of a task whose pull request merged."""

    code: Literal["work_shipped"] = "work_shipped"
    task: str

    def _message(self) -> str:
        return f"{self.task} has a merged pull request: its work shipped"


class UnclaimableLane(Conflict):
    """A claim on a task no dispatch would take."""

    code: Literal["unclaimable_lane"] = "unclaimable_lane"

    def _message(self) -> str:
        return "a claim takes a task filed Ready, Needs attention or In Progress, on a board with a Ready lane"


class UncreatedRef(Conflict):
    """A batch create depending on a label no earlier op created."""

    code: Literal["uncreated_ref"] = "uncreated_ref"
    missing: list[str]

    def _message(self) -> str:
        return f"depends on {', '.join(self.missing)}, which no earlier task in the batch created"


class NoBlocks(Conflict):
    """A create with `blocks` on a board that cannot check them."""

    code: Literal["no_blocks"] = "no_blocks"

    def _message(self) -> str:
        return "this board takes no blocks: it has no feed to check the blocked tasks against"


class SessionClaimed(Conflict):
    """A second claim by one session in a batch."""

    code: Literal["session_claimed"] = "session_claimed"
    session: str

    def _message(self) -> str:
        return f"a session claims one task: an earlier op of this batch claimed one for {self.session}"


class OnlyDoneReopens(Conflict):
    """A restore that also moves the task."""

    code: Literal["only_done_reopens"] = "only_done_reopens"
    task: str
    lanes: list[str]

    def _message(self) -> str:
        return f"only a Done task reopens, into {' or '.join(self.lanes)}: {self.task} does not"


class Gone(ApiError):
    """A 410: the stream position the client resumes from is no longer held, so it reads the collection again."""

    status: ClassVar[int] = 410
    code: Literal["REREAD"]


class TooLarge(ApiError):
    """A 413: a body over the limit of the route."""

    status: ClassVar[int] = 413
    code: Literal["too_large"] = "too_large"


class UnsupportedMedia(ApiError):
    """A 415: a write whose content type is not JSON."""

    status: ClassVar[int] = 415
    code: Literal["unsupported_media"] = "unsupported_media"


class Unprocessable(ApiError):
    """A 422: a body its request model, or the store, refuses. A fault of the body's shape lists each `detail`."""

    status: ClassVar[int] = 422
    code: Literal["unprocessable"] = "unprocessable"
    detail: list[FieldFault] | None = None


class InvalidBody(Unprocessable):
    """A 422: a body its request model refuses, worded by its first fault."""

    code: Literal["invalid_body"] = "invalid_body"
    detail: list[FieldFault] = Field(min_length=1)
    model: str

    def _message(self) -> str:
        fault = self.detail[0]
        where = ".".join(str(part) for part in fault.loc)
        return f"invalid request: {where + ': ' if where else ''}{fault.msg}"


class StaleClient(_Api):
    """The commit a client older than the served release sent, "" when it sent none, and the release's."""

    client: str
    served: str


class UnknownField(InvalidBody):
    """A 422 for a key the route does not take: the key, those it `accepts`, and the client when it is a stale one."""

    code: Literal["unknown_field"] = "unknown_field"
    field: str
    accepts: list[str]
    client_stale: StaleClient | None = None

    def _message(self) -> str:
        msg = next(fault.msg for fault in self.detail if fault.type == "extra_forbidden")
        if (stale := self.client_stale) is None:
            return f"invalid request: {self.field}: {msg}"
        sent = f"commit {stale.client[:10]}" if stale.client else "no commit"
        older = f"This client ({sent}) is older than the served release ({stale.served[:10]}): rebase onto it."
        return f"invalid request: {self.field}: {msg}. {older}"


class Unimplemented(ApiError):
    """A 501: a deployment that does not offer the route."""

    status: ClassVar[int] = 501
    code: Literal["unimplemented"] = "unimplemented"


class NoDispatchEvents(Unimplemented):
    """A dispatch on a deployment that publishes none; `claim` is set when a create asked for it."""

    code: Literal["no_dispatch_events"] = "no_dispatch_events"
    claim: bool

    def _message(self) -> str:
        only = "this deployment publishes no dispatch events"
        return f"{only}, so a create takes no claim" if self.claim else only


class BadGateway(ApiError):
    """A 502: a service the write relies on refused it."""

    status: ClassVar[int] = 502
    code: Literal["bad_gateway"] = "bad_gateway"


class DispatchNotAppended(BadGateway):
    """A dispatch the event log did not append."""

    code: Literal["dispatch_not_appended"] = "dispatch_not_appended"
    task: str
    session: str

    def _message(self) -> str:
        return f"the event log refused the dispatch of {self.session} to {self.task}: dispatch again"


class StartFailed(BadGateway):
    """A session the start service could not start, with its reason."""

    code: Literal["start_failed"] = "start_failed"
    reason: str

    def _message(self) -> str:
        return self.reason


class NotPinned(BadGateway):
    """A started session that was not pinned to its task."""

    code: Literal["not_pinned"] = "not_pinned"
    task: str
    session: str

    def _message(self) -> str:
        return f"{self.task} is running at {self.session} but was not pinned: start again"


class Unavailable(ApiError):
    """A 503: the board cannot take the write now; send it again after `Retry-After` seconds."""

    status: ClassVar[int] = 503
    code: Literal["unavailable"] = "unavailable"


class DatabaseLocked(Unavailable):
    """A write refused by a locked database, with what holds the lock where known."""

    code: Literal["database_locked"] = "database_locked"
    holders: list[str]

    def _message(self) -> str:
        held = "".join(f" ({holder})" for holder in self.holders)
        return f"the database is locked{held}; send the create again"


#: The refusals of each status, the plain one first then each cause. Every write route declares these; a read declares
#: its 4xx ones together.
REFUSED: dict[int, tuple[type[ApiError], ...]] = {
    400: (
        BadRequest,
        SkillBadRequest,
        MissingReason,
        NoHarness,
        UnknownStartMode,
        ReasonWithoutDone,
        NotEditable,
        NoBase,
        EmptyPatch,
        ReopenWithOthers,
    ),
    401: (Unauthorized,),
    403: (Forbidden, MoveRequestRefused),
    404: (NotFound, NotARecord, NotOpen, NoRecord, NoSessionStart),
    409: (
        Conflict,
        SkillConflict,
        StaleEdit,
        NotLive,
        AskRepeated,
        StartedNotReady,
        NoSuchMove,
        CloseNotAllowed,
        RemoteControlClaim,
        SessionHolds,
        TaskFrozen,
        NotDispatchable,
        AlreadyHeld,
        StartHeld,
        NotStartable,
        StartBlocked,
        StartAwaitsEvent,
        UnknownHarness,
        HarnessCannotStart,
        UnfreezeRefused,
        WorkShipped,
        UnclaimableLane,
        UncreatedRef,
        NoBlocks,
        SessionClaimed,
        OnlyDoneReopens,
    ),
    413: (TooLarge,),
    415: (UnsupportedMedia,),
    422: (Unprocessable, InvalidBody, UnknownField),
    501: (Unimplemented, NoDispatchEvents),
    502: (BadGateway, DispatchNotAppended, StartFailed, NotPinned),
    503: (Unavailable, DatabaseLocked),
}

#: The causes `refusal` picks by the fields a body carries; any other is raised as its class.
_SNIFFED = (SkillBadRequest, SkillConflict, StaleEdit, NotLive)


def _named(model: type[ApiError]) -> set[str]:
    return {name for name, field in model.model_fields.items() if field.is_required()}


class Refusal(Exception):
    """A write refused: the `model` its body is answered with under `status`, any `headers` its status calls for, and
    whether the connection closes."""

    def __init__(self, status: int, model: ApiError, close: bool = False) -> None:
        super().__init__(status)
        self.status, self.model, self.close = status, model, close
        self.headers: dict[str, str] = {}


def refusal(status: int, body: dict[str, Any], close: bool = False) -> Refusal:
    """The `Refusal` of `status` with `body`, as the model of that status naming the most of `body` (`ApiError` where
    the status has none). For a site whose cause has no class yet."""
    plain, *causes = REFUSED.get(status, (ApiError,))
    model = next((m for m in reversed(causes) if m in _SNIFFED and _named(m) <= body.keys()), plain)
    return Refusal(status, model.model_validate(body), close)
