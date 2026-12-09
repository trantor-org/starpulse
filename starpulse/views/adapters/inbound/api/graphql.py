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
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from functools import lru_cache, partial
from inspect import isawaitable
from typing import Annotated, Any, cast
from uuid import uuid4

import strawberry
from anyio import from_thread, to_thread
from graphql import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLError,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLOutputType,
    GraphQLResolveInfo,
    InlineFragmentNode,
    OperationDefinitionNode,
    OperationType,
    SelectionNode,
    execute,
    get_named_type,
    get_operation_ast,
    parse,
    validate,
)
from graphql.execution import get_argument_values, get_variable_values
from graphql.execution.incremental.incremental_executor import IncrementalExecutor
from graphql.pyutils import Undefined
from opentelemetry import trace
from pydantic_core import to_json
from starlette.requests import Request
from starlette.responses import Response
from strawberry.printer import print_schema
from strawberry.schema.config import StrawberryConfig
from strawberry.schema.schema_converter import GraphQLCoreConverter

from starpulse.board.adapters.search import EmbeddingError
from starpulse.board.model.feed.views import CARD_FIELDS
from starpulse.board.model.view import skill_of
from starpulse.contracts import task_graphql
from starpulse.contracts.adapters import Move
from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.graphql import (
    GraphqlBadRequest,
    GraphqlGone,
    GraphqlNotFound,
    GraphqlRequest,
    GraphqlTooLarge,
)
from starpulse.contracts.api.dto.task_graph import (
    ID,
    GraphBoard,
    GraphTask,
    Health,
    JobChange,
    Occurrence,
    OccurrenceChange,
    OccurrencePage,
    PullRequest,
    SchedulerChange,
    SchedulerRead,
    TaskChange,
    TaskPage,
)
from starpulse.contracts.task_graphql import SDL
from starpulse.contracts.task_keys import DEFAULT_PREFIX
from starpulse.event_log.readmodel.hot_sql import Shape
from starpulse.event_log.stream import Unavailable
from starpulse.github.model.pulls import cited_pull, pull_url
from starpulse.views.adapters.inbound.api.answering import answer, on_worker, seams
from starpulse.views.adapters.inbound.api.graphql_types import Types, default_resolver
from starpulse.views.adapters.inbound.api.streams import scheduler_change
from starpulse.views.adapters.inbound.api.table import ApiRoute, WriteRoute
from starpulse.views.adapters.inbound.api.tasks import stored_record, stored_records
from starpulse.views.adapters.inbound.api.writing import refused
from starpulse.views.adapters.outbound import request_durations
from starpulse.views.application.queries.responses import spend_response, task_pulls
from starpulse.views.model.encoding import encode, milestone_done, recent_settled

#: The resolver of each field a type answers, by the type's model: `Types` attaches them to the Strawberry fields.
_RESOLVERS: dict[type, dict[str, Callable[..., Any]]] = {
    model: {} for model in (GraphTask, TaskPage, Occurrence, PullRequest, GraphBoard)
}
_QUERY: dict[str, Callable[..., Any]] = {}


def _on(resolvers: dict[str, Callable[..., Any]]) -> Callable[[str], Callable[[Any], Any]]:
    def named(name: str) -> Callable[[Any], Any]:
        def register(resolver: Any) -> Any:
            resolvers[name] = resolver
            return resolver

        return register

    return named


query = _on(_QUERY)
task = _on(_RESOLVERS[GraphTask])
task_list = _on(_RESOLVERS[TaskPage])
occurrence = _on(_RESOLVERS[Occurrence])
pull_request = _on(_RESOLVERS[PullRequest])
board = _on(_RESOLVERS[GraphBoard])


#: The `Task` fields whose resolver costs a store read a card of a list, which a stored view query must not select.
RECORD_FIELDS: set[str] = set()


def _reads_record(name: str) -> Callable[[Any], Any]:
    RECORD_FIELDS.add(name)
    return task(name)


#: The row columns and derived parts (`BoardFeed.listed`) each `Task` field of a listed card is drawn from, beyond its
#: key and lane; a list selecting a field this does not name reads every card whole.
_CARD_READS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(("__typename", "id", "key", "state", "lanePath", "machinePath", "planRevisions", "events"), ()),
    "creation": (),
    "uuid": ("uuid",),
    "aliases": ("aliases",),
    **dict.fromkeys(("moves", "spend", "spendSplits", "runs", "matches", "links"), ()),
    **{name: (name,) for name in ("impact", "urgency", "tier", "source", "frozen")},
    "created": ("created_at",),
    "entered": ("entered_at",),
    "prs": ("prs",),
    **dict.fromkeys(("description", "pauseReason"), ("description",)),
    **{name: (name,) for name in ("title", "assignee", "labels", "type")},
    **{name: (name,) for name in ("milestone", "dependencies")},
    "machineStates": ("entered_at",),
    **{name: (name,) for name in ("workable", "criteria", "readable", "phase", "substate")},
    "model": ("profile", "kind", "size"),
    "previousLane": ("previous",),
    "skill": ("skill", "substate"),
    "sessionActivity": ("assignee", "active"),
    "awaiting": ("actor_memory", "assignee", "active"),
    "resumeHeld": ("actor_memory",),
    "replyOwed": ("actor_memory",),
    "slotHeld": ("actor_memory",),
    "updatedAt": ("updated_at",),
    "startCriteria": ("start_criteria",),
    "ask": ("ask",),
    "follows": ("follows",),
    "released": ("released",),
}
#: What each `TaskFilter` field narrows the cards on, beyond their id and lane.
_FILTER_READS = {
    "q": ("title", "labels"),
    "label": ("labels",),
    "type": ("type",),
    "profile": ("profile", "kind", "size"),
    "source": ("source",),
    "milestone": ("milestone",),
    "assignee": ("assignee",),
    "finishedWithinDays": ("entered_at",),
}
#: The `TaskFilter` fields a subscription refuses, as no change carries what they narrow on.
_UNFOLLOWED = ("archived", "finishedWithinDays", "similarTo", "pull")
#: The `TaskFilter` fields that only narrow the board's live tasks, so SQL writes the cards of a read naming these.
_WRITABLE = frozenset({"status", "q", "label", "type", "profile", "source", "milestone", "assignee"})
#: The most tasks a `similarTo` filter ranks.
_SIMILAR = 100
_DAY = 86400.0
#: The most rows an occurrences read serves at once.
_PAGE_LIMIT = 100


async def _worker(info: strawberry.Info, call: Any, *args: Any) -> Any:
    sent = time.perf_counter()
    phases: list[tuple[float, float]] = info.context.setdefault("phases", [])

    def run() -> Any:
        began = time.perf_counter()
        try:
            return call(*args)
        finally:  # a list append is atomic across the threads; the request's span sums the hops' waits and runs
            phases.append((began - sent, time.perf_counter() - began))

    return await to_thread.run_sync(run, limiter=info.context["workers"])


