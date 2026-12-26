"""Every harness's sessions, keyed by task, as `/api/v1/sessions` and the page's stream read them."""

from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter, ValidationError

from starpulse.views.adapters.inbound.api.tasks import history_key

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
