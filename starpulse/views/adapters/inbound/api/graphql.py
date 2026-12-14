"""`POST /graphql`: the task list and task detail queries over the read model, the ledger's occurrences, and the subscriptions.

The schema (`SCHEMA`) is Strawberry's, built from the pydantic models, and is run by graphql-core's `execute`
from this endpoint, not Strawberry's ASGI app. A resolver reads the feed on a request worker thread. The request-duration
histogram carries the operation name when a view's stored document declares it, else the `root.child` fields it selects,
else `other`.

A list answers with the stream position it was read at. A `tasks`, `jobs` or `scheduler` subscription from a position is
answered with an event stream (graphql-sse's distinct connections mode): one `next` event for each change after it, the
document's selection run on the change. A position the store no longer holds is answered with a 410 whose error code is `REREAD`.

An `occurrences` subscription holds one event's ledger: its first `next` event is the newest page (`head: true`),
each later one the rows that changed, with the merge ledger's strip and pins whole. An event no workflow is tied to is answered with a 404.

A `health` subscription takes no position: its first `next` event is the server's readiness components, build id, restarting
announcement and clock, and each later one follows a change of the components, the build or the restart.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable, Coroutine, Mapping
from contextlib import suppress
from functools import lru_cache
from inspect import isawaitable
from typing import Annotated, Any, cast

import strawberry
from anyio import from_thread
from graphql import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLError,
    GraphQLOutputType,
    OperationDefinitionNode,
    OperationType,
    execute,
    get_named_type,
    get_operation_ast,
    parse,
    validate,
)
from graphql.execution import get_argument_values, get_variable_values
from graphql.execution.incremental.incremental_executor import IncrementalExecutor
from opentelemetry import trace
from starlette.requests import Request
from starlette.responses import Response
from strawberry.printer import print_schema
from strawberry.schema.config import StrawberryConfig

from starpulse.contracts import task_graphql
from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import Refusal
from starpulse.contracts.api.dto.graphql import (
    GraphqlBadRequest,
    GraphqlGone,
    GraphqlNotFound,
    GraphqlTooLarge,
)
from starpulse.contracts.api.dto.task_graph import (
    ID,
    GraphBoard,
    GraphTask,
    Health,
    JobChange,
    OccurrenceChange,
    OccurrencePage,
    PullRequest,
    SchedulerChange,
    SchedulerRead,
    TaskChange,
    TaskPage,
)
from starpulse.contracts.task_graphql import SDL
from starpulse.contracts.tool_arguments import GraphqlRequest

# each type's module registers its resolvers as it is imported, before `Types` reads them
from starpulse.views.adapters.inbound.api import (  # noqa: F401
    graphql_board,
    graphql_occurrence,
    graphql_pull,
    graphql_task,
)
from starpulse.views.adapters.inbound.api.answering import answer, on_worker, seams
from starpulse.views.adapters.inbound.api.graphql_runtime import _QUERY, _RESOLVERS
from starpulse.views.adapters.inbound.api.graphql_selection import (
    _list_shape,
    _project,
    _Spliced,
    _Unplain,
)
from starpulse.views.adapters.inbound.api.graphql_task_list import (
    _UNFOLLOWED,
    TaskFilter,
    _keeps,
    _named,
    _placed,
)
from starpulse.views.adapters.inbound.api.graphql_types import Types, default_resolver
from starpulse.views.adapters.inbound.api.table import ApiRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import refused
from starpulse.views.adapters.outbound import request_durations
from starpulse.views.model.encoding import encode


async def _changes_from(from_: Annotated[int, strawberry.argument(name="from")]) -> Any:
    raise NotImplementedError  # a subscription is answered by the route's event stream, which reads only this signature


async def _tasks_from(
    from_: Annotated[int, strawberry.argument(name="from")],
    filter: TaskFilter | None = None,
) -> Any:
    raise NotImplementedError  # as `_changes_from`


async def _changes_of(event: str) -> Any:
    raise NotImplementedError  # as `_changes_from`


async def _health() -> Any:
    raise NotImplementedError  # as `_changes_from`


_types = Types(_RESOLVERS)
_FROM_RESOLVERS = dict.fromkeys(("jobs", "scheduler"), _changes_from)

_Query = _types.object(
    "Query",
    {
        "tasks": (
            TaskPage,
            "A page of the tasks `filter` keeps (the board's open tasks and the Done ones it still draws when null): `limit` of\n"
            "them (every one when null) after the first `offset`, in id order, or the order `archived` names.",
        ),
        "task": (
            GraphTask | None,
            "One open or settled Done task, or null when the board holds neither by that id (another archived task included). A\n"
            "selection of only `id`, `record`, `archived`, `entered` and `finishedDependencies` reaches any task the board stores,\n"
            "archived ones too.",
        ),
        "occurrences": (
            OccurrencePage | None,
            "A page of an event's ledger, newest first: `limit` occurrences (1 to 100) after the first `offset`, or null when no\n"
            "workflow is tied to `event`.",
        ),
        "pull": (
            PullRequest | None,
            "One pull request the PR store holds, whatever task cites it, or null when it holds none.",
        ),
        "finished": (
            list[ID],
            "The ids among `ids` a dependency no longer waits on, in their order: each task archived or Done of any age, in one\n"
            "read. An id the board does not hold still waits.",
        ),
        "doneWithSource": (
            list[ID],
            "The ids of the Done tasks filed under `source`, archived or not, in id order; `tasks(filter: {source:})` lists only open ones.",
        ),
        "board": (
            GraphBoard,
            "The board's columns, state roles, machines and jobs: what the CLI's board, task show and snapshot verbs read beside the tasks.",
        ),
        "scheduler": (
            SchedulerRead,
            "The scheduler's status and the stream position it was read at: a `scheduler` subscription from that position\n"
            "misses no change. An error on an instance that runs no scheduler.",
        ),
    },
    _QUERY,
)
_Subscription = _types.object(
    "Subscription",
    {
        "tasks": (
            TaskChange,
            "Each task change after stream position `from`, one `next` event each. A `from` the server no longer holds is answered\n"
            "with HTTP 410 and the error code `REREAD`: read the list again.",
        ),
        "occurrences": (
            OccurrenceChange,
            "An event's newest page as the first event (`head`), then one event for each change to its rows. A 404 when no workflow is\n"
            "tied to `event`.",
        ),
        "jobs": (
            JobChange,
            "Each jobs change after stream position `from`, one `next` event each: the position `GET /api/jobs` answered. A `from`\n"
            "the server no longer holds is answered with HTTP 410 and the error code `REREAD`: read the list again.",
        ),
        "scheduler": (
            SchedulerChange,
            "Each scheduler status after stream position `from`, one `next` event each: the position `GET /api/admin` answered. A `from`\n"
            "the server no longer holds is answered with HTTP 410 and the error code `REREAD`: read the status again.",
        ),
        "health": (
            Health,
            "The server's health, sent when the subscription connects and again each time its components, build or restarting change.",
        ),
    },
    {**_FROM_RESOLVERS, "tasks": _tasks_from, "occurrences": _changes_of, "health": _health},
    subscription=True,
)

#: Strawberry's schema, which `print_schema` writes as `schemas/tasks.graphql`.
STRAWBERRY = strawberry.Schema(
    _Query,
    subscription=_Subscription,
    config=StrawberryConfig(auto_camel_case=False, default_resolver=default_resolver),
)
#: graphql-core's schema it builds, which the route validates and executes against.
SCHEMA = STRAWBERRY._schema


def _change(change: Any, _info: Any, **_: Any) -> Any:
    return change


for _field in SCHEMA.subscription_type.fields.values():  # type: ignore[union-attr]
    _field.resolve = _change  # Strawberry's own `lambda event, ...` collides with the `event` argument of `occurrences`


_log = logging.getLogger(__name__)

#: The largest document and variables a request may send, in bytes.
LIMIT = 65536
#: The most `root.child` fields an `operation` label names, so a query selecting many fields cannot mint a series.
_LABEL_FIELDS = 4


class _Leaves(IncrementalExecutor):
    """graphql-core's executor, passing a `_Spliced` list through as its encoded cards and answering a list of plain
    dicts by `_project`, not field by field; a value it cannot answer so takes the executor's own path."""

    def complete_iterable_value(  # type: ignore[override]
        self,
        item_type: GraphQLOutputType,
        field_details_list: Any,
        info: Any,
        path: Any,
        items: Any,
        position_context: Any,
    ) -> Any:
        if type(items) is _Spliced:
            return list(items)
        shape = _list_shape(item_type, field_details_list, info) if isinstance(items, list | tuple) else None
        if shape is not None:
            with suppress(_Unplain, GraphQLError, TypeError, ValueError):
                return [_project(item_type, item, shape) for item in items]
        return super().complete_iterable_value(item_type, field_details_list, info, path, items, position_context)


