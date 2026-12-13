# Each class narrows `code` to its own literal, which OpenAPI tells a status's causes apart by.
# ty: ignore[incompatible-attribute-override, incompatible-mutable-override]
"""The bodies a route answers with when it refuses: one class per status, and under it one per cause. A cause states
its `code` and typed fields, and renders `error` from them; nothing parses `error`."""

from typing import Any, ClassVar, Literal, Self

from pydantic import ConfigDict, Field, field_validator, model_validator
from pydantic_core import to_jsonable_python

from starpulse.contracts.api._base import _Api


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


class WindowTooLong(ApiError):
    """A level or telemetry window longer than its history, with the history's length."""

    status: ClassVar[int] = 400
    code: Literal["window_too_long"] = "window_too_long"
    history_s: float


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


class Unauthorized(ApiError):
    """A 401: a push whose bearer token is missing or wrong."""

    status: ClassVar[int] = 401
    code: Literal["unauthorized"] = "unauthorized"


class Forbidden(ApiError):
    """A 403: a write from a source that may not write, or another web page."""

    status: ClassVar[int] = 403
    code: Literal["forbidden"] = "forbidden"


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
    stale: list[str]
    current: dict[str, Any]

    def _message(self) -> str:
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


class FieldFault(_Api):
    """One fault of a body as Pydantic reports it: where it is, what is wrong, the kind of fault and its context."""

    loc: list[str | int]
    msg: str
    type: str
    ctx: dict[str, Any] | None = None

    @field_validator("ctx", mode="before")
    @classmethod
    def _as_json(cls, ctx: object) -> object:
        return to_jsonable_python(ctx, fallback=str)  # a validator's own exception sits in `ctx`, as its text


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


class BadGateway(ApiError):
    """A 502: a service the write relies on refused it."""

    status: ClassVar[int] = 502
    code: Literal["bad_gateway"] = "bad_gateway"


class Unavailable(ApiError):
    """A 503: the board cannot take the write now; send it again after `Retry-After` seconds."""

    status: ClassVar[int] = 503
    code: Literal["unavailable"] = "unavailable"


#: The refusals of each status, the plain one first then each cause. Every write route declares these; a read declares
#: its 4xx ones together.
REFUSED: dict[int, tuple[type[ApiError], ...]] = {
    400: (BadRequest, SkillBadRequest, MissingReason),
    401: (Unauthorized,),
    403: (Forbidden,),
    404: (NotFound, NotARecord, NotOpen),
    409: (Conflict, SkillConflict, StaleEdit, NotLive, AskRepeated),
    413: (TooLarge,),
    415: (UnsupportedMedia,),
    422: (Unprocessable, InvalidBody, UnknownField),
    501: (Unimplemented,),
    502: (BadGateway,),
    503: (Unavailable,),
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
