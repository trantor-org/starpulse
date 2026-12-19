"""Tasks: the list, and every write that changes one.

- `GET /api/tasks`: a page of tasks in the Summary shape, narrowed by filters; `limit=0` answers only `total`.
- The same with `Accept: text/event-stream` and `from`: a `next` event holding a `TaskChange` for each change past that
  position to a Task the filters keep; 410 `REREAD` when the position is no longer held.
- `GET /api/tasks/{id}`: one task's Detail, its Summary and everything it owns, an archived task's too.
- `GET /api/tasks/{id}/rows`, `/moves` and `/spend`: its machine rows with their trails, the verdict on each move, and
  its spend by phase.
- `POST /api/tasks` creates one; `PATCH /api/tasks/{id}` changes only the fields it names, over the `base` it read;
  an archive is a `PATCH` of `changes.archived`; `POST /api/tasks/batch` files its creates in one write, then runs its patches: the task writes.
- `POST /api/tasks/{id}/start` hands a task's session start to the task actor, which launches it and pins it as the holder.
- `POST /api/tasks/{id}/restart` checkpoints a held task, stops its idle session and resumes it under its own id.
"""

from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any

from opentelemetry import trace
from pydantic_core import from_json, to_json
from starlette.requests import Request
from starlette.responses import Response

from starpulse.board.adapters.holder_idle import started as started_by
from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import (
    ApiError,
    ChangesUnavailable,
    Gone,
    NotHere,
    Refusal,
    Unimplemented,
    relayed,
    reraised,
)
from starpulse.contracts.api.dto.pages import TaskMoves, TaskSpend
from starpulse.contracts.api.dto.requests import (
    CreateRequest,
    TaskBatchRequest,
    TaskListRequest,
    TaskPatchRequest,
    TaskRestartRequest,
    TaskStartRequest,
    TaskStreamRequest,
)
from starpulse.contracts.api.dto.task_detail import TaskDetail
from starpulse.contracts.api.dto.task_list import TaskChange, TaskCount
from starpulse.event_log import session_tasks
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.event_log.stream import Unavailable
from starpulse.views.adapters.inbound.api.answering import answers, client, query, seams
from starpulse.views.adapters.inbound.api.streams import or_events
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import returned, whole, whole_body
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.commands.moves import start_task
from starpulse.views.application.commands.restarts import restart_task
from starpulse.views.application.commands.tasks import (
    Onto,
    create_task,
    patch_task,
    task_record,
    write_tasks,
)
from starpulse.views.application.queries.machine_rows import rows_of_task
from starpulse.views.application.queries.responses import cited_pulls, spend_response, task_pulls
from starpulse.views.application.queries.task_detail import finished_rounds, incident_row, move_rows, owned_fields
from starpulse.views.application.queries.task_list import TaskChanges, task_list
from starpulse.views.application.queries.view_model import star_map_change

if TYPE_CHECKING:  # annotation only
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.views.adapters.inbound.api.routing import Api


_tracer = trace.get_tracer("starpulse")


def stored_records(api: Api, names: Sequence[str]) -> dict[str, tuple[int, dict[str, Any]]]:
    """Each of the tasks `names` as the board stores it, with the pull requests its links name attached: the task
    query's `record`. Their rows, links and pull requests are each read once for them all."""
    return _stored(api, names, together=names)


def stored_record(api: Api, name: str) -> tuple[int, dict[str, Any]]:
    """`stored_records` of the one task `name`."""
    return _stored(api, [name], together=())[name]  # one task read as a batch costs more than read on its own


def _stored(api: Api, names: Sequence[str], together: Sequence[str]) -> dict[str, tuple[int, dict[str, Any]]]:
    found: dict[str, tuple[int, dict[str, Any]]] = {}
    with api.feed.pinned_rows(together), api.board.reading(together):
        for name in names:
            try:
                found[name] = 200, task_record(api.feed, api.board.read, name, api.board.read_archived)
            except Refusal as refused:  # the task query reads a refusal as its status and body
                found[name] = refused.status, refused.model.model_dump(by_alias=True, exclude_unset=True)
        links = api.feed.cited_each([name for name, (status, _) in found.items() if status == 200])
    for name, pulls in cited_pulls(api.services.pulls, links).items():
        if pulls:
            found[name][1]["record"]["pulls"] = pulls
    return found


def stream_position(api: Api) -> int:
    """The stream position a read is taken at; 503 while the Board's changes are unavailable."""
    try:
        return api.snapshots.position()
    except Unavailable as exc:
        raise ChangesUnavailable().refused() from exc


