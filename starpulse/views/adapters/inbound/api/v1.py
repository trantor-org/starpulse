"""The board and runtime resources of `/api/v1`: the same seams as the unversioned routes, under AIP names.

- `GET /api/v1/board`, `/doctor`, `/health` and `/harnesses`; `PATCH /api/v1/harnesses` changes what it names.
- `GET /api/v1/tasks`: a page of the tasks (`view`, `pageSize`, `pageToken`, `filter`); with `Accept: text/event-stream`
  and `from`, each change past that position to a task the filter keeps.
- `GET /api/v1/tasks/{id}`: one task by UUID or key (`view`).
- `POST /api/v1/tasks/{id}:start` and `:restart` hand the request to the task actor and answer 202.
- `GET /api/v1/sessions`: a page of the sessions (`pageSize`, `pageToken`, `filter`); with `stream=true`, each session the
  filter keeps as it stands and then as its state changes.
- `GET /api/v1/scheduler`: the status, or with `Accept: text/event-stream` and `from` each status after that position.
"""

import hashlib
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any, get_args

from opentelemetry import trace
from pydantic import TypeAdapter
from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import NoScheduler
from starpulse.contracts.api.dto.report import ReadyReport
from starpulse.contracts.api.dto.requests import TaskRestartRequest, TaskStartRequest
from starpulse.contracts.api.dto.v1 import (
    BoardReadV1,
    HarnessesRequestV1,
    HarnessesV1,
    InvalidFilter,
    InvalidView,
    NotReady,
    SchedulerReadV1,
    SessionListRequestV1,
    SessionsV1,
    TaskHandedV1,
)
from starpulse.contracts.api.dto.v1_tasks import (
    TaskChangeV1,
    TaskListRequestV1,
    TaskReadRequestV1,
    TaskStreamRequestV1,
    View,
)
from starpulse.contracts.filters import Term, holds, parse_filter
from starpulse.views.adapters.inbound.api import board, scheduler, sessions
from starpulse.views.adapters.inbound.api.answering import answers, client, on_worker, query, seams
from starpulse.views.adapters.inbound.api.streams import or_events
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.tasks import history_key, stream_position
from starpulse.views.adapters.inbound.api.writing import returned, whole
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.commands.guard import checked_query, held_task
from starpulse.views.application.commands.moves import start_task
from starpulse.views.application.commands.restarts import ask_restart
from starpulse.views.application.commands.settings import put_harnesses
from starpulse.views.application.commands.tasks import located
from starpulse.views.application.queries.page_tokens import page_place, page_token
from starpulse.views.application.queries.task_list_v1 import TaskChangesV1, TaskViews
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api

_tracer = trace.get_tracer("starpulse")
#: A `pageToken`'s parts: the session and harness the page ended on, and its filter.
_TOKEN = TypeAdapter(tuple[str, str, str])
#: The most sessions a page holds, and how many when `pageSize` names none.
_MAX_PAGE, _PAGE = 250, 50
_SESSION_FIELDS = {"session": str, "harness": str, "taskId": str, "state": str, "lastTurnOn": datetime}


def _viewed(request: Request) -> dict[str, list[str]]:
    """The request's query; raises a 400 for a `view` that is none, where a query's other faults are 422s."""
    asked = query(request)
    if (view := asked.get("view", ["BASIC"])[-1]) not in get_args(View):
        raise InvalidView(view=view).refused()
    return asked


def _views(api: Api) -> TaskViews:
    return TaskViews(api.feed, api.board.read_many, api.history.engine)


@answers("v1_tasks")
def task_page(request: Request) -> Encoded:
    api = seams(request)
    asked = checked_query(TaskListRequestV1, _viewed(request))
    span = trace.get_current_span()
    span.set_attribute("starpulse.query_shape", ",".join(sorted(asked.model_fields_set)) or "none")
    page = _views(api).page(
        asked,
        partial(stream_position, api),
        lambda rows: span.set_attribute("starpulse.rows", rows),
        _tracer.start_as_current_span,
    )
    return Encoded(page, None)


def task_changes(request: Request) -> Response:
    api = seams(request)
    asked = checked_query(TaskStreamRequestV1, query(request))
    return api.streams.summary_changes(request, asked.from_, TaskChangesV1(asked, api.feed).change)


@answers("v1_task")
def task_read(request: Request) -> Encoded:
    api = seams(request)
    asked = checked_query(TaskReadRequestV1, _viewed(request))
    with api.feed.pinned_rows():
        key = located(api.feed, request.path_params["id"])[0]
        return Encoded(_views(api).one(key, asked.view), None)


@answers("v1_board")
def board_read(request: Request) -> BoardReadV1:
    feed = seams(request).feed
    return BoardReadV1.model_validate({"taskPrefix": board.task_prefix(feed), "roles": feed.roles.wire()})


