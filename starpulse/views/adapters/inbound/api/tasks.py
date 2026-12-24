"""Tasks: the list, and every write that changes one.

- `GET /api/tasks`: a page of tasks in the Summary shape, narrowed by filters; `limit=0` answers only `total`.
- The same with `Accept: text/event-stream` and `from`: a `next` event holding a `TaskChange` for each change past that
  position to a Task the filters keep; 410 `REREAD` when the position is no longer held.
- `GET /api/tasks/{id}`: one task's Detail, its Summary and everything it owns, an archived task's too.
- `GET /api/tasks/{id}/rows`, `/moves` and `/spend`: its machine rows with their trails, the verdict on each move, and
  its spend by phase.
- `GET /api/tasks/{id}/record`: the Detail, rows, moves, spend, milestone and linked docs at once, as a task's open draws.
- `POST /api/tasks` creates one; `PATCH /api/tasks/{id}` changes only the fields it names, over the `base` it read;
  an archive is a `PATCH` of `changes.archived`; `POST /api/tasks/batch` files its creates in one write, then runs its patches: the task writes.
- `POST /api/tasks/{id}/start` hands a task's session start to the task actor, which launches it and pins it as the holder.
- `POST /api/tasks/{id}/restart` checkpoints a held task, stops its idle session and resumes it under its own id.
"""

import re
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from opentelemetry import trace
from pydantic_core import from_json, to_json
from starlette.requests import Request
from starlette.responses import Response

from starpulse.board.adapters.holder_idle import started as started_by
from starpulse.board.model.feed.summaries import OTHER_FIELDS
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
from starpulse.contracts.api.dto.task_record import TaskRecordDoc, TaskRecordMilestone, TaskRecordRead
from starpulse.event_log import session_tasks
from starpulse.event_log.pinned import pin
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.event_log.stream import Unavailable
from starpulse.views.adapters.inbound.api.answering import answers, client, query, seams
from starpulse.views.adapters.inbound.api.streams import or_events
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import returned, whole, whole_body
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.commands.docs import docs_list
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.commands.machines import known_machines
from starpulse.views.application.commands.milestones import milestone_record
from starpulse.views.application.commands.moves import start_task
from starpulse.views.application.commands.policies import accepted_machines
from starpulse.views.application.commands.restarts import restart_task
from starpulse.views.application.commands.tasks import (
    Onto,
    create_task,
    patch_task,
    task_record,
    write_tasks,
)
from starpulse.views.application.queries.machine_rows import rows_of_task, trail_rows
from starpulse.views.application.queries.responses import cited_pulls, spend_response, task_pulls
from starpulse.views.application.queries.task_detail import incident_row, move_rows, owned_fields
from starpulse.views.application.queries.task_list import TaskChanges, task_list
from starpulse.views.model.machine_shape import Documents

if TYPE_CHECKING:  # annotation only
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.views.adapters.inbound.api.routing import Api
    from starpulse.views.ports.services import Services


_tracer = trace.get_tracer("starpulse")
#: The fields the Detail adds to the Summary's on the read that draws them.
_DETAIL = tuple(name for _, name, _ in OTHER_FIELDS)
#: The page's rule for the doc an entry names, so every Docs row it can draw is one the record lists.
_PAGE_DOC_ID = re.compile(r"doc-\d+\b")


def board_record(api: Api, name: str) -> tuple[int, dict[str, Any]]:
    """The task `name` as the board stores it, as a status and body."""
    with api.feed.pinned_rows():
        try:
            answer = 200, task_record(api.feed, api.board.read, name, api.board.read_archived)
        except Refusal as refused:  # a read answers a refusal as its status and body
            answer = refused.status, refused.model.model_dump(by_alias=True, exclude_unset=True)
    return answer


def stored_record(api: Api, name: str) -> tuple[int, dict[str, Any]]:
    """`board_record` with the pull requests the task's links name attached."""
    with api.feed.pinned_rows():
        answer = board_record(api, name)
        links = api.feed.cited(name) if answer[0] == 200 else []
    if pulls := cited_pulls(api.feed.changes, api.services.pulls, links):
        answer[1]["record"]["pulls"] = pulls
    return answer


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
    return TaskChanges(asked, api.feed, api.clock).change


def history_key(task: str, feed: BoardFeed) -> str:
    """The key `task`'s history is filed under."""
    return feed.keys.canonical(task) if feed.keys else task


def machine_rows(feed: BoardFeed, task: str) -> list[dict[str, Any]]:
    """`task`'s row on each machine but the board, each with its machine's name."""
    return [{"machine": machine, **row} for machine, row in feed.machine_agents(None, task)]


def made_by(api: Api, task: str) -> dict | None:
    """Who made the Board task `task` and when, as its history holds it."""
    return api.history.creation(history_key(task, api.feed))


@answers("task_rows")
def rows(request: Request) -> Encoded:
    api = seams(request)
    with api.feed.pinned_rows():  # its reads check out one connection between them
        name = request.path_params["id"]
        page = rows_of_task(name, api.feed, partial(stream_position, api), partial(made_by, api))
    return Encoded(page, None)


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
    with seams(request).feed.pinned_rows():  # the task's row is read once, on one connection
        api, key = _held(request)
        return TaskMoves.model_validate({"items": move_rows(api.feed.moves_of(key))})


def held_spend(request: Request) -> list[dict[str, Any]]:
    """The spend by phase of the task the request's path names; 404 for none, 501 with no harness telemetry."""
    api, key = _held(request)
    if (phases := _spend(api, key)) is None:
        raise Unimplemented(error="this server collects no harness telemetry").refused()
    return phases