def _together(info: strawberry.Info, call: Any, *args: Any) -> asyncio.Future[Any]:
    """`call` on a worker thread, sharing one hop with every other call asked for before the loop starts that hop: a hop
    a read costs more CPU than a one-task read's own work."""
    if (queued := info.context.get("queued")) is None:
        queued = info.context["queued"] = []
        info.context["hop"] = asyncio.ensure_future(_hop(info))
    queued.append(partial(call, *args))
    return asyncio.ensure_future(_shared(info.context["hop"], len(queued) - 1))


async def _hop(info: strawberry.Info) -> list[tuple[Any, Exception | None]]:
    calls = info.context.pop("queued")
    return await _worker(info, lambda: [_outcome(call) for call in calls])


def _outcome(call: Callable[[], Any]) -> tuple[Any, Exception | None]:
    try:
        return call(), None
    except Exception as error:  # raised to its own caller alone, so the others sharing the hop still answer
        return None, error


async def _shared(hop: asyncio.Future[list[tuple[Any, Exception | None]]], at: int) -> Any:
    value, error = (await hop)[at]
    if error is not None:
        raise error
    return value


def _holds(agent: dict, text: str) -> bool:
    needle = text.lower()
    return any(needle in field.lower() for field in (agent["id"], agent["title"], *agent["labels"]))


@strawberry.input(
    name="TaskFilter",
    description="Which tasks a `tasks` read or subscription keeps: every field it names must hold, and a null field is one it does not name.",
)
class TaskFilter:
    ids: list[strawberry.ID] | None = strawberry.field(default=None, description="The tasks with these ids.")
    status: list[str] | None = strawberry.field(
        default=None, description="The tasks in one of these lanes, by name or id (`In Progress`, `in_progress`)."
    )
    archived: bool | None = strawberry.field(
        default=None,
        description="True: the archived tasks only, newest first. False: the board's tasks less the archived ones. Null: the board's open\n"
        "tasks and the Done ones it still draws, and archived tasks too when `ids`, `finishedWithinDays` or `similarTo` names them.",
    )
    q: str | None = strawberry.field(
        default=None, description="The tasks whose id, title or a label holds it, case aside."
    )
    label: str | None = strawberry.field(default=None, description="The tasks carrying this label.")
    type: str | None = strawberry.field(default=None, description="The tasks of this type (`spike`).")
    profile: str | None = strawberry.field(
        default=None, description="The tasks routed to this agent profile (`Task.model`)."
    )
    milestone: strawberry.ID | None = strawberry.field(default=None, description="The tasks of this milestone.")
    assignee: str | None = strawberry.field(default=None, description="The tasks this session holds.")
    finishedWithinDays: int | None = strawberry.field(
        default=None,
        description="The tasks in a done lane that entered it in the last this many days; with `similarTo`, the open tasks\n"
        "too, as the index ranks only these.",
    )
    similarTo: str | None = strawberry.field(
        default=None,
        description="The 100 tasks the search index ranks most like this text, in its order; a server with no index refuses it.",
    )
    source: str | None = strawberry.field(
        default=None, description="The tasks filed under this source: an incident or alert source's tasks."
    )
    machine: str | None = strawberry.field(
        default=None, description="The tasks this machine holds (`board` for every board task)."
    )
    machineState: str | None = strawberry.field(
        default=None, description="With `machine`: the tasks in this state of it."
    )
    pull: str | None = strawberry.field(
        default=None,
        description="The tasks with a `delivers` or `cites` link to this pull request (`owner/name#7`).",
    )


def _named(narrowing: Any, roles: Any) -> dict[str, Any]:
    """The `TaskFilter` fields a filter names, a null one naming nothing, with `status` and `machineState` as state ids
    where the board's roles know the label."""
    fields = narrowing if isinstance(narrowing, Mapping) else vars(narrowing) if narrowing is not None else {}
    named = {name: value for name, value in fields.items() if value is not None}
    if "machineState" in named:
        named["machineState"] = roles.keyed(named["machineState"])
    if "status" in named:
        named["status"] = [roles.keyed(status) for status in named["status"]]
    return named


def _keeps(
    agent: dict, narrowing: Mapping[str, Any], placed: Mapping[str, str] | None, finished: tuple[str | None, float]
) -> bool:
    """Whether `agent` holds every field `narrowing` names: `placed` is each task's state on the filter's machine, and
    `finished` the done lane and the time a task must have entered it at or after."""
    state = placed.get(agent["id"]) if placed is not None else None
    return (
        ("ids" not in narrowing or agent["id"] in narrowing["ids"])
        and ("status" not in narrowing or agent["state"] in narrowing["status"])
        and ("q" not in narrowing or _holds(agent, narrowing["q"]))
        and ("label" not in narrowing or narrowing["label"] in agent["labels"])
        and all(
            agent.get(name) == narrowing[name]
            for name in ("milestone", "assignee", "source", "type")
            if name in narrowing
        )
        and ("profile" not in narrowing or agent["model"] == narrowing["profile"])  # a slim Done card has `model` only
        and (placed is None or state is not None and narrowing.get("machineState") in (None, state))
        and ("finishedWithinDays" not in narrowing or agent["state"] == finished[0] and agent["entered"] >= finished[1])
    )


def _archived_page(
    feed: Any, milestone: str | None, limit: int, offset: int, label: str | None
) -> tuple[list[dict], int]:
    return feed.archived_cards(None, None, milestone, limit, offset, label), feed.archived_count(milestone, label)


def _candidates(feed: Any, reads: list[set[str]], narrowing: Mapping[str, Any], since: float | None) -> list[dict]:
    """The cards `narrowing` picks from before it narrows them: the archived ones, the board's, or both when it names
    tasks by id or finish, the board's first. Ids it names are the only cards read."""
    archived, ids = narrowing.get("archived"), narrowing.get("ids")
    if archived:
        return feed.archived_cards(ids, since, label=narrowing.get("label"))
    board = feed.listed(*reads, only=ids)
    if archived is False:
        done = feed.roles.done
        settled = {card["id"] for card in feed.archived_cards([a["id"] for a in board if a["state"] == done])}
        return [agent for agent in board if agent["id"] not in settled]
    if ids is None and since is None:
        return board
    held = {agent["id"] for agent in board}
    return board + [card for card in feed.archived_cards(ids, since) if card["id"] not in held]


def _placed(feed: Any, narrowing: Mapping[str, Any], cards: list[dict]) -> dict[str, str] | None:
    """Each task's state on the filter's machine (`board`: its lane), or None when it names no machine."""
    machine = narrowing.get("machine")
    if machine is None:
        return None
    if machine not in feed.machines:
        raise GraphQLError(f"unknown machine {machine}")
    placed = cards if machine == "board" else [agent for name, agent in feed.machine_agents() if name == machine]
    return {agent["id"]: agent["state"] for agent in placed}