@answers("ready")
def ready(request: Request) -> ReadyReport:
    judge = seams(request).services.ready
    report = ReadyReport.model_validate(judge()) if judge else ReadyReport(ready=True, components={})
    if not report.ready:
        raise NotReady(components=report.components, migration=report.migration).refused()
    return report


def _harnesses_body(kept: dict[str, Any]) -> HarnessesV1:
    body = HarnessesV1.model_validate(kept)
    editable = body.model_dump_json(include={"tiers", "harnesses"}).encode()
    return HarnessesV1.model_validate(kept | {"etag": hashlib.sha256(editable).hexdigest()[:16]})


@answers("v1_harnesses")
def harnesses(request: Request) -> HarnessesV1:
    kept = seams(request).services.harness_config()
    return _harnesses_body(kept.as_json() if kept else {"tiers": [], "harnesses": []})


@answers("v1_scheduler")
def scheduler_status(request: Request) -> SchedulerReadV1:
    api = seams(request)
    if (running := api.services.scheduler) is None:
        raise NoScheduler().refused()
    return SchedulerReadV1.model_validate(scheduler.status_at(api, running))


@answers("v1_sessions")
def session_page(request: Request) -> SessionsV1:
    api = seams(request)
    asked = checked_query(SessionListRequestV1, query(request))
    groups = _filtered(api, asked.filter)
    after = list(page_place(asked.pageToken, asked.filter, _TOKEN)[:2]) if asked.pageToken else None
    position = api.snapshots.position()  # before the rows, so no change made after the read is older than it
    rows = sorted(_rows(api, groups), key=_order)
    rest = [row for row in rows if after is None or _order(row) > after]
    page = rest[: min(asked.pageSize or _PAGE, _MAX_PAGE)]
    token = page_token(tuple(_order(page[-1])), asked.filter) if len(rest) > len(page) else ""
    return SessionsV1.model_validate(
        {"sessions": page, "nextPageToken": token, "totalSize": len(rows), "position": position}
    )


def session_changes(request: Request) -> Response:
    api = seams(request)
    groups = _filtered(api, checked_query(SessionListRequestV1, query(request)).filter)
    told: set[tuple[str, ...]] = set()  # sent as kept: each is sent once more when the filter drops it

    def render(row: dict[str, Any]) -> str | None:
        session = tuple(_order(row))
        if _kept(row, groups):
            told.add(session)
        elif session in told:
            told.discard(session)
        else:
            return None
        return encode("v1_session_change", _named(row)).decode()

    current = lambda: _read(api, groups)  # noqa: E731
    return api.streams.session_changes(request, current, render)


async def session_read(request: Request) -> Response:
    if request.method == "GET" and sessions.streams_asked(request.query_params.get("stream", "")):
        return await on_worker(request, lambda: session_changes(request))
    return await session_page(request)


def _filtered(api: Api, text: str) -> list[list[Term]]:
    """The terms of `text`, a task named by its key; raises its 400."""
    try:
        groups = parse_filter(text, _SESSION_FIELDS)
        if any(term.field == "taskId" and term.op in ("<", ">", "<=", ">=") for group in groups for term in group):
            raise ValueError("taskId takes =, != or :")
    except ValueError as fault:
        raise InvalidFilter(filter=text, fault=str(fault)).refused() from fault
    return [[_keyed(api, term) for term in group] for group in groups]


def _keyed(api: Api, term: Term) -> Term:
    return term._replace(value=history_key(term.value, api.feed)) if term.field == "taskId" else term


def _names_task(term: Term) -> bool:
    return term.field == "taskId" and term.op in ("=", ":")


def _read(api: Api, groups: list[list[Term]]) -> list[dict[str, Any]]:
    """The sessions a filter may keep: the open tasks' and those of each task it names, an archived one's among them;
    only the named tasks' where a group of it names nothing else."""
    only = next((group for group in groups if all(map(_names_task, group))), None)
    named = [term.value for group in ([only] if only else groups) for term in group if _names_task(term)]
    tasks = named if only else [None, *named]
    found = {tuple(_order(row)): row for task in tasks for row in sessions.rows(api, task)}
    return list(found.values())


def _rows(api: Api, groups: list[list[Term]]) -> list[dict[str, Any]]:
    return [_named(row) for row in _read(api, groups) if _kept(row, groups)]


def _named(row: dict[str, Any]) -> dict[str, Any]:
    task = row["task"]
    return {
        "session": row["session"],
        "harness": row["harness"],
        "taskId": task["uuid"] if task else None,
        "state": row["state"],
        "lastTurnOn": row["lastTurnAt"],
    }


def _kept(row: dict[str, Any], groups: list[list[Term]]) -> bool:
    return all(any(_meets(row, term) for term in group) for group in groups)


def _meets(row: dict[str, Any], term: Term) -> bool:
    task = row["task"]
    if term.field == "taskId":  # a task is named by its UUID or its key
        return (term.value in (task or {}).values()) == (term.op != "!=")
    if term.field == "lastTurnOn":
        return holds(term, row["lastTurnAt"] and datetime.fromisoformat(row["lastTurnAt"]))
    return holds(term, row[term.field])


