"""Every harness's sessions, keyed by task, as `/api/v1/sessions` and the page's stream read them, and what a session
itself calls: `:report` and `:collect`."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter, ValidationError
from starlette.requests import Request

from starpulse.contracts.api.dto.errors import SessionsUnavailable
from starpulse.contracts.api.dto.v1_sessions import SessionMessagesV1, SessionReportV1
from starpulse.event_log.stream import Unavailable
from starpulse.views.adapters.inbound.api.answering import seams
from starpulse.views.adapters.inbound.api.tasks import history_key
from starpulse.views.adapters.inbound.api.writing import model_body

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api

_BOOL = TypeAdapter(bool)


def streams_asked(value: str) -> bool:
    """Whether the `stream` query value asks for the event stream."""
    try:
        return _BOOL.validate_python(value)
    except ValidationError:
        return False  # the list's query check refuses it


def rows(api: Api, task: str | None) -> list[dict[str, Any]]:
    """The sessions bound to `task` (by key or UUID), or to any open one, as the service holds them."""
    if api.services.sessions is None:
        return []
    return api.services.sessions(task and history_key(task, api.feed))


def report(request: Request) -> None:
    """Record what the session says of itself, answered once the event stream holds it."""
    body = model_body(request, SessionReportV1)
    publish = seams(request).services.report_session
    _or_refused(publish, request.path_params["id"], body.event, body.at or datetime.now(UTC), body.blocked)


def collect(request: Request) -> tuple[SessionMessagesV1, Callable[[], None]]:
    """The messages waiting for the session, and the call that marks them delivered, for once the answer is sent."""
    messages, delivered = _or_refused(seams(request).services.collect_messages, request.path_params["id"])
    return SessionMessagesV1.model_validate({"messages": messages}), delivered


def _or_refused[T](service: Callable[..., T] | None, *given: object) -> T:
    if service is None:
        raise SessionsUnavailable().refused()
    try:
        return service(*given)
    except Unavailable as exc:
        raise SessionsUnavailable().refused() from exc