def _linked(feed: Any, pull: str) -> list[str]:
    if not (named := cited_pull(pull)):
        raise GraphQLError(f"pull takes `owner/name#N`, not {pull!r}")
    return feed.citing(f"change:github:{named.repo}:{named.number}", any_case=True)


def _similar(info: strawberry.Info, text: str, since: float | None) -> list[str]:
    index = info.context["api"].services.search
    if index is None:
        raise GraphQLError("similarTo needs the search index, which this server does not run")
    try:
        return [hit["task"] for hit in index.search(text, _SIMILAR, finished_since=since, located=False)]
    except EmbeddingError as exc:
        raise GraphQLError(f"similarTo cannot search by meaning: {exc}") from exc


def _pins(api: Any, keys: set[str]) -> dict[str, list[dict]]:
    pins = api.history.sessions(keys)
    return {key: [{"harness": api.services.harness, **pin} for pin in pins[key]] for key in keys}


def _task_field_type(name: str) -> GraphQLOutputType:
    return cast(GraphQLObjectType, SCHEMA.type_map["Task"]).fields[name].type


@lru_cache(maxsize=1 << 15)  # a left Stay rarely changes, and projecting every one on each read outlasts its budget
def _stay_json(shape: Shape, stay_of: Callable[[tuple], dict], row: tuple) -> bytes:
    kind = get_named_type(_task_field_type("stays"))
    return to_json(_project(kind, stay_of(row), shape))


def _written_stays(api: Any, shape: Shape, keys: set[str]) -> dict[str, str]:
    found = api.history.stay_rows(keys)
    return {
        key: f"[{b','.join(_stay_json(shape, api.history.stay_of, row) for row in rows).decode()}]"
        for key, rows in found.items()
    }


def _written_sessions(api: Any, shape: Shape, keys: set[str]) -> dict[str, str]:
    kind = _task_field_type("sessions")
    return {key: to_json(_project(kind, pins, shape)).decode() for key, pins in _pins(api, keys).items()}


#: The `Task` list fields the History answers for many task keys at once, which written cards take too: each as the
#: JSON array of each key's.
_HISTORY_LISTS: dict[str, Callable[[Any, Shape, set[str]], dict[str, str]]] = {
    "sessions": _written_sessions,
    "stays": _written_stays,
}


# The history list field `name` of each task in `ids`, as the JSON the executor answers its `shape` with.
def _history_list(api: Any, name: str, shape: Shape, ids: list[str]) -> dict[str, str]:
    keys = {task: _history_key(task, api.feed) for task in ids}
    found = _HISTORY_LISTS[name](api, shape, set(keys.values()))
    return {task: found[key] for task, key in keys.items()}


def _written(api: Any, shape: Shape, narrowing: Mapping[str, Any]) -> tuple[str, int]:
    """The live Tasks `narrowing` keeps as `feed.cards` writes them: a filter reads only what it narrows on."""
    feed, only = api.feed, None
    if narrowing:
        reads = {read for name in narrowing for read in _FILTER_READS.get(name, ())}
        finished = (feed.roles.done, 0.0)
        only = [agent["id"] for agent in feed.listed(reads) if _keeps(agent, narrowing, None, finished)]
    listed = {key: partial(_history_list, api, name, sub or ()) for key, name, sub in shape if name in _HISTORY_LISTS}
    return feed.cards(shape, only, listed)


async def _position(info: strawberry.Info) -> int:
    try:
        return await _worker(info, info.context["api"].snapshots.position)
    except Unavailable as exc:
        raise GraphQLError("the Board's changes are unavailable; retry shortly") from exc


@query("tasks")
async def _tasks(
    info: strawberry.Info, filter: TaskFilter | None = None, offset: int = 0, limit: int | None = None
) -> dict:
    if offset < 0 or limit is not None and limit < 1:
        raise GraphQLError("tasks takes an offset of 0 or more and a limit of 1 or more")
    asked = {node.name.value for node in _selected(info._raw_info)}
    info.context.setdefault("asked", set()).update(asked)
    # read before the cards: a change after it is replayed, none is missed. Only when selected: it asks the stream.
    position = await _position(info) if "position" in asked else 0
    narrowing = _named(filter, info.context["feed"].roles)
    if not narrowing and asked.isdisjoint({"items", "total"}):
        return {"position": position}  # nothing asked of the tasks, so none is listed; a filter is still checked
    spliced = info.context.get("spliced")
    whole = narrowing.keys() <= _WRITABLE and limit is None and offset == 0
    if spliced is not None and whole and (shape := _card_shape(info._raw_info)) is not None:
        with suppress(_Unplain, GraphQLError, TypeError, ValueError):  # the executor's path names what is wrong
            array, total = await _worker(info, _written, info.context["api"], shape, narrowing)
            return {"position": position, "items": _splice(info, array, total), "total": total}
    feed = info.context["feed"]
    ranked = None
    if "pull" in narrowing:
        linked = await _worker(info, _linked, feed, narrowing["pull"])
        narrowing["ids"] = [task for task in linked if task in narrowing.get("ids", linked)]
    days = narrowing.get("finishedWithinDays")
    since = None if days is None else info.context["api"].clock() - days * _DAY
    if "similarTo" in narrowing:
        ranked = await _worker(info, _similar, info, narrowing["similarTo"], since)
        narrowing["ids"] = [task for task in ranked if task in narrowing.get("ids", ranked)]
        narrowing.pop("finishedWithinDays", None)  # the index ranked only the open tasks and those finished since
    if limit is not None and narrowing.keys() <= {"archived", "milestone", "label"} and narrowing.get("archived"):
        # a page of the archive walks one index range until it is full, never loading every archived card; that index holds
        # the labels, so with no milestone a labelled page or count reads no row of a Task without the label
        milestone, label = narrowing.get("milestone"), narrowing.get("label")
        # one hop for both: each hop waits for the loop and the interpreter again, a wait that is most of this read's own
        items, total = await _worker(info, _archived_page, feed, milestone, limit, offset, label)
        listed = {agent["id"]: agent for agent in items}
        info.context.setdefault("lists", {}).update({id(agent): listed for agent in items})
        return {"position": position, "items": items, "total": total}
    agents = await _worker(info, _candidates, feed, _card_reads(info._raw_info, narrowing), narrowing, since)
    placed = await _worker(info, _placed, feed, narrowing, agents) if "machine" in narrowing else None
    finished = (feed.roles.done, since or 0.0)
    found = [agent for agent in agents if _keeps(agent, narrowing, placed, finished)]
    if ranked is not None:
        found.sort(key=lambda agent: ranked.index(agent["id"]))
    items = found[offset : None if limit is None else offset + limit]
    listed = {agent["id"]: agent for agent in items}
    info.context.setdefault("lists", {}).update({id(agent): listed for agent in items})
    return {"position": position, "items": items, "total": len(found)}


