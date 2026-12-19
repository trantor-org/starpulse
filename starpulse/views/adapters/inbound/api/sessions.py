"""Every harness's sessions, keyed by task.

- `GET /api/sessions`: each session bound to an open task, or with `task` to that one, its state and the stream position
  the list was read at.
- The same with `stream=true`: each session as it stands, then each whose state changes, as a `next` event. A turn that
  leaves a session's state as it was sends nothing.
"""

from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter, ValidationError
from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.harnesses import HarnessSessions
from starpulse.contracts.api.dto.requests import SessionListRequest
from starpulse.views.adapters.inbound.api.answering import answers, on_worker, query, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.adapters.inbound.api.tasks import history_key
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api

_BOOL = TypeAdapter(bool)


@answers("sessions")
def listed(request: Request) -> HarnessSessions:
    api = seams(request)
    asked = checked_query(SessionListRequest, query(request))
    position = api.snapshots.position()  # before the rows, so no change made after the read is older than it
    return HarnessSessions.model_validate({"position": position, "items": rows(api, asked.task)})


def changes(request: Request) -> Response:
    api = seams(request)
    asked = checked_query(SessionListRequest, query(request))
    task = asked.task and history_key(asked.task, api.feed)

    def render(row: dict[str, Any]) -> str | None:
        if task and task not in row["task"].values():
            return None
        return rendered(row)

    return api.streams.session_changes(request, lambda: rows(api, asked.task), render)


def rendered(row: dict[str, Any]) -> str:
    """One session as a stream sends it."""
    return encode("session_change", row).decode()


async def sessions(request: Request) -> Response:
    if request.method == "GET" and streams_asked(request.query_params.get("stream", "")):
        return await on_worker(request, lambda: changes(request))
    return await listed(request)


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


def routes(_api: Api) -> list[ApiRoute]:
    return [
        ReadRoute(
            "/sessions",
            sessions,
            frozenset({"task", "stream"}),
            op=Op(
                "Harness sessions",
                BODIES["sessions"],
                extra=(
                    (
                        "200",
                        "text/event-stream",
                        "With `stream=true`: one `next` event holding a `HarnessSession` for each session as it stands, then "
                        "one for each whose state changes",
                    ),
                ),
            ),
        )
    ]