def _failed(request: Request, status: int, message: str) -> Response:
    return answer(request, encode("graphql", {"errors": [{"message": message}]}), status)


def _subscription(payload: dict, document: DocumentNode) -> OperationDefinitionNode | None:
    """The subscription the request's document runs, when it names one; anything else is the query path's."""
    operation = get_operation_ast(document, payload.get("operationName"))
    return operation if operation is not None and operation.operation is OperationType.SUBSCRIPTION else None


def _root_field(document: DocumentNode, selection: Any) -> FieldNode:
    """The one field a subscription selects, behind any fragment spreads and inline fragments around it."""
    while not isinstance(selection, FieldNode):
        if isinstance(selection, FragmentSpreadNode):
            selection = next(
                d
                for d in document.definitions
                if isinstance(d, FragmentDefinitionNode) and d.name.value == selection.name.value
            )
        selection = selection.selection_set.selections[0]
    return selection


async def _render(document: DocumentNode, payload: dict, context: dict, name: str, change: dict) -> bytes:
    """One `next` event's body: the document's selection run on `change`, the value of subscription field `name`."""
    result = execute(
        SCHEMA,
        document,
        root_value=change,
        context_value={**context},  # a copy: what a resolver caches in it lives for this change only
        variable_values=payload.get("variables"),
        operation_name=payload.get("operationName"),
    )
    return encode("graphql", (await result if isawaitable(result) else result).formatted)