#: The nested fields with a resolver that `ViewMethods.cards` writes all the same.
_WRITTEN = frozenset({("PullRequest", "files")})


class _Spliced(list):
    """A `tasks` items list the feed wrote as JSON: its one token, which `_run` replaces in the encoded body by the array."""


def _splice(info: strawberry.Info, array: str, rows: int) -> _Spliced:
    """The list whose JSON is `array` of `rows` entries, which `_run` writes into the body as it stands."""
    token = f"spliced-{uuid4().hex}"
    info.context["spliced"][token] = array, rows
    return _Spliced([token])


def _list_selection(info: strawberry.Info) -> Shape | None:
    """The resolving list field's selection as a shape when its JSON may be spliced: one undirected field, every one it
    selects plain, in a request whose body `_run` encodes."""
    raw = info._raw_info
    if info.context.get("spliced") is None or len(raw.field_nodes) != 1 or raw.field_nodes[0].directives:
        return None
    return _plain(get_named_type(raw.return_type), _spread(raw, raw.field_nodes[0].selection_set.selections))


def _card_shape(info: GraphQLResolveInfo) -> Shape | None:
    """The `tasks` field's one plain `items` selection, its fragments spread in, as `ViewMethods.cards` takes it, else
    None: an alias clash, argument, directive or field the feed does not write takes the executor's path."""
    if len(info.field_nodes) != 1:
        return None
    selections = info.field_nodes[0].selection_set.selections
    if not all(isinstance(node, FieldNode) and not node.directives for node in selections):
        return None
    items = [node for node in selections if node.name.value == "items"]
    if len(items) != 1 or items[0].alias is not None or items[0].selection_set is None:
        return None
    return _plain(
        SCHEMA.type_map["Task"], _spread(info, items[0].selection_set.selections), CARD_FIELDS | _HISTORY_LISTS.keys()
    )


def _spread(
    info: GraphQLResolveInfo, selections: Iterable[SelectionNode], seen: set[str] | None = None
) -> list[SelectionNode]:
    """`selections` with each undirected fragment spread and untyped inline fragment replaced by its own, so a view's
    card fragment reads as the fields it names; a directive or a type condition stays, for `_plain` to refuse. As in
    `_fields`, a fragment spread twice is read once."""
    seen = set() if seen is None else seen
    spread: list[SelectionNode] = []
    for node in selections:
        if isinstance(node, FragmentSpreadNode) and not node.directives and node.name.value in info.fragments:
            if node.name.value not in seen:
                seen.add(node.name.value)
                spread += _spread(info, info.fragments[node.name.value].selection_set.selections, seen)
        elif isinstance(node, InlineFragmentNode) and not node.directives and node.type_condition is None:
            spread += _spread(info, node.selection_set.selections, seen)
        else:
            spread.append(node)
    return spread


def _plain(
    kind: Any, selections: Iterable[SelectionNode], names: frozenset[str] | None = None, written: frozenset = _WRITTEN
) -> Shape | None:
    """`selections` on `kind` as a shape: each field's response key, name and subselection; None when one is not a
    plain field of `names` (a nested one: of no resolver, `written` aside), or two share a key."""
    shape = []
    for node in selections:
        if not isinstance(node, FieldNode) or node.arguments or node.directives:
            return None
        name = node.name.value
        field = kind.fields.get(name)
        if field is None or (
            name not in names if names is not None else _resolved(field) and (kind.name, name) not in written
        ):
            return None
        sub = None
        if node.selection_set is not None:
            sub = _plain(get_named_type(field.type), node.selection_set.selections, written=written)
            if sub is None:
                return None
        shape.append(((node.alias or node.name).value, name, sub))
    return tuple(shape) if len({key for key, _, _ in shape}) == len(shape) else None


def _fields(
    info: GraphQLResolveInfo, selections: Iterable[SelectionNode], spread: set[str] | None = None
) -> Iterator[FieldNode]:
    """The fields `selections` names, behind any fragment spreads and inline fragments around them; a fragment
    spread twice is read once, so a document of doubled spreads is linear, not exponential."""
    spread = set() if spread is None else spread
    for node in selections:
        if isinstance(node, FieldNode):
            yield node
        elif isinstance(node, FragmentSpreadNode | InlineFragmentNode):
            if isinstance(node, FragmentSpreadNode):
                if node.name.value in spread:
                    continue
                spread.add(node.name.value)
                fragment = info.fragments[node.name.value]
            else:
                fragment = node
            yield from _fields(info, fragment.selection_set.selections, spread)


def _selected(info: GraphQLResolveInfo) -> Iterator[FieldNode]:
    # The fields selected under the resolving field.
    return _fields(info, (node for field in info.field_nodes for node in field.selection_set.selections))


def _card_reads(info: GraphQLResolveInfo, filters: Iterable[str]) -> list[set[str]]:
    """The `BoardFeed.listed` reads the `tasks` field's `items` and `filters` need, as its arguments: none, so every
    read, when it selects a field `_CARD_READS` does not name."""
    items = [node for node in _selected(info) if node.name.value == "items" and node.selection_set]
    names = {field.name.value for item in items for field in _fields(info, item.selection_set.selections)}
    if not names <= _CARD_READS.keys():
        return []
    return [
        {read for name in names for read in _CARD_READS[name]}
        | {read for name in filters for read in _FILTER_READS.get(name, ())}
    ]


#: The feed reads each done field of a page answers from.
_DONE_READS = {
    "settled": ("settled",),
    "milestoneDone": ("settled", "milestone_counts"),
    "archivedToday": ("archived_today",),
}


def _done(parent: dict, info: strawberry.Info) -> asyncio.Future:
    # The done reads the query's `tasks` fields ask for, once per page and in one worker hop: each hop costs CPU.
    if "done" not in parent:
        names = {read for name in info.context["asked"] for read in _DONE_READS.get(name, ())}
        feed = info.context["feed"]
        parent["done"] = asyncio.ensure_future(_worker(info, lambda: {name: getattr(feed, name)() for name in names}))
    return parent["done"]


async def _settled_data(parent: dict, info: strawberry.Info) -> dict:
    roles = {"done": info.context["feed"].roles.done}
    return {"settled": (await _done(parent, info))["settled"], "now": info.context["api"].clock(), "roles": roles}


