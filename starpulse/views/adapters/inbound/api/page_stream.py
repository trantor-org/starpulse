"""What a page follows, on one connection.

A browser opens six HTTP/1.1 connections to an origin, so tabs that each hold a stream for the health, the Task changes
and the sessions soon leave none to read with on a cleartext port.

- `GET /api/stream?from=<position>`: each `next` event holds a `health` (on connect, then each time it changes), a
  `task` (the `TaskChange` of each change past `from`) or, with `sessions=true`, a
  `session` (each as it stands, then each whose state changes); 410 `REREAD` when the position is no longer held.
"""

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import ApiError, Gone
from starpulse.contracts.api.dto.requests import StreamRequest, TaskStreamRequest
from starpulse.contracts.api.dto.stream import StreamEvent
from starpulse.views.adapters.inbound.api import board, sessions, tasks
from starpulse.views.adapters.inbound.api.answering import on_worker, query, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.application.commands.guard import checked_query

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def followed(
    request: Request,
    changes_from: Callable[[Api, int], Callable[[int, str, dict], bytes | None]],
    session: Callable[[dict], str],
) -> Response:
    """The one stream a page follows, its Task changes past `from` sent as `changes_from` renders them and each session
    as `session` does."""
    api = seams(request)
    asked = checked_query(StreamRequest, query(request))
    return api.streams.combined(
        request,
        asked.from_,
        board.rendered_health,
        changes_from(api, asked.from_),
        session,
        partial(sessions.rows, api, None) if asked.sessions else None,
    )


def _changes_from(api: Api, position: int) -> Callable[[int, str, dict], bytes | None]:
    return tasks.changes_of(api, TaskStreamRequest.model_validate({"from": position}))


async def stream(request: Request) -> Response:
    return await on_worker(request, lambda: followed(request, _changes_from, sessions.rendered))


def routes(_api: object) -> list[ApiRoute]:
    return [
        ReadRoute(
            "/stream",
            stream,
            frozenset(StreamRequest.model_fields) - {"from_"} | {"from"},
            op=Op(
                "The health, Task changes and sessions a page follows, on one connection",
                BODIES["error"],
                required=("from",),
                extra=(
                    (
                        "200",
                        "text/event-stream",
                        "One `next` event for each health, `TaskChange` past `from` and, with `sessions=true`, session "
                        "state",
                        StreamEvent,
                    ),
                    ("410", "application/json", "The `from` position is no longer held: read the list again", Gone),
                    (
                        "503",
                        "application/json",
                        "The server cannot answer now, as when the Board's changes are unavailable; retry shortly",
                        ApiError,
                    ),
                ),
            ),
        )
    ]