async def _follow(
    request: Request,
    payload: dict,
    document: DocumentNode,
    operation: OperationDefinitionNode,
    errors: list[GraphQLError],  # `_checked`'s, which the request may add to
    context: dict,
) -> Response:
    sent = payload.get("variables")
    if sent is not None and not isinstance(
        sent, dict
    ):  # the request path rejects it in `_execute`; this one bypasses it
        errors.append(GraphQLError("Query variables must be a null or an object."))
        sent = {}
    variables = get_variable_values(SCHEMA, operation.variable_definitions or (), sent or {})
    if isinstance(variables, list):
        errors += variables
    if errors:
        return answer(request, encode("graphql", {"errors": [error.formatted for error in errors]}), 400)
    selected = _root_field(document, operation)
    name = selected.name.value
    args = get_argument_values(SCHEMA.subscription_type.fields[name], selected, variables)  # type: ignore[union-attr,arg-type]

    narrowing = _named(args.get("filter"), context["feed"].roles)
    if unfollowed := [field for field in _UNFOLLOWED if field in narrowing]:
        message = f"a tasks subscription filters on what a change carries, not {', '.join(unfollowed)}"
        return _failed(request, 400, message)
    if narrowing.get("machine", "board") not in context["feed"].machines:
        return _failed(request, 400, f"unknown machine {narrowing['machine']}")

    def render(change: dict) -> str:
        kept = _kept(context["feed"], change, narrowing) if narrowing else change
        return from_thread.run(_render, document, payload, context, name, kept).decode()

    streams = seams(request).streams
    if name == "health":
        return await on_worker(request, lambda: streams.health(request, render))
    try:
        if name == "occurrences":
            return await on_worker(request, lambda: streams.ledger_changes(request, args["event"], render))
        follow = {"jobs": streams.job_changes, "scheduler": streams.scheduler_changes}.get(name, streams.task_changes)
        return await on_worker(request, lambda: follow(request, args["from"], render))
    except Refusal as gone:  # the 404 or 410 of a stream it cannot open, in GraphQL's own error shape
        error = {"message": gone.model.error, "extensions": {"code": gone.model.code}}
        return answer(request, encode("graphql", {"errors": [error]}), gone.status)