@answers("tasks")
def listed(request: Request) -> TaskCount | Encoded:
    api = seams(request)

    asked = checked_query(TaskListRequest, query(request))
    span = trace.get_current_span()  # the read's own: its query names and rows say which reads are the slow ones
    span.set_attribute("starpulse.query_shape", ",".join(sorted(asked.model_fields_set)) or "none")
    found = task_list(
        asked,
        api.feed,
        api.history.worked,
        api.clock(),
        partial(stream_position, api),
        lambda rows: span.set_attribute("starpulse.rows", rows),
        _tracer.start_as_current_span,  # each step a child of the request's span, so a slow read names its step
    )
    # a page is already the JSON the document declares; the server's middleware compresses it for a caller that takes gzip
    return Encoded(found, None) if isinstance(found, bytes) else found


def changes(request: Request) -> Response:
    api = seams(request)
    asked = checked_query(TaskStreamRequest, query(request))
    return api.streams.summary_changes(request, asked.from_, changes_of(api, asked))


def changes_of(api: Api, asked: TaskStreamRequest) -> Callable[[int, str, dict], bytes | None]:
    """The `TaskChange` a stream of `asked` sends for each change of the Board."""
    return TaskChanges(
        asked,
        api.feed,
        api.history.worked,
        api.clock,
        api.kanban.after if asked.view == "kanban" else None,
        star_map_change(api.star_map.after, api.feed) if asked.view == "star-map" else None,
    ).change


def history_key(task: str, feed: BoardFeed) -> str:
    """The key `task`'s history is filed under."""
    return feed.keys.canonical(task) if feed.keys else task


def machine_rows(feed: BoardFeed, task: str) -> list[dict[str, Any]]:
    """`task`'s row on each machine but the board, each with its machine's name."""
    return [{"machine": machine, **row} for machine, row in feed.machine_agents(None, task)]


@answers("task_rows")
def rows(request: Request) -> Encoded:
    api = seams(request)
    creation = lambda task: api.history.creation(history_key(task, api.feed))  # noqa: E731
    return Encoded(rows_of_task(request.path_params["id"], api.feed, partial(stream_position, api), creation), None)


def _held(request: Request) -> tuple[Api, str]:
    """The request's seams and the key of the task its path names, an archived one too; 404 for none."""
    api = seams(request)
    name = request.path_params["id"]
    key, lane = api.feed.lane_of(name)
    if lane is None:
        raise NotHere(noun="task", ref=name).refused()
    return api, key


@answers("task_moves")
def moves(request: Request) -> TaskMoves:
    api, key = _held(request)
    return TaskMoves.model_validate({"items": move_rows(api.feed.moves_of(key))})


@answers("task_spend")
def spend(request: Request) -> TaskSpend:
    api, key = _held(request)
    if (phases := _spend(api, key)) is None:
        raise Unimplemented(error="this server collects no harness telemetry").refused()
    return TaskSpend.model_validate({"items": phases})


@answers("task_detail")
def detail(request: Request) -> TaskDetail:
    """The Detail of the task a key, alias or UUID names; its record's refusal for one the board does not hold."""
    api = seams(request)
    with api.feed.pinned_rows():  # the task's row and links are read once for every member
        status, stored = stored_record(api, request.path_params["id"])
        if status != 200:
            raise reraised(status, stored)
        key, record, feed, history = stored["key"], stored["record"], api.feed, api.history
        past, rows = history_key(key, feed), machine_rows(feed, key)
        return TaskDetail.model_validate(
            from_json(feed.summaries(Selection(ids=[key]), 1, history.worked)[0])[0]
            | {
                "record": record,
                **owned_fields(record),
                "moves": move_rows(feed.moves_of(key)),
                "spend": _spend(api, key),
                "lanePath": history.lane_paths([past])[past],
                **history.own_facts(past),
                "machineTasks": rows,
                "finishedRounds": finished_rounds(feed.machines, history.trajectory(past), rows),
                "incident": incident_row(record, feed.delivered(key)),
                "rel": {
                    "pull_requests": task_pulls(api.services.pulls, feed.cited(key), feed.delivered(key)),
                    "sessions": session_tasks.links(history.engine, past),
                },
            }
        )


def _spend(api: Api, task: str) -> list[dict[str, Any]] | None:
    body, status = spend_response(api.services.telemetry, task, api.clock())
    if status == 501:  # this server receives no harness telemetry
        return None
    if status != 200:
        raise relayed(status, from_json(body)["error"])  # the body's own code is the causeless one
    return from_json(body)["spend"]