def _order(row: dict[str, Any]) -> list[str]:
    return [row["session"], row["harness"]]


def routes(api: Api) -> list[ApiRoute]:
    settings = api.services.harness_settings
    feed, services, assign = api.feed, api.services, api.board.assign

    def start(request: Request) -> TaskHandedV1:
        task = feed.locate(request.path_params["id"])[0]
        sent, harnesses = whole(request), services.harness_config()
        start_task(client(request), sent, task, feed, assign, services.ask_start, harnesses, live=services.live)
        agent = held_task(feed, task, lean=True)
        assert agent is not None  # the start refuses a task the board does not hold
        return TaskHandedV1(id=agent["uuid"], key=task)

    def restart(request: Request) -> TaskHandedV1:
        task = feed.locate(request.path_params["id"])[0]
        return ask_restart(
            client(request), whole(request), task, feed, services.restarts, services.ask_restart, services.restart_asked
        )

    def change(request: Request) -> HarnessesV1:
        sent = whole(request)
        written = put_harnesses(client(request), sent, settings, api.services.scheduler, HarnessesRequestV1)
        return _harnesses_body(written.model_dump(exclude_unset=True))

    event_stream = ("200", "text/event-stream")
    return [
        WriteRoute(
            "/v1/tasks/{id:path}:start",
            ("POST",),
            returned("v1_task_start", start, 202),
            op=Op(
                "Hand a task's session start to the task actor, which launches it and pins it as the holder",
                BODIES["v1_task_start"],
                TaskStartRequest,
                status=("202",),
            ),
        ),
        WriteRoute(
            "/v1/tasks/{id:path}:restart",
            ("POST",),
            returned("v1_task_restart", restart, 202),
            op=Op(
                "Stop a task's idle session and resume it under its own id",
                BODIES["v1_task_restart"],
                TaskRestartRequest,
                status=("202",),
            ),
        ),
        ReadRoute(
            "/v1/tasks",
            or_events(task_page, task_changes),
            frozenset(TaskListRequestV1.model_fields) | {"from"},
            op=Op(
                "A page of the tasks a filter keeps, in the BASIC or FULL view",
                BODIES["v1_tasks"],
                extra=(
                    (
                        *event_stream,
                        "The page as JSON; with `Accept: text/event-stream` and `from`: one `next` event holding a "
                        "`TaskChangeV1` for each change past that position to a task the filter keeps. `pageSize`, `pageToken` "
                        "and `view` are not read, and a task an edit takes out of the filter is sent no change",
                        TaskChangeV1,
                    ),
                ),
            ),
        ),
        ReadRoute(
            "/v1/tasks/{id}",
            task_read,
            frozenset(TaskReadRequestV1.model_fields),
            op=Op("A task by its UUID or key, an archived one's too, in the BASIC or FULL view", BODIES["v1_task"]),
        ),
        ReadRoute("/v1/board", board_read, op=Op("The board's task prefix and state roles", BODIES["v1_board"])),
        ReadRoute("/v1/doctor", board.doctor, op=Op("The contract report", BODIES["doctor"])),
        ReadRoute(
            "/v1/health",
            or_events(ready, board.health_changes),
            op=Op(
                "Whether the server is ready",
                BODIES["ready"],
                extra=(
                    (
                        *event_stream,
                        "The readiness report; with `Accept: text/event-stream`: a `next` event holding a `Health` on connect, then one "
                        "each time the components, build or restarting change",
                    ),
                ),
            ),
        ),
        ReadRoute("/v1/harnesses", harnesses, op=Op("The harnesses and their windows", BODIES["v1_harnesses"])),
        WriteRoute(
            "/v1/harnesses",
            ("PATCH",),
            returned("v1_harnesses", change),
            op=Op(
                "Change the tiers and any harness, naming only the harnesses that change",
                BODIES["v1_harnesses"],
                HarnessesRequestV1,
            ),
        ),
        ReadRoute(
            "/v1/sessions",
            session_read,
            frozenset({"pageSize", "pageToken", "filter", "stream"}),
            op=Op(
                "Harness sessions",
                BODIES["v1_sessions"],
                extra=(
                    (
                        *event_stream,
                        "With `stream=true`: one `next` event holding a session for each the filter keeps as it stands, then one "
                        "for each whose state changes, the change that takes it out of the filter included",
                    ),
                ),
            ),
        ),
        ReadRoute(
            "/v1/scheduler",
            or_events(scheduler_status, partial(scheduler.changes, kind="v1_scheduler_change")),
            frozenset({"from"}),
            op=Op(
                "The scheduler's status at a stream position",
                BODIES["v1_scheduler"],
                bare=NoScheduler,
                extra=(
                    (
                        *event_stream,
                        "The status as JSON; with `Accept: text/event-stream` and `from`: one `next` event holding a "
                        "`SchedulerChange` for each status published after that position",
                    ),
                ),
            ),
        ),
    ]