def _kept(feed: Any, change: dict, narrowing: Mapping[str, Any]) -> dict:
    """`change` as a filtered `tasks` subscription sends it: with no card when its task fails `narrowing`, so a view drops
    it. Each change is narrowed on its task's Board card, and on the task's state on the filter's machine: the move's own
    state when the change is on that machine."""
    board = change["machine"] == "board"
    card = change.get("task") if board else feed.task(change["id"], lean=True)
    if board and card is None:  # a task that left the Board: every view drops it
        return change
    machine, moved = narrowing.get("machine"), change.get("machineTask")
    if machine == change["machine"] != "board":
        placed: dict[str, str] | None = {} if moved is None else {change["id"]: moved["state"]}
    else:
        placed = _placed(feed, narrowing, [card] if card else [])
    kept = card is not None and _keeps(card, narrowing, placed, ("", 0.0))
    return change if kept else {**change, "task": None, "settled": None, "machineTask": None}


def _label(payload: dict, document: DocumentNode | None, views: Mapping[str, str]) -> tuple[str, str]:
    """The metric's `operation` and `root`, never a client-chosen name. `root` is the root fields the operation selects
    (`board+tasks`). `operation` is the name a view declares, else the schema's `root.child` fields selected
    (`task.spend`); more than `_LABEL_FIELDS` of them name only the root fields. `root` is `other` when the operation
    selects none, and so is an `operation` no view declares."""
    name = payload.get("operationName")
    named = isinstance(name, str) and any(name in task_graphql.operations(view) for view in views.values())
    operation = get_operation_ast(document, name if isinstance(name, str) else None) if document else None
    if operation is None:
        return (name if named else "other"), "other"
    root_type = SCHEMA.subscription_type if operation.operation is OperationType.SUBSCRIPTION else SCHEMA.query_type
    roots = root_type.fields  # type: ignore[union-attr]
    selected = [s for s in operation.selection_set.selections if isinstance(s, FieldNode) and s.name.value in roots]
    root_names = "+".join(sorted({root.name.value for root in selected})) or "other"
    if named:
        return name, root_names
    parts = []
    for root in selected:
        fields = getattr(get_named_type(roots[root.name.value].type), "fields", {})
        children = root.selection_set.selections if root.selection_set else []
        names = [c.name.value for c in children if isinstance(c, FieldNode) and c.name.value in fields]
        parts += [f"{root.name.value}.{c}" for c in names] or [root.name.value]
    if len(parts) > _LABEL_FIELDS:
        return root_names, root_names
    return "+".join(sorted(set(parts))) or "other", root_names


@lru_cache(maxsize=64)  # a client picks the query, so the memo is bounded
def _checked(text: str, stored: bool = False) -> tuple[DocumentNode, list[GraphQLError]]:
    """`text` parsed, and the errors the schema's validation finds in it: once a query, as each costs a list read ms. A
    stored view's text is not validated: `api_worker` refused it at its start if the schema rejects it."""
    document = parse(text)
    return document, [] if stored else validate(SCHEMA, document)


def read_views(views: Mapping[str, str]) -> None:
    """Fill the memos a request reads for each stored view, so the first request parses none of them again."""
    for text in views.values():
        _checked(text, True)
        task_graphql.operations(text)


