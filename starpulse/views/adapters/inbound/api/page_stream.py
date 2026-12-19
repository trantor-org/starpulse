"""What a page follows, on one connection.

A browser opens six HTTP/1.1 connections to an origin, so tabs that each hold a stream for the health, the Task changes
and the sessions soon leave none to read with on a cleartext port.

- `GET /api/stream?from=<position>`: each `next` event holds a `health` (on connect, then each time it changes), a
  `task` (the `TaskChange` of each change past `from`, with `view` as on `GET /api/tasks`) or, with `sessions=true`, a
  `session` (each as it stands, then each whose state changes); 410 `REREAD` when the position is no longer held.
"""

from functools import partial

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


def changes(request: Request) -> Response:
    api = seams(request)
    asked = checked_query(StreamRequest, query(request))
    of_tasks = TaskStreamRequest.model_validate({"from": asked.from_, "view": asked.view})
    return api.streams.combined(
        request,
        asked.from_,
        board.rendered_health,
        tasks.changes_of(api, of_tasks),
        sessions.rendered,
        partial(sessions.rows, api, None) if asked.sessions else None,
    )


async def stream(request: Request) -> Response:
    return await on_worker(request, lambda: changes(request))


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
