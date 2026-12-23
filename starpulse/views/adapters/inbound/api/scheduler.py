"""The scheduler's status.

- `GET /api/scheduler`: the status and the stream position it was read at; 404 on an instance that runs no scheduler.
- The same with `Accept: text/event-stream` and `from`: each status published after that position as a `next` event; 410
  `REREAD` when the position is no longer held.
"""

from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import (
    Gone,
    NoScheduler,
)
from starpulse.contracts.api.dto.requests import SchedulerStreamRequest
from starpulse.contracts.api.dto.task_graph import SchedulerRead
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.streams import or_events, scheduler_change
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def status_at(api: Api, scheduler: Any) -> dict:
    """`scheduler`'s status and the stream position it was read at."""
    position = api.snapshots.position()  # before the status, so a stream from it misses no change
    return {"position": position, "status": scheduler_change(scheduler.served_status())}


@answers("scheduler")
def status(request: Request) -> SchedulerRead:
    api = seams(request)
    if (scheduler := api.services.scheduler) is None:
        raise NoScheduler().refused()
    return SchedulerRead.model_validate(status_at(api, scheduler))


def changes(request: Request, kind: str = "scheduler_change") -> Response:
    asked = checked_query(SchedulerStreamRequest, query(request))
    render = lambda change: encode(kind, change).decode()  # noqa: E731
    return seams(request).streams.scheduler_changes(request, asked.from_, render)


def routes(api: Api) -> list[ApiRoute]:
    return [
        ReadRoute(
            "/scheduler",
            or_events(status, changes),
            frozenset({"from"}),
            op=Op(
                "The scheduler's status at a stream position",
                BODIES["scheduler"],
                bare=NoScheduler,
                extra=(
                    (
                        "200",
                        "text/event-stream",
                        "The status as JSON; with `Accept: text/event-stream` and `from`: one `next` event holding a `SchedulerChange` for each "
                        "status published after that position",
                    ),
                    ("410", "application/json", "The `from` position is no longer held: read the status again", Gone),
                ),
            ),
        )
    ]