def _middleware(resolve: Callable[..., Any], parent: Any, info: Any, **args: Any) -> Any:
    """Middleware: each field's first start and last finish under its top-level response key in the context's `spans`,
    so a top-level field's time counts its nested fields. Sync unless the resolver is async: a coroutine per field costs."""
    started = time.monotonic()

    def record() -> None:
        root = info.path
        while root.prev is not None:
            root = root.prev
        spans = info.context["spans"]
        first, last = spans.get(root.key, (started, started))
        spans[root.key] = (min(first, started), max(last, time.monotonic()))

    try:
        result = resolve(parent, info, **args)
    except BaseException:
        record()
        raise
    if not isawaitable(result):
        record()
        return result

    async def finish() -> Any:
        try:
            return await result
        finally:
            record()

    return finish()


def _server_timing(timings: Mapping[str, float]) -> str:
    return ", ".join(f"{key};dur={ms:.1f}" for key, ms in timings.items())


async def _execute(
    payload: Any, document: DocumentNode | None, errors: list[GraphQLError], context: dict
) -> tuple[bool, dict]:
    """Whether `payload`'s operation ran to a `data`, and its result: a malformed request, parse error or validation error
    is a result of `errors` alone."""
    failed = list(errors)
    if not isinstance(payload, dict):
        failed = [GraphQLError("Operation data should be a JSON object")]
    elif not payload.get("query") or not isinstance(payload["query"], str):
        failed = [GraphQLError("The query must be a string.")]
    elif payload.get("variables") is not None and not isinstance(payload["variables"], dict):
        failed = [GraphQLError("Query variables must be a null or an object.")]
    elif payload.get("operationName") is not None and not isinstance(payload["operationName"], str):
        failed = [GraphQLError(f'"{payload["operationName"]}" is not a valid operation name.')]
    if failed or document is None:
        return False, {"errors": [error.formatted for error in failed]}
    result = execute(
        SCHEMA,
        document,
        context_value=context,
        variable_values=payload.get("variables"),
        operation_name=payload.get("operationName"),
        executor_class=_Leaves,
        middleware=[_middleware],
    )
    result = await result if isawaitable(result) else result
    for error in result.errors or ():
        _log.error("%s", error, exc_info=error.original_error)
    return result.data is not None, result.formatted


async def _until_left[R](request: Request, run: Coroutine[Any, Any, R]) -> R | None:
    """`run`'s result, or None once the client disconnects first: `run` is cancelled, and with it every resolver hop not
    yet on a thread, so a read nobody waits for stops at the hop it is in."""
    running, left = asyncio.ensure_future(run), asyncio.Event()

    async def watch() -> None:
        while (await request.receive())["type"] != "http.disconnect":
            pass
        left.set()
        running.cancel()

    watching = asyncio.ensure_future(watch())
    try:
        return await running
    except asyncio.CancelledError:
        if not left.is_set():
            raise
        return None
    finally:
        watching.cancel()


def _row_count(data: Any, spliced: Mapping[str, tuple[str, int]]) -> int:
    """The entries of the lists `data`'s root fields, or their direct fields, return; a spliced list holds only its
    token, which `spliced` counts."""
    total = 0
    for root in (data or {}).values():
        for value in root.values() if isinstance(root, dict) else (root,):
            if isinstance(value, list):
                token = value[0] if len(value) == 1 and isinstance(value[0], str) else ""
                total += spliced[token][1] if token in spliced else len(value)
    return total