def routes(api: Api) -> list[ApiRoute]:
    feed, board, services = api.feed, api.board, api.services
    assign, create = board.assign, board.create

    def cited(task: str) -> list[dict[str, Any]]:
        return stored_record(api, task)[1].get("record", {}).get("pulls", [])

    def landed(task: str) -> bool:
        return any(pull.get("merged") or pull.get("state") == "MERGED" for pull in cited(task))

    def opened(task: str) -> bool:
        return any(pull.get("state") == "OPEN" for pull in cited(task))

    def started(task: str) -> bool:
        return started_by(api.history.engine, task)

    onto = Onto(
        feed,
        board,
        landed,
        started,
        opened,
        services.dispatch,
        services.entrypoint,
        services.live,
        services.tell_holder,
    )

    def restart(request: Request) -> object:
        task = feed.locate(request.path_params["id"])[0]

        def commented(holder: str, text: str) -> None:
            body = {"comment": text, "actor": "agent", "session": holder}
            patch_task(client(request), to_json(body), task, onto)

        record = lambda: stored_record(api, task)[1]["record"]  # noqa: E731 - read only once the restart may go on
        return restart_task(
            client(request),
            whole(request),
            task,
            feed,
            services.restarts,
            services.restart_asked,
            record,
            commented,
            services.restart_checkpoint,
        )

    return [
        ReadRoute(
            "/tasks",
            or_events(listed, changes),
            frozenset(TaskListRequest.model_fields) | {"from", "view"},
            op=Op(
                "A page of the tasks in the Summary shape, or with limit=0 their total",
                BODIES["tasks"],
                extra=(
                    (
                        "200",
                        "text/event-stream",
                        "The page as JSON; with `Accept: text/event-stream` and `from`: one `next` event holding a `TaskChange` for "
                        "each change past that position to a Task the filters keep. `limit` and `cursor` are not read, and a Task an edit takes "
                        "out of a filter is sent no change",
                        TaskChange,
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
        ),
        ReadRoute(
            "/tasks/{id}",
            detail,
            op=Op("A task's Detail: its Summary and everything it owns, an archived task's too", BODIES["task_detail"]),
        ),
        ReadRoute(
            "/tasks/{id}/rows",
            rows,
            op=Op("A task's machine rows, each with every step the event log holds of it", BODIES["task_rows"]),
        ),
        ReadRoute(
            "/tasks/{id}/moves", moves, op=Op("The verdict on each column a task may move to", BODIES["task_moves"])
        ),
        ReadRoute(
            "/tasks/{id}/spend",
            spend,
            op=Op(
                "A task's spend by phase",
                BODIES["task_spend"],
                extra=(("501", "application/json", "This server collects no harness telemetry", Unimplemented),),
            ),
        ),
        WriteRoute(
            "/tasks/{id:path}/start",
            ("POST",),
            returned(
                "start",
                lambda request: start_task(
                    client(request),
                    whole(request),
                    feed.locate(request.path_params["id"])[0],
                    feed,
                    assign,
                    services.ask_start,
                    services.harness_config(),
                    live=services.live,
                ),
            ),
            op=Op(
                "Hand a task's session start to the task actor, which launches it and pins it as the holder",
                BODIES["start"],
                TaskStartRequest,
            ),
        ),
        WriteRoute(
            "/tasks/{id:path}/restart",
            ("POST",),
            returned("restart", restart),
            op=Op("Stop a task's idle session and resume it under its own id", BODIES["restart"], TaskRestartRequest),
        ),
        WriteRoute(
            "/tasks",
            ("POST",),
            returned(
                "create",
                whole_body(
                    lambda client, raw: create_task(
                        client,
                        raw,
                        create,
                        feed,
                        board,
                        dispatch=services.dispatch,
                        entrypoint=services.entrypoint,
                        live=services.live,
                    )
                ),
                201,
            ),
            op=Op("Create a task", BODIES["create"], CreateRequest, status=("201",)),
        ),
        WriteRoute(
            "/tasks/batch",
            ("POST",),
            returned("task_batch", whole_body(lambda client, raw: write_tasks(client, raw, onto, create))),
            op=Op("Create many tasks in one write, then patch many, in order", BODIES["task_batch"], TaskBatchRequest),
        ),
        WriteRoute(
            "/tasks/{id:path}",
            ("PATCH",),
            returned(
                "task_patch",
                lambda request: patch_task(
                    client(request), whole(request), feed.locate(request.path_params["id"])[0], onto
                ),
            ),
            op=Op(
                "Change the fields named of a task: edit it over the base read, reopen, complete, restore, retire, park, or ask for a freeze or unfreeze",
                BODIES["task_patch"],
                TaskPatchRequest,
            ),
        ),
    ]