@task_list("settled")
async def _settled(parent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    rows = [{"id": task_id, **entry} for task_id, entry in recent_settled(await _settled_data(parent, info)).items()]
    if (shape := _list_selection(info)) is not None:  # the entries' JSON is written whole, not field by field
        entries = [{key: row[name] for key, name, _ in shape} for row in rows]
        return _splice(info, to_json(entries).decode(), len(rows))
    return rows


@task_list("milestoneDone")
async def _milestone_done(parent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    counts = (await _done(parent, info))["milestone_counts"]
    done = milestone_done({**await _settled_data(parent, info), "milestone_done": counts})
    return [{"milestone": name, "done": count} for name, count in done.items()]


@task_list("archivedToday")
async def _archived_today(parent: strawberry.Parent[dict], info: strawberry.Info) -> int:
    return (await _done(parent, info))["archived_today"]


@task_list("machineTasks")
async def _machine_tasks(  # noqa: V103 -- `task_list` registers it
    info: strawberry.Info,
    only: str | None = None,
    trail: int | None = None,
    part: int | None = None,
    parts: int | None = None,
) -> list[dict]:
    share = None
    if part is not None or parts is not None:
        if part is None or parts is None or not 0 <= part < parts:
            raise GraphQLError("machineTasks takes `part` from 0 to `parts` - 1, with `parts`")
        share = (part, parts)
    if (shape := _list_selection(info)) is not None:
        with suppress(_Unplain, GraphQLError, TypeError, ValueError):  # the executor's path names what is wrong
            return _splice(info, *await _worker(info, info.context["feed"].machine_array, shape, only, trail, share))
    placed = await _worker(info, info.context["feed"].machine_agents, only, None, share)
    if trail is not None:
        placed = [
            (name, {**agent, "trail": agent["trail"][max(len(agent["trail"]) - trail, 0) :]}) for name, agent in placed
        ]
    return [{"machine": name, **agent} for name, agent in placed]


@task("machineTasks")
async def _own_machine_tasks(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    placed = await _worker(info, info.context["feed"].machine_agents, None, agent["id"])
    return [{"machine": name, **row} for name, row in placed]


#: The fields the task's id alone answers: its spend reads its Stays by that id, its split-out members the read
#: model's members records, its creation, lane path, machine path, stays, traces, events, sessions and plan revisions
#: the History, its machine tasks the machines' agents, its moves the board's rules over its stub row, its pull requests the stored row's.
_ID_ONLY = frozenset(
    {
        "id",
        "spend",
        "spendSplits",
        "creation",
        "lanePath",
        "machinePath",
        "machineTasks",
        "planRevisions",
        "events",
        "stays",
        "traces",
        "sessions",
        "moves",
        "prs",
        "__typename",
    }
)
#: The fields a lean card answers: the id-only ones and the machine states, which draw the card's state and entry.
_HISTORY_ONLY = _ID_ONLY | {"machineStates"}
#: The fields the task's stored file answers alone, an archived task's too.
_FILE_ONLY = frozenset({"id", "uuid", "key", "record", "archived", "entered", "finishedDependencies", "__typename"})


def _selects_only(info: GraphQLResolveInfo, names: frozenset[str]) -> bool:
    selections = (node for field in info.field_nodes if field.selection_set for node in field.selection_set.selections)
    return all(field.name.value in names for field in _fields(info, selections))


@query("task")
async def _task(info: strawberry.Info, id: strawberry.ID) -> dict | None:
    """A selection of history fields alone reads lean: the page's hover asks for nothing the board's rules decorate, and
    their per-lane verdicts and file reads cost far more than the history query behind it. A selection of the file's
    fields alone reads the task's file and nothing else, so it reaches an archived task, which the board holds no card
    of, and spares a held one its card."""
    if _selects_only(info._raw_info, _FILE_ONLY):
        file = await _file(id, info)
        return None if file is None else {"id": file["key"], "uuid": file["id"], "entered": file["entered"]}
    if _selects_only(info._raw_info, _ID_ONLY):
        return await _worker(info, info.context["feed"].named, id)
    return await _worker(
        info, partial(info.context["feed"].held, lean=_selects_only(info._raw_info, _HISTORY_ONLY)), id
    )


async def _file(task_id: str, info: strawberry.Info) -> dict | None:
    """The task's file as `stored_record` answers it, read once per query however many fields ask; None for a task the
    board holds no file of."""
    files = info.context.setdefault("files", {})
    if task_id not in files:
        files[task_id] = asyncio.ensure_future(_read_file(task_id, info))
    return await files[task_id]


async def _read_file(task_id: str, info: strawberry.Info) -> dict | None:
    if (body := _answered(*await _worker(info, stored_record, info.context["api"], task_id))) is None:
        return None
    files = info.context["files"]
    files[body["key"]] = files[task_id]  # an alias or UUID read is the task's own key's read
    return body


async def _held_file(agent: dict, info: strawberry.Info) -> dict:
    """The file of a card: a list's are all read together, on one thread."""
    if id(agent) not in info.context.get("lists", {}):
        file = await _file(agent["id"], info)
    else:
        api = info.context["api"]

        def read(cards: list[dict]) -> dict[str, tuple[int, dict]]:
            return stored_records(api, [card["id"] for card in cards])

        file = _answered(*await _listed(agent, info, "files", read))
    if file is None:
        raise GraphQLError(f"{agent['id']} has no record to read")
    return file


def _answered(status: int, body: dict) -> dict | None:
    """`stored_record`'s answer: the file, None when the board holds none, else its error raised."""
    if status == 404:
        return None
    if status != 200:
        raise GraphQLError(body["error"])
    return body


@_reads_record("record")
async def _stored(agent: strawberry.Parent[dict], info: strawberry.Info) -> dict:
    return (await _held_file(agent, info))["record"]


@_reads_record("archived")
async def _archived(agent: strawberry.Parent[dict], info: strawberry.Info) -> bool:
    return (await _held_file(agent, info))["archived"]


@_reads_record("finishedDependencies")
async def _finished_dependencies(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[str]:
    named = (await _held_file(agent, info))["record"].get("dependencies") or []
    if (listed := info.context.get("lists", {}).get(id(agent))) is None:
        return await _worker(info, info.context["feed"].finished, named)
    files = await info.context["reads"]["files", id(listed)]  # the whole list's, which `_held_file` just read

    def read(cards: list[dict]) -> dict[str, set[str]]:
        every = {dep for _, body in files.values() for dep in body.get("record", {}).get("dependencies") or []}
        return dict.fromkeys((card["id"] for card in cards), set(info.context["feed"].finished(every)))

    done = await _listed(agent, info, "finishedDependencies", read)
    return [dep for dep in named if dep in done]


@query("finished")
async def _finished(info: strawberry.Info, ids: list[strawberry.ID]) -> list[str]:
    return await _worker(info, info.context["feed"].finished, ids)


@query("doneWithSource")
async def _done_with_source(info: strawberry.Info, source: str) -> list[str]:
    return await _worker(info, info.context["feed"].done_with_source, source)


@query("occurrences")
async def _occurrences(info: strawberry.Info, event: str, offset: int = 0, limit: int = 50) -> dict | None:
    if offset < 0 or not 0 < limit <= _PAGE_LIMIT:
        raise GraphQLError(f"occurrences takes an offset of 0 or more and a limit from 1 to {_PAGE_LIMIT}")
    return await _worker(info, info.context["feed"].ledger_rows, event, offset, limit)


@occurrence("child")
def _child(row: strawberry.Parent[dict], info: strawberry.Info) -> bool:
    return "appliedBy" in row


@query("scheduler")
async def _scheduler(info: strawberry.Info) -> dict:
    api = info.context["api"]
    if (scheduler := api.services.scheduler) is None:
        raise GraphQLError("this instance runs no scheduler")
    position, status = await _worker(info, lambda: (api.snapshots.position(), scheduler.served_status()))
    return {"position": position, "status": scheduler_change(status)}


@query("board")
def _board() -> dict:
    return {}


@board("columns")
def _columns(info: strawberry.Info) -> list[dict]:
    return _prioritised([s for s in info.context["feed"].machines["board"]["states"] if not s.get("hidden")])


def _prioritised(states: list[dict]) -> list[dict]:
    """`states` each with its `priority`, zero where the machine declares none, as the page draws it."""
    return [{"priority": 0, **state} for state in states]


@board("roles")
def _roles(info: strawberry.Info) -> dict:
    return info.context["feed"].roles.wire()


@board("taskPrefix")
def _task_prefix(info: strawberry.Info) -> str:
    keys = info.context["feed"].keys
    return (keys.prefix if keys else "") or DEFAULT_PREFIX


def _link(link: dict) -> dict:
    return {**link, "routes": link.get("routes", {}), "skill": link.get("skill", "")}


def _machine_definitions(feed: Any, only: str | None) -> list[dict]:
    machines = feed.machines
    names = ("board", *(name for name in machines if name != "board"))
    return [
        {
            **machines[name],
            "name": name,
            "states": _prioritised(machines[name]["states"]),
            "submachines": [_link(link) for link in machines[name].get("submachines", ())],
        }
        for name in names
        if only in (None, name)
    ]


@lru_cache(maxsize=16)  # a feed's machines are fixed when it starts, so each selection of them is written once
def _definitions_array(feed: Any, shape: Shape, only: str | None) -> tuple[str, int]:
    kind = SCHEMA.type_map["Machine"]
    machines = [_project(kind, machine, shape) for machine in _machine_definitions(feed, only)]
    return to_json(machines).decode(), len(machines)


@board("machines")
def _machines(info: strawberry.Info, only: str | None = None) -> list[dict]:
    feed = info.context["feed"]
    if (shape := _list_selection(info)) is not None:
        with suppress(_Unplain, GraphQLError, TypeError, ValueError):  # the executor's path names what is wrong
            return _splice(info, *_definitions_array(feed, shape, only))
    return _machine_definitions(feed, only)


async def _runs(info: strawberry.Info) -> dict:
    """The jobs and the runs error, read once per query however many fields ask."""
    if "runs" not in info.context:
        info.context["runs"] = asyncio.ensure_future(_worker(info, info.context["feed"].run_list))
    return await info.context["runs"]


@board("dags")
async def _dags(info: strawberry.Info) -> list[dict]:
    return (await _runs(info))["dags"]


@board("error")
async def _runs_error(info: strawberry.Info) -> str | None:
    return (await _runs(info))["error"]


@query("pull")
async def _pull(info: strawberry.Info, repo: str, number: int) -> dict | None:
    found = await _worker(info, task_pulls, info.context["pulls"], [pull_url(repo, number)])
    return found[0] if found else None


@task("model")
def _model(agent: strawberry.Parent[dict]) -> str | None:
    return agent.get("profile")


@task("uuid")
def _uuid(agent: strawberry.Parent[dict], info: strawberry.Info) -> str:
    return agent["uuid"] or agent["id"]


@task("key")
def _key(agent: strawberry.Parent[dict], info: strawberry.Info) -> str:
    return agent["id"]


@task("previousLane")
def _previous_lane(agent: strawberry.Parent[dict], info: strawberry.Info) -> str | None:
    return agent["previous"]


@task("runs")
async def _task_runs(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    if "task_runs" not in info.context:
        info.context["task_runs"] = asyncio.ensure_future(_runs_by_task(info))
    return (await info.context["task_runs"]).get(agent["id"], [])


async def _runs_by_task(info: strawberry.Info) -> dict[str, list[dict]]:
    """The scheduler runs that name a task, each once, newest first, by task id."""
    by: dict[str, dict[str, dict]] = {}
    for dag in (await _runs(info))["dags"]:
        for run in (*(dag.get("active") or ()), *(dag.get("failed") or ()), *(dag.get("closed") or ())):
            if run.get("task"):
                by.setdefault(run["task"], {}).setdefault(
                    run["runId"], {"startedAt": run["startedAt"], "status": run["status"], "url": run.get("url") or ""}
                )
    return {task: sorted(runs.values(), key=lambda run: run["startedAt"], reverse=True) for task, runs in by.items()}


@task("sessions")
async def _sessions(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    return await _listed_by_key(agent, info, "sessions", partial(_pins, info.context["api"]))


async def _listed(
    agent: dict,
    info: strawberry.Info,
    key: Any,
    read: Callable[[list[dict]], dict[str, Any]],
    hop: Callable[..., Awaitable[Any]] = _together,
) -> Any:
    """`read` of the cards, once per query however many fields ask. A card of the tasks list is read with every other
    card on one worker thread, never a thread hop a card, which a list of hundreds would hold the request pool with."""
    context = info.context
    listed = context.get("lists", {}).get(id(agent))
    scope = agent["id"] if listed is None else id(listed)
    reads = context.setdefault("reads", {})
    if (key, scope) not in reads:
        cards = [agent] if listed is None else list(listed.values())
        reads[key, scope] = asyncio.ensure_future(hop(info, read, cards))
    return (await reads[key, scope]).get(agent["id"])


async def _listed_by_key(
    agent: dict, info: strawberry.Info, key: Any, read: Callable[[set[str]], dict[str, Any]]
) -> Any:
    """`_listed` of a read the History answers for many task keys at once."""

    def listed(cards: list[dict]) -> dict[str, Any]:
        keys = {card["id"]: _history_key(card["id"], info.context["feed"]) for card in cards}
        found = read(set(keys.values()))
        return {card: found[held] for card, held in keys.items()}

    return await _listed(agent, info, key, listed, _worker)  # its own thread: History reads are long and run beside


async def _record(agent: dict, info: strawberry.Info, *, lean: bool = False) -> dict | None:
    """The task's record: a list's cards leave out what it holds. A `lean` read leaves out the verdicts of the board's
    rules, which only `readable` needs of one."""
    feed = info.context["feed"]

    def read(cards: list[dict]) -> dict[str, dict | None]:
        with feed.pinned_rows():
            return {card["id"]: feed.held(card["id"], lean=lean) for card in cards}

    return await _listed(agent, info, ("record", lean), read)


@task("phase")
def _phase(agent: strawberry.Parent[dict], info: strawberry.Info) -> str | None:
    return agent["stored"]["phase"]


@task("substate")
def _substate(agent: strawberry.Parent[dict], info: strawberry.Info) -> str | None:
    return agent["stored"]["substate"]


@task("skill")
def _skill(agent: strawberry.Parent[dict], info: strawberry.Info) -> dict | None:
    """The skill machine the stored flow name opens, drawn from the feed's machines."""
    name = agent["stored"]["skill"]
    machine = info.context["feed"].machines.get(name) if name else None
    return None if machine is None else skill_of(agent["stored"]["substate"], {"name": name, "machine": machine})


def _ref(agent: dict, key: str) -> dict:
    return {"id": key, "key": key}


@task("milestone")
def _milestone(agent: strawberry.Parent[dict]) -> dict | None:
    return _ref(agent, agent["milestone"]) if agent["milestone"] else None


@task("dependencies")
def _dependencies(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    """Each entry a task, or one criterion of it as `TASK-5#2` names it; a Needs attention hold is no entry yet."""
    out = []
    for entry in agent["dependencies"]:
        key, _, criterion = entry.partition("#")
        number = int(criterion) if criterion.isdigit() else None
        out.append({"kind": "TASK", "task": _ref(agent, key.strip()), "criterion": number, "question": None})
    return out


@task("slotHeld")
def _slot_held(agent: strawberry.Parent[dict]) -> bool | None:
    return True if agent.get("resume_held") or agent.get("slot_wanted") else None


@task("sessionActivity")
def _session_activity(agent: strawberry.Parent[dict], info: strawberry.Info) -> dict | None:
    return agent.get("session_activity")


def _drawn(agent: dict, info: strawberry.Info, key: str, empty: Any, *, lean: bool = False) -> Any:
    """The card's `key`, else, awaitable, its record's, for a card drawn without it (a Done task's dot); `empty` when
    neither holds it. A card holding it answers without a coroutine, which a list of hundreds would pay for each."""
    if key in agent:
        return agent[key] if agent[key] is not None else empty
    return _recorded(agent, info, key, empty, lean)


async def _recorded(agent: dict, info: strawberry.Info, key: str, empty: Any, lean: bool) -> Any:
    record = await _record(agent, info, lean=lean)
    return empty if record is None or record[key] is None else record[key]


@task("resumeHeld")
def _resume_held(agent: strawberry.Parent[dict]) -> bool:
    return bool(agent.get("resume_held"))


@task("replyOwed")
def _reply_owed(agent: strawberry.Parent[dict]) -> str | None:
    return agent.get("reply_owed")


@task("updatedAt")
def _updated_at(agent: strawberry.Parent[dict]) -> float:
    return agent.get("updated_at") or agent.get("entered") or 0.0


@task("startCriteria")
def _start_criteria(agent: strawberry.Parent[dict]) -> list[dict]:
    return agent.get("start_criteria") or []


@task("follows")
def _follows(agent: strawberry.Parent[dict]) -> str:
    return agent.get("follows") or ""


@task("criteria")
def _criteria(agent: strawberry.Parent[dict], info: strawberry.Info) -> Any:
    return _drawn(agent, info, "criteria", [], lean=True)


@task("pauseReason")
def _pause_reason(agent: strawberry.Parent[dict], info: strawberry.Info) -> Any:
    return _drawn(agent, info, "pause_reason", "", lean=True)


@task("readable")
def _readable(agent: strawberry.Parent[dict], info: strawberry.Info) -> Any:
    return _drawn(agent, info, "readable", "")


@task("description")
def _description(agent: strawberry.Parent[dict], info: strawberry.Info) -> Any:
    return _drawn(agent, info, "description", "", lean=True)


@_reads_record("moves")
async def _moves(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    """A list's cards leave their moves unjudged, so each is judged here, one read a card."""
    feed = info.context["feed"]

    def read(cards: list[dict]) -> dict[str, dict]:
        with feed.pinned_rows():
            return {card["id"]: feed.moves_of(card["id"]) for card in cards}

    out = []
    for to, raw in (await _listed(agent, info, "moves", read)).items():
        move = Move.read(raw)
        actors = [{"actor": actor, **verdict.model_dump()} for actor, verdict in move.actors.items()]
        out.append({"to": to, **move.model_dump(exclude={"actors"}), "actors": actors})
    return out


def _week(api: Any, task: str) -> tuple[bytes, int]:
    """The task's spend, read from its Stays' running totals and its recent peers'."""
    return spend_response(api.services.telemetry, task, api.clock())


@task("spend")
async def _spend(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    body, status = await _worker(info, _week, info.context["api"], agent["id"])
    report = json.loads(body)
    if status != 200:
        raise GraphQLError(report.get("error", "the spend cannot be read"))
    return report["spend"]


@task("spendSplits")
async def _spend_splits(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    return await _worker(info, info.context["feed"].spend_splits, agent["id"])


@task("prs")
def _task_prs(agent: strawberry.Parent[dict], info: strawberry.Info) -> Any:
    """The pull requests the task's row holds, the scalar fields a card draws: the list read's own, else one read of
    every card's row, no pull store read."""
    if (stored := agent.get("stored", {}).get("prs")) is not None:
        return stored
    feed = info.context["feed"]
    return _listed(agent, info, "prs", lambda cards: feed.stored_prs([card["id"] for card in cards]))


def _whole(record: dict, info: strawberry.Info) -> asyncio.Future[list[dict]]:
    """The pull store's whole record of `record`'s pull request, read once per query however many fields ask."""
    key = (record["repo"], record["number"])
    wholes = info.context.setdefault("wholes", {})
    if key not in wholes:
        wholes[key] = asyncio.ensure_future(_worker(info, task_pulls, info.context["pulls"], [pull_url(*key)]))
    return wholes[key]


def _lazy(field: str, *path: str) -> None:
    """Resolve a pull request's `field` from `path` of its own record when that holds it, else of the pull store's whole
    record: a task's row holds a card's scalar fields only, so the drawer's fields are read when asked."""
    first = path[0] if path else field

    async def resolve(record: strawberry.Parent[dict], info: strawberry.Info) -> Any:
        if first not in record:
            found = await _whole(record, info)
            record = found[0] if found else {}
        value: Any = record
        for step in path or (field,):
            value = (value or {}).get(step)
        return value

    pull_request(field)(resolve)


for _field in (
    "baseRefName",
    "headRefName",
    "headRefOid",
    "body",
    "requiredChecks",
    "unresolvedThreads",
    "updatedAt",
    "fetchedAt",
):
    _lazy(_field)
_lazy("files", "detail", "files")


def _history_key(task: str, feed: Any) -> str:
    return feed.keys.canonical(task) if feed.keys else task


@task("lanePath")
async def _lane_path(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    return await _listed_by_key(agent, info, "lanePath", info.context["api"].history.lane_paths)


@task("creation")
async def _creation(agent: strawberry.Parent[dict], info: strawberry.Info) -> dict | None:
    return await _worker(info, info.context["api"].history.creation, _history_key(agent["id"], info.context["feed"]))


@task("machineStates")
async def _machine_states(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    states = info.context["api"].history.machine_states
    return await _listed(
        agent,
        info,
        "machineStates",
        lambda cards: {
            card["id"]: [
                {"machine": "board", "state": card["state"], "since": card["entered"]},
                *states(_history_key(card["id"], info.context["feed"])),
            ]
            for card in cards
        },
    )


@task("machinePath")
async def _machine_path(agent: strawberry.Parent[dict], info: strawberry.Info, machine: str) -> dict:
    if machine not in info.context["feed"].machines:
        raise GraphQLError(f"unknown machine {machine}")
    path, steps = await _worker(
        info, info.context["api"].history.machine_path, _history_key(agent["id"], info.context["feed"]), machine
    )
    return {"path": path, "steps": steps}


@task("matches")
async def _matches(agent: strawberry.Parent[dict], info: strawberry.Info, words: str) -> list[dict]:
    index = info.context["api"].services.search
    if index is None:
        raise GraphQLError("matches needs the search index, which this server does not run")
    found = await _listed(agent, info, ("matches", words), lambda cards: index.matches(words, [c["id"] for c in cards]))
    return found or []


@task("planRevisions")
async def _plan_revisions(agent: strawberry.Parent[dict], info: strawberry.Info) -> int:
    return await _worker(
        info, info.context["api"].history.plan_revisions, _history_key(agent["id"], info.context["feed"])
    )


@task("stays")
async def _stays(agent: strawberry.Parent[dict], info: strawberry.Info, machine: str | None = None) -> list[dict]:
    if machine is not None and machine not in info.context["feed"].machines:
        raise GraphQLError(f"unknown machine {machine}")
    read = partial(info.context["api"].history.stays, machine=machine)
    return await _listed_by_key(agent, info, ("stays", machine), read)


@task("links")
async def _links(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    feed = info.context["feed"]

    def read(cards: list[dict]) -> dict[str, list]:
        with feed.pinned_rows():
            return {card["id"]: feed.links(card["id"]) for card in cards}

    return await _listed(agent, info, "links", read)


@task("traces")
async def _traces(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    return await _worker(info, info.context["api"].history.traces, _history_key(agent["id"], info.context["feed"]))


@task("events")
async def _events(agent: strawberry.Parent[dict], info: strawberry.Info, since: float) -> list[dict]:
    return await _worker(
        info, info.context["api"].history.task_events, _history_key(agent["id"], info.context["feed"]), since
    )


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
            "them (every one when null) after the first `offset`, in id order, or the order `archived` or `similarTo` names.",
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


def _resolved(field: Any) -> bool:
    """Whether a resolver, not the key of the source, answers `field`."""
    return field.extensions[GraphQLCoreConverter.DEFINITION_BACKREF].base_resolver is not None


_log = logging.getLogger(__name__)

#: The largest document and variables a request may send, in bytes.
LIMIT = 65536
#: The most `root.child` fields an `operation` label names, so a query selecting many fields cannot mint a series.
_LABEL_FIELDS = 4


#: The fields of a card whose resolver reads that card alone, so `_project` runs it itself.
_PROJECTED: dict[tuple[str, str], Callable[[dict], Any]] = {
    ("Task", "model"): _model,
    ("Task", "milestone"): _milestone,
    ("Task", "follows"): _follows,
}


class _Unplain(Exception):
    """A value `_project` leaves to the executor, which answers it or reports its error."""


def _project(kind: Any, value: Any, shape: Shape | None) -> Any:
    """`value` answered as `kind` with `shape`'s fields, as the executor answers a plain dict, `_PROJECTED` included."""
    if isinstance(kind, GraphQLNonNull):
        if value is None:
            raise _Unplain
        kind = kind.of_type
    if value is None:
        return None
    if callable(value):
        raise _Unplain
    if isinstance(kind, GraphQLList):
        if not isinstance(value, list | tuple):
            raise _Unplain
        return [_project(kind.of_type, item, shape) for item in value]
    if shape is None:
        serialized = kind.serialize(value)
        if serialized is None or serialized is Undefined:
            raise _Unplain
        return serialized
    if type(value) is not dict:
        raise _Unplain
    fields, answered = kind.fields, {}
    for key, name, sub in shape:
        resolve = _PROJECTED.get((kind.name, name))
        answered[key] = _project(fields[name].type, value.get(name) if resolve is None else resolve(value), sub)
    return answered


def _list_shape(item_type: GraphQLOutputType, field_details_list: Any, info: GraphQLResolveInfo) -> Shape | None:
    """The shape of a list of objects whose every field, however deep, is a plain undirected one, of no resolver but
    `_PROJECTED`'s."""
    kind = get_named_type(item_type)
    if not isinstance(kind, GraphQLObjectType) or kind.is_type_of is not None or kind.name.startswith("__"):
        return None  # an introspection type's fields are graphql-core's own: no Strawberry definition to read
    nodes = [details.node for details in field_details_list]
    if any(details.defer_usage for details in field_details_list) or any(
        node.directives or node.selection_set is None for node in nodes
    ):
        return None
    selections = _spread(info, [selection for node in nodes for selection in node.selection_set.selections])
    return _plain(kind, selections, written=frozenset(_PROJECTED))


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
    if name == "occurrences":
        return await on_worker(request, lambda: streams.ledger_changes(request, args["event"], render))
    follow = {"jobs": streams.job_changes, "scheduler": streams.scheduler_changes}.get(name, streams.task_changes)
    return await on_worker(request, lambda: follow(request, args["from"], render))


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
    succeeded, result = await _execute(payload, document, errors, held)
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
            "A subscription: one `next` event per change, after `from` for `tasks`, `jobs` and `scheduler` (`occurrences` and `health` first send current state); a `tasks` change its `filter` drops has null cards, and a filter naming `archived`, `finishedWithinDays`, `similarTo` or `pull` is refused with 400",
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