async def _run(request: Request, labels: list[str], client: str) -> Response:
    api = seams(request)
    refusal = refused(request)
    if refusal is not None:
        return refusal
    raw = await request.body()
    if len(raw) > LIMIT:
        return _failed(request, 413, f"a request is at most {LIMIT} bytes")
    try:
        payload = json.loads(raw)
    except ValueError:
        return _failed(request, 400, "the body is not JSON")
    document, errors = None, []
    if isinstance(payload, dict) and isinstance(payload.get("query"), str):
        try:
            document, errors = _checked(payload["query"], payload["query"] in api.services.views.values())
        except GraphQLError as error:  # a parse error, answered as a validation one
            errors = [error]
        labels[:] = _label(payload, document, api.services.views)
        operation = get_operation_ast(document, payload.get("operationName")) if document else None
        trace.get_current_span().set_attributes(
            {
                "graphql.operation.name": labels[0],
                **({"graphql.operation.type": operation.operation.value} if operation else {}),
            }
        )
    context = {"feed": api.feed, "api": api, "pulls": api.services.pulls, "workers": request.app.state.resolvers}
    if document is not None and (subscribed := _subscription(payload, document)) is not None:
        return await _follow(request, payload, document, subscribed, [*errors], context)
    spliced: dict[str, tuple[str, int]] = {}
    spans: dict[str, tuple[float, float]] = {}
    held = {**context, "spliced": spliced, "spans": spans}
    ran = await _until_left(request, _execute(payload, document, errors, held))
    if ran is None:
        held.clear()  # the cancelled executor's cycle holds it too: see below
        return _failed(request, 499, "the client left before the read ended")
    succeeded, result = ran
    phases = cast(list[tuple[float, float]], held.get("phases", []))
    trace.get_current_span().set_attributes(
        {"starpulse.queue_s": sum(queue for queue, _ in phases), "starpulse.compute_s": sum(run for _, run in phases)}
    )
    body = encode("graphql", result)
    rows = _row_count(result.get("data"), spliced)
    # graphql-core's executor is in a reference cycle that holds the context until a full collection: drop its cards now
    held.clear()  # `lists` and the resolvers' per-request caches
    for token in list(spliced):
        body = body.replace(f'["{token}"]'.encode(), spliced.pop(token)[0].encode(), 1)
    if succeeded:
        request_durations.observe_response(client, labels[0], rows, len(body))
    response = answer(request, body, 200 if succeeded else 400)
    if spans:
        response.headers["server-timing"] = _server_timing(
            {key: (end - start) * 1000 for key, (start, end) in spans.items()}
        )
    return response


async def serve(request: Request) -> Response:
    started = time.monotonic()
    labels = ["none", "other"]
    client = request.headers.get("x-starpulse-client", "")
    try:
        return await _run(request, labels, client)
    finally:
        request_durations.observe("/graphql", frozenset(), b"", client, time.monotonic() - started, *labels)


_DECLARED = Op(
    "Query or subscribe to tasks, the board and ledger occurrences over GraphQL",
    BODIES["graphql"],
    GraphqlRequest,
    extra=(
        (
            "200",
            "text/event-stream",
            "A subscription: one `next` event per change, after `from` for `tasks`, `jobs` and `scheduler` (`occurrences` and `health` first send current state); a `tasks` change its `filter` drops has null cards, and a filter naming `archived`, `doneWithinDays`, `pull` or `cites` is refused with 400",
        ),
        ("400", "application/json", "The body or the subscription is refused: `errors` says why", GraphqlBadRequest),
        ("413", "application/json", "The body is over the size limit", GraphqlTooLarge),
        (
            "404",
            "application/json",
            "An `occurrences` subscription for an event no workflow is tied to",
            GraphqlNotFound,
        ),
        (
            "410",
            "application/json",
            "The `from` position is no longer held: the error code is `REREAD`, and the client reads the task list again",
            GraphqlGone,
        ),
    ),
    description=(
        "Reads tasks (filtered by a `TaskFilter`), the board and a ledger's occurrences; subscriptions (`tasks`, "
        "`occurrences`, `jobs`, `scheduler`, `health`) stream changes as server-sent events. "
        f"The Query and Task types it serves:\n\n```graphql\n{task_graphql.outline('Query', 'Task')}\n```"
    ),
)
routes: list[ApiRoute] = [WriteRoute("/graphql", ("POST",), serve, op=_DECLARED)]


if __name__ == "__main__":  # python -m starpulse.views.adapters.inbound.api.graphql writes schemas/tasks.graphql
    SDL.write_text(print_schema(STRAWBERRY) + "\n")
