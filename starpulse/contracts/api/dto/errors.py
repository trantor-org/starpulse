"""The bodies a route answers with when it refuses."""

from typing import Any

from pydantic import Field

from starpulse.contracts.api._base import _Api


class ApiError(_Api):
    """Every refusal: what went wrong. A 422 for a body its request model refuses also names that `model` and the
    JSON `schema` a valid value of the refused field meets."""

    error: str
    model: str | None = None
    field_schema: dict[str, Any] | None = Field(None, alias="schema")


class WindowTooLong(ApiError):
    """A level or telemetry window longer than its history, with the history's length."""

    history_s: float


class SkillRefusal(ApiError):
    """A refusal a skill satisfies: the skill that produces what the guard needs. A refused create the server searched
    for duplicates also carries that search's record, which names the open candidates."""

    skill: str
    duplicateSearch: str | None = None


class BadRequest(ApiError):
    """A 400: a request the server cannot act on."""


class SkillBadRequest(SkillRefusal, BadRequest):
    """A 400 a skill satisfies."""


class UnrecognisedUrl(BadRequest):
    """A URL no configured forge adapter recognises: the URL and the adapter instances that were asked."""

    url: str
    adapters: list[str]


class Unauthorized(ApiError):
    """A 401: a push whose bearer token is missing or wrong."""


class Forbidden(ApiError):
    """A 403: a write from a source that may not write, or another web page."""


class NotHolder(Forbidden):
    """A link request from a session that does not hold the task: the session, and the session that does (None: none)."""

    session: str
    holder: str | None = None


class NotFound(ApiError):
    """A 404: the record the route names does not exist."""


class Conflict(ApiError):
    """A 409: a request the state of the board refuses."""


class SkillConflict(SkillRefusal, Conflict):
    """A 409 a skill satisfies."""


class StaleEdit(Conflict):
    """An edit refused because a field changed since the page read it: those fields with their current values."""

    stale: list[str]
    current: dict[str, Any]


class NotLive(Conflict):
    """A dispatch refused because no harness confirms the session live: that session, which a caller may replace."""

    not_live: str


class DeliveredElsewhere(Conflict):
    """A `delivers` link of a pull request that already delivers another task, named by UUID and current handle."""

    ref: str
    task: str
    handle: str


class TooLarge(ApiError):
    """A 413: a body over the limit of the route."""


class UnsupportedMedia(ApiError):
    """A 415: a write whose content type is not JSON."""


class FieldFault(_Api):
    """One fault of a body: where it is, what is wrong, and the kind of fault."""

    loc: list[str | int]
    msg: str
    type: str


class Unprocessable(ApiError):
    """A 422: a body its request model, or the store, refuses. A fault of the body's shape lists each `detail`."""

    detail: list[FieldFault] | None = None


class Unimplemented(ApiError):
    """A 501: a deployment that does not offer the route."""


class BadGateway(ApiError):
    """A 502: a service the write relies on refused it."""


class Unavailable(ApiError):
    """A 503: the board cannot take the write now; send it again after `Retry-After` seconds."""


#: The refusals of each status, the plain one first then each that names more, which `refusal` picks by the fields a
#: body carries. Every write route declares these.
REFUSED: dict[int, tuple[type[ApiError], ...]] = {
    400: (BadRequest, SkillBadRequest, UnrecognisedUrl),
    401: (Unauthorized,),
    403: (Forbidden, NotHolder),
    404: (NotFound,),
    409: (Conflict, SkillConflict, StaleEdit, NotLive, DeliveredElsewhere),
    413: (TooLarge,),
    415: (UnsupportedMedia,),
    422: (Unprocessable,),
    501: (Unimplemented,),
    502: (BadGateway,),
    503: (Unavailable,),
}


def _named(model: type[ApiError]) -> set[str]:
    return {name for name, field in model.model_fields.items() if field.is_required() and name != "error"}


class Refusal(Exception):
    """A write refused: the `model` its body is answered with under `status`, any `headers` its status calls for, and
    whether the connection closes."""

    def __init__(self, status: int, model: ApiError, close: bool = False) -> None:
        super().__init__(status)
        self.status, self.model, self.close = status, model, close
        self.headers: dict[str, str] = {}


def refusal(status: int, body: dict[str, Any], close: bool = False) -> Refusal:
    """The `Refusal` of `status` with `body`, as the model of that status naming the most of `body` (`ApiError` where
    the status has none)."""
    plain, *named = REFUSED.get(status, (ApiError,))
    model = next((m for m in reversed(named) if _named(m) <= body.keys()), plain)
    return Refusal(status, model.model_validate(body), close)
