"""The scheduler's status, as `GET /api/v1/scheduler` and its event stream answer it."""

from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.dto.requests import SchedulerStreamRequest
from starpulse.views.adapters.inbound.api.answering import query, seams
from starpulse.views.adapters.inbound.api.streams import scheduler_change
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def status_at(api: Api, scheduler: Any) -> dict:
    """`scheduler`'s status and the stream position it was read at."""
    position = api.snapshots.position()  # before the status, so a stream from it misses no change
    return {"position": position, "status": scheduler_change(scheduler.served_status())}


def changes(request: Request, kind: str) -> Response:
    """The stream of each status published after the `from` position, each one a `kind` event."""
    asked = checked_query(SchedulerStreamRequest, query(request))
    render = lambda change: encode(kind, change).decode()  # noqa: E731
    return seams(request).streams.scheduler_changes(request, asked.from_, render)