@answers("task_spend")
def spend(request: Request) -> TaskSpend:
    return TaskSpend.model_validate({"items": held_spend(request)})


@answers("task_detail")
def detail(request: Request) -> TaskDetail:
    """The Detail of the task a key, alias or UUID names; its record's refusal for one the board does not hold."""
    return _detail(seams(request), request.path_params["id"])


def _detail(api: Api, name: str) -> TaskDetail:
    history = api.history
    # the task's row and links are read once for every member, on one connection of each store, and no position is read
    with api.feed.given_rows({}), pin(api.feed.engine), pin(history.engine):
        status, stored = board_record(api, name)  # `rel` reads the pulls itself
        if status != 200:
            raise reraised(status, stored)
        key, record, feed = stored["key"], stored["record"], api.feed
        past = history_key(key, feed)
        return TaskDetail.model_validate(
            from_json(feed.summaries(Selection(ids=[key]), 1, also=_DETAIL, worked=history.worked)[0])[0]
            | {
                **owned_fields(record),
                "rel": {
                    "pull_requests": task_pulls(feed.changes, api.services.pulls, feed.cited(key), feed.delivered(key)),
                    "sessions": session_tasks.links(history.engine, past),
                    "incident": incident_row(record, feed.delivered(key)),
                },
            }
        )


@answers("task_record")
def record(request: Request) -> TaskRecordRead:
    """What a task's open draws, read at once; a member its own read would refuse is empty, the task itself apart."""
    api, name = seams(request), request.path_params["id"]
    with api.feed.pinned_rows():
        task = _detail(api, name)
        key = api.feed.lane_of(name)[0]
        return TaskRecordRead.model_validate({"task": task} | beside_task(api, key, task.milestone, task.documentation))


def beside_task(api: Api, key: str, milestone: str | None, documentation: list[str]) -> dict[str, Any]:
    """What a task's record holds beside the task keyed `key`, which names `milestone` (a key or UUID) and
    `documentation`; a member its own read would refuse is empty."""
    held = _milestone(api, milestone)
    body, status = spend_response(api.services.telemetry, key, api.clock())
    return {
        "rows": trail_rows(key, api.feed),
        "moves": move_rows(api.feed.moves_of(key)),
        "spend": from_json(body)["spend"] if status == 200 else None,
        "milestone": held,
        "docs": _docs(api, [*(held.specs if held else []), *documentation]),
    }


def _milestone(api: Api, name: str | None) -> TaskRecordMilestone | None:
    if not name:
        return None
    try:
        found = milestone_record(api.board, name)
    except Refusal:
        return None
    return TaskRecordMilestone(title=found.title, description=found.description, specs=found.specs)


def _docs(api: Api, entries: list[str]) -> list[TaskRecordDoc]:
    """The docs `entries` name, a bare id, a `doc-N — path` bullet or a file whose name opens with its id."""
    named = (_PAGE_DOC_ID.match(entry) or _PAGE_DOC_ID.match(entry.rsplit("/", 1)[-1]) for entry in entries)
    if not (ids := list(dict.fromkeys(found.group() for found in named if found))):
        return []
    try:
        found = docs_list({"ids": [",".join(ids)], "limit": [str(len(ids))]}, api.board).items
    except Refusal:
        return []
    return [TaskRecordDoc(key=doc.key, title=doc.title, type=doc.type) for doc in found]


def _spend(api: Api, task: str) -> list[dict[str, Any]] | None:
    body, status = spend_response(api.services.telemetry, task, api.clock())
    if status == 501:  # this server receives no harness telemetry
        return None
    if status != 200:
        raise relayed(status, from_json(body)["error"])  # the body's own code is the causeless one
    return from_json(body)["spend"]


def accepted_of(services: Services) -> Callable[[], Documents]:
    """The machines a write's `event` proof may name."""
    return lambda: accepted_machines(known_machines(services.documents, services.machines), services.forge_machines)


def onto_of(api: Api) -> Onto:
    """What the task writes of `api` are made on and judged against."""
    services = api.services

    def cited(task: str) -> list[dict[str, Any]]:
        return stored_record(api, task)[1].get("record", {}).get("pulls", [])

    def landed(task: str) -> bool:
        return any(pull.get("merged") or pull.get("state") == "MERGED" for pull in cited(task))

    def opened(task: str) -> bool:
        return any(pull.get("state") == "OPEN" for pull in cited(task))

    def started(task: str) -> bool:
        return started_by(api.history.engine, task)

    return Onto(
        api.feed,
        api.board,
        landed,
        started,
        opened,
        services.dispatch,
        services.entrypoint,
        services.live,
        services.tell_holder,
        accepted_of(services),
    )


def routes(api: Api) -> list[ApiRoute]:
    feed, board, services = api.feed, api.board, api.services
    assign, create = board.assign, board.create
    onto = onto_of(api)

    def on_one_connection(request: Request) -> object:
        source, raw = client(request), whole(request)
        with pin(feed.engine), pin(api.history.engine):  # its reads check out one connection between them
            return patch_task(source, raw, feed.locate(request.path_params["id"])[0], onto)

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
            frozenset(TaskListRequest.model_fields) | {"from"},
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
            "/tasks/{id}/record",
            record,
            op=Op(
                "What a task's open draws: its Detail, rows, moves, spend, milestone and linked docs",
                BODIES["task_record"],
            ),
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
                        accepted=accepted_of(services),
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
            returned("task_patch", on_one_connection),
            op=Op(
                "Change the fields named of a task: edit it over the base read, reopen, complete, restore, retire, park, or ask for a freeze or unfreeze",
                BODIES["task_patch"],
                TaskPatchRequest,
            ),
        ),
    ]
