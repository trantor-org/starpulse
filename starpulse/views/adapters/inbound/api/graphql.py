"""`POST /graphql`: the task list and task detail queries over the read model, the ledger's occurrences, and the subscriptions.

The tracked SDL (`schemas/tasks.graphql`) is bound with Ariadne and run by `ariadne.graphql()` from this endpoint, not
a mounted ASGI app. A resolver reads the feed on a request worker thread. The request-duration histogram carries the
operation name when a view's stored document declares it, else the `root.child` fields it selects, else `other`.

A list answers with the stream position it was read at. A `taskChanges`, `jobChanges` or `schedulerChanges` subscription from a position is
answered with an event stream (graphql-sse's distinct connections mode): one `next` event for each change after it, the
document's selection run on the change. A position the store no longer holds is answered with a 410 whose error code is `REREAD`.

An `occurrenceChanges` subscription holds one event's ledger: its first `next` event is the newest page (`head: true`),
each later one the rows that changed, with the merge ledger's strip and pins whole. An event no workflow is tied to is answered with a 404.

A `health` subscription takes no position: its first `next` event is the server's readiness components, build id, restarting
announcement and clock, and each later one follows a change of the components, the build or the restart.
"""

import asyncio
import json
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from functools import lru_cache, partial
from inspect import isawaitable
from typing import Any
from uuid import uuid4

from anyio import from_thread, to_thread
from ariadne import ObjectType, QueryType, graphql, make_executable_schema
from graphql import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLError,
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
from starlette.requests import Request
from starlette.responses import Response

from starpulse.board.model.feed.views import CARD_FIELDS
from starpulse.board.model.view import skill_of
from starpulse.contracts import task_graphql
from starpulse.contracts.adapters import Move
from starpulse.event_log.readmodel.queries import Shape
from starpulse.github.model.pulls import pull_url
from starpulse.machine_engine.model.board_lanes import lane_id
from starpulse.views.adapters.inbound.api.answering import answer, on_worker, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, WriteRoute
from starpulse.views.adapters.inbound.api.streams import scheduler_change
from starpulse.views.adapters.inbound.api.tasks import stored_record
from starpulse.views.adapters.inbound.api.writing import refused
from starpulse.views.adapters.outbound import request_durations
from starpulse.views.application.queries.responses import PAGE_LIMIT, spend_response, task_pulls
from starpulse.views.model.encoding import encode, milestone_done, recent_settled

#: The largest document and variables a request may send, in bytes.
LIMIT = 65536
#: The most `root.child` fields an `operation` label names, so a query selecting many fields cannot mint a series.
_LABEL_FIELDS = 4

query = QueryType()
task = ObjectType("Task")
task_list = ObjectType("TaskPage")
occurrence = ObjectType("Occurrence")
pull_request = ObjectType("PullRequest")
board = ObjectType("Board")


#: The `Task` fields whose resolver reads the task's record, one read a card of a list, which a list query must not select.
RECORD_FIELDS: set[str] = set()


def _reads_record(name: str) -> Callable[[Any], Any]:
    RECORD_FIELDS.add(name)
    return task.field(name)


#: The row columns and derived parts (`BoardFeed.listed`) each `Task` field of a listed card is drawn from, beyond its
#: key and lane; a list selecting a field this does not name reads every card whole.
_CARD_READS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(("__typename", "id", "key", "state", "lanePath", "machinePath", "planRevisions", "events"), ()),
    "uuid": ("uuid",),
    "aliases": ("aliases",),
    **dict.fromkeys(("moves", "spend", "interactive", "runs"), ()),
    **dict.fromkeys(("impact", "urgency", "tier", "source", "frozen"), ("meta",)),
    "created": ("created_at",),
    "entered": ("entered_at",),
    "prs": ("prs",),
    **dict.fromkeys(("description", "pauseReason"), ("description",)),
    **{name: (name,) for name in ("title", "assignee", "labels", "type")},
    **{name: (name, "meta") for name in ("milestone", "dependencies")},
    "machineStates": ("entered_at",),
    **{name: (name,) for name in ("workable", "criteria", "readable", "phase", "substate")},
    "model": ("meta", "labels"),
    "previousLane": ("previous",),
    "skill": ("skill", "substate"),
    "sessionActivity": ("assignee", "active"),
    "awaiting": ("actor_memory", "assignee", "active"),
}
#: What each `tasks` argument filters the cards on, beyond their id and lane.
_FILTER_READS = {"filter": ("title", "labels"), "source": ("meta",), "milestone": ("milestone",)}


async def _worker(info: GraphQLResolveInfo, call: Any, *args: Any) -> Any:
    return await to_thread.run_sync(call, *args, limiter=info.context["workers"])


def _holds(agent: dict, text: str) -> bool:
    needle = text.lower()
    return any(needle in field.lower() for field in (agent["id"], agent["title"], *agent["labels"]))


@query.field("tasks")
async def _tasks(
    _: Any,
    info: GraphQLResolveInfo,
    filter: str | None = None,
    source: str | None = None,
    lane: str | None = None,
    milestone: str | None = None,
    offset: int = 0,
    limit: int | None = None,
) -> dict:
    if offset < 0 or limit is not None and limit < 1:
        raise GraphQLError("tasks takes an offset of 0 or more and a limit of 1 or more")
    position = info.context[
        "api"
    ].snapshots.position()  # before the read: a change after it is replayed, none is missed
    spliced = info.context.get("spliced")
    whole = (filter, source, lane, milestone, limit) == (None,) * 5 and offset == 0
    if spliced is not None and whole and (shape := _card_shape(info)) is not None:
        array, total = await _worker(info, info.context["feed"].cards, shape)
        token = f"spliced-{uuid4().hex}"
        spliced[token] = array
        return {"position": position, "items": _Spliced([token]), "total": total}
    filters = [
        name for name, value in (("filter", filter), ("source", source), ("milestone", milestone)) if value is not None
    ]
    agents = await _worker(info, info.context["feed"].listed, *_card_reads(info, filters))
    found = [
        agent
        for agent in agents
        if (filter is None or _holds(agent, filter))
        and (source is None or agent["source"] == source)
        and (lane is None or agent["state"] == lane_id(lane))
        and (milestone is None or agent["milestone"] == milestone)
    ]
    items = found[offset : None if limit is None else offset + limit]
    listed = {agent["id"]: agent for agent in items}
    info.context.setdefault("lists", {}).update({id(agent): listed for agent in items})
    return {"position": position, "items": items, "total": len(found)}


class _Spliced(list):
    """A `tasks` items list the feed wrote as JSON: its one token, which `_run` replaces in the encoded body by the array."""


def _card_shape(info: GraphQLResolveInfo) -> Shape | None:
    """The `tasks` field's one plain `items` selection as `ViewMethods.cards` takes it, else None: a fragment, alias
    clash, argument, directive or field the feed does not write takes the executor's path."""
    if len(info.field_nodes) != 1:
        return None
    selections = info.field_nodes[0].selection_set.selections
    if not all(isinstance(node, FieldNode) and not node.directives for node in selections):
        return None
    items = [node for node in selections if node.name.value == "items"]
    if len(items) != 1 or items[0].alias is not None or items[0].selection_set is None:
        return None
    return _plain(SCHEMA.type_map["Task"], items[0].selection_set.selections, CARD_FIELDS)


def _plain(kind: Any, selections: Iterable[SelectionNode], names: frozenset[str] | None = None) -> Shape | None:
    """`selections` on `kind` as a shape: each field's response key, name and subselection; None when one is not a
    plain field of `names` (a nested one: of no resolver), or two share a key."""
    shape = []
    for node in selections:
        if not isinstance(node, FieldNode) or node.arguments or node.directives:
            return None
        name = node.name.value
        field = kind.fields.get(name)
        if field is None or (name not in names if names is not None else field.resolve is not None):
            return None
        sub = None
        if node.selection_set is not None:
            sub = _plain(get_named_type(field.type), node.selection_set.selections)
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


def _card_reads(info: GraphQLResolveInfo, filters: Iterable[str]) -> list[set[str]]:
    """The `BoardFeed.listed` reads the `tasks` field's `items` and `filters` need, as its arguments: none, so every
    read, when it selects a field `_CARD_READS` does not name."""
    tasks_fields = _fields(info, (node for field in info.field_nodes for node in field.selection_set.selections))
    items = [node for node in tasks_fields if node.name.value == "items" and node.selection_set]
    names = {field.name.value for item in items for field in _fields(info, item.selection_set.selections)}
    if not names <= _CARD_READS.keys():
        return []
    return [
        {read for name in names for read in _CARD_READS[name]}
        | {read for name in filters for read in _FILTER_READS[name]}
    ]


def _read(parent: dict, info: GraphQLResolveInfo, name: str) -> asyncio.Future:
    """The feed's `name` read once per query however many fields ask for it, and only when one does."""
    key = f"read:{name}"
    if key not in parent:
        parent[key] = asyncio.ensure_future(_worker(info, getattr(info.context["feed"], name)))
    return parent[key]


async def _settled_data(parent: dict, info: GraphQLResolveInfo) -> dict:
    roles = {"done": info.context["feed"].roles.done}
    return {"settled": await _read(parent, info, "settled"), "now": info.context["api"].clock(), "roles": roles}


@task_list.field("settled")
async def _settled(parent: dict, info: GraphQLResolveInfo) -> list[dict]:
    return [{"id": task_id, **entry} for task_id, entry in recent_settled(await _settled_data(parent, info)).items()]


@task_list.field("milestoneDone")
async def _milestone_done(parent: dict, info: GraphQLResolveInfo) -> list[dict]:
    data, counts = await asyncio.gather(_settled_data(parent, info), _read(parent, info, "milestone_counts"))
    return [
        {"milestone": name, "done": count} for name, count in milestone_done({**data, "milestone_done": counts}).items()
    ]


@task_list.field("archivedToday")
async def _archived_today(parent: dict, info: GraphQLResolveInfo) -> int:
    return await _read(parent, info, "archived_today")


@task_list.field("machineTasks")
async def _machine_tasks(_: dict, info: GraphQLResolveInfo) -> list[dict]:
    return [
        {"machine": machine, **agent} for machine, agent in await _worker(info, info.context["feed"].machine_agents)
    ]


_HISTORY_ONLY = frozenset(
    {"id", "lanePath", "machinePath", "machineStates", "planRevisions", "events", "stays", "traces", "sessions", "__typename"}
)
#: The fields the task's stored file answers alone, an archived task's too.
_FILE_ONLY = frozenset({"id", "uuid", "key", "record", "archived", "entered", "__typename"})


def _selects_only(info: GraphQLResolveInfo, names: frozenset[str]) -> bool:
    selections = info.field_nodes[0].selection_set.selections if info.field_nodes[0].selection_set else ()
    return all(isinstance(node, FieldNode) and node.name.value in names for node in selections)


@query.field("task")
async def _task(_: Any, info: GraphQLResolveInfo, id: str) -> dict | None:
    """A selection of history fields alone reads lean: the page's hover asks for nothing the board's rules decorate, and
    their per-lane verdicts and file reads cost far more than the history query behind it. A selection of the file's
    fields alone reads the task's file and nothing else, so it reaches an archived task, which the board holds no card
    of, and spares a held one its card."""
    if _selects_only(info, _FILE_ONLY):
        file = await _file(id, info)
        return None if file is None else {"id": file["key"], "uuid": file["id"], "entered": file["entered"]}
    return await _worker(info, partial(info.context["feed"].held, lean=_selects_only(info, _HISTORY_ONLY)), id)


async def _file(task_id: str, info: GraphQLResolveInfo) -> dict | None:
    """The task's file as `stored_record` answers it, read once per query however many fields ask; None for a task the
    board holds no file of."""
    files = info.context.setdefault("files", {})
    if task_id not in files:
        files[task_id] = asyncio.ensure_future(_read_file(task_id, info))
    return await files[task_id]


async def _read_file(task_id: str, info: GraphQLResolveInfo) -> dict | None:
    status, body = await _worker(info, stored_record, info.context["api"], task_id)
    if status == 404:
        return None
    if status != 200:
        raise GraphQLError(body["error"])
    files = info.context["files"]
    files[body["key"]] = files[task_id]  # an alias or UUID read is the task's own key's read
    return body


async def _held_file(agent: dict, info: GraphQLResolveInfo) -> dict:
    if (file := await _file(agent["id"], info)) is None:
        raise GraphQLError(f"{agent['id']} has no record to read")
    return file


@_reads_record("record")
async def _stored(agent: dict, info: GraphQLResolveInfo) -> dict:
    return (await _held_file(agent, info))["record"]


@_reads_record("archived")
async def _archived(agent: dict, info: GraphQLResolveInfo) -> bool:
    return (await _held_file(agent, info))["archived"]


@query.field("finished")
async def _finished(_: Any, info: GraphQLResolveInfo, ids: list[str]) -> list[str]:
    return await _worker(info, info.context["feed"].finished, ids)


@query.field("doneWithSource")
async def _done_with_source(_: Any, info: GraphQLResolveInfo, source: str) -> list[str]:
    return await _worker(info, info.context["feed"].done_with_source, source)


@query.field("occurrences")
async def _occurrences(_: Any, info: GraphQLResolveInfo, event: str, offset: int = 0, limit: int = 50) -> dict | None:
    if offset < 0 or not 0 < limit <= PAGE_LIMIT:
        raise GraphQLError(f"occurrences takes an offset of 0 or more and a limit from 1 to {PAGE_LIMIT}")
    return await _worker(info, info.context["feed"].ledger_rows, event, offset, limit)


@occurrence.field("child")
def _child(row: dict, _: GraphQLResolveInfo) -> bool:
    return "appliedBy" in row


@query.field("scheduler")
async def _scheduler(_: Any, info: GraphQLResolveInfo) -> dict:
    api = info.context["api"]
    if (scheduler := api.services.scheduler) is None:
        raise GraphQLError("this instance runs no scheduler")
    position, status = await _worker(info, lambda: (api.snapshots.position(), scheduler.served_status()))
    return {"position": position, "status": scheduler_change(status)}


@query.field("board")
def _board(_: Any, __: GraphQLResolveInfo) -> dict:
    return {}


@board.field("columns")
def _columns(_: dict, info: GraphQLResolveInfo) -> list[dict]:
    return info.context["feed"].machines["board"]["states"]


@board.field("roles")
def _roles(_: dict, info: GraphQLResolveInfo) -> dict:
    return info.context["feed"].roles.wire()


def _link(link: dict) -> dict:
    return {**link, "routes": link.get("routes", {}), "skill": link.get("skill", "")}


@board.field("machines")
def _machines(_: dict, info: GraphQLResolveInfo) -> list[dict]:
    machines = info.context["feed"].machines
    names = ("board", *(name for name in machines if name != "board"))
    return [
        {**machines[name], "name": name, "submachines": [_link(link) for link in machines[name].get("submachines", ())]}
        for name in names
    ]


async def _runs(info: GraphQLResolveInfo) -> dict:
    """The jobs and the runs error, read once per query however many fields ask."""
    if "runs" not in info.context:
        info.context["runs"] = asyncio.ensure_future(_worker(info, info.context["feed"].run_list))
    return await info.context["runs"]


@board.field("dags")
async def _dags(_: dict, info: GraphQLResolveInfo) -> list[dict]:
    return (await _runs(info))["dags"]


@board.field("error")
async def _runs_error(_: dict, info: GraphQLResolveInfo) -> str | None:
    return (await _runs(info))["error"]


@query.field("pull")
async def _pull(_: Any, info: GraphQLResolveInfo, repo: str, number: int) -> dict | None:
    found = await _worker(info, task_pulls, info.context["pulls"], [pull_url(repo, number)])
    return found[0] if found else None


@task.field("model")
def _model(agent: dict, _: GraphQLResolveInfo) -> str | None:
    return agent.get("profile")


@task.field("uuid")
def _uuid(agent: dict, _: GraphQLResolveInfo) -> str:
    return agent["uuid"] or agent["id"]


@task.field("key")
def _key(agent: dict, _: GraphQLResolveInfo) -> str:
    return agent["id"]


@task.field("previousLane")
def _previous_lane(agent: dict, _: GraphQLResolveInfo) -> str | None:
    return agent["previous"]


@task.field("runs")
async def _task_runs(agent: dict, info: GraphQLResolveInfo) -> list[dict]:
    if "task_runs" not in info.context:
        info.context["task_runs"] = asyncio.ensure_future(_runs_by_task(info))
    return (await info.context["task_runs"]).get(agent["id"], [])


async def _runs_by_task(info: GraphQLResolveInfo) -> dict[str, list[dict]]:
    """The scheduler runs that name a task, each once, newest first, by task id."""
    by: dict[str, dict[str, dict]] = {}
    for dag in (await _runs(info))["dags"]:
        for run in (*(dag.get("active") or ()), *(dag.get("failed") or ()), *(dag.get("closed") or ())):
            if run.get("task"):
                by.setdefault(run["task"], {}).setdefault(
                    run["runId"], {"startedAt": run["startedAt"], "status": run["status"], "url": run.get("url") or ""}
                )
    return {task: sorted(runs.values(), key=lambda run: run["startedAt"], reverse=True) for task, runs in by.items()}


@task.field("sessions")
async def _sessions(agent: dict, info: GraphQLResolveInfo) -> list[dict]:
    api = info.context["api"]
    return await _listed(
        agent,
        info,
        "sessions",
        lambda cards: {
            card["id"]: [
                {"harness": api.services.harness, **pin} for pin in api.history.sessions(_history_key(card, info))
            ]
            for card in cards
        },
    )


async def _listed(agent: dict, info: GraphQLResolveInfo, key: Any, read: Callable[[list[dict]], dict[str, Any]]) -> Any:
    """`read` of the cards, once per query however many fields ask. A card of the tasks list is read with every other
    card on one worker thread, never a thread hop a card, which a list of hundreds would hold the request pool with."""
    context = info.context
    listed = context.get("lists", {}).get(id(agent))
    scope = agent["id"] if listed is None else id(listed)
    reads = context.setdefault("reads", {})
    if (key, scope) not in reads:
        cards = [agent] if listed is None else list(listed.values())
        reads[key, scope] = asyncio.ensure_future(_worker(info, read, cards))
    return (await reads[key, scope]).get(agent["id"])


async def _record(agent: dict, info: GraphQLResolveInfo, *, lean: bool = False) -> dict | None:
    """The task's record: a list's cards leave out what it holds. A `lean` read leaves out the verdicts of the board's
    rules, which only `moves` and `readable` need."""
    feed = info.context["feed"]

    def read(cards: list[dict]) -> dict[str, dict | None]:
        with feed.pinned_rows():
            return {card["id"]: feed.held(card["id"], lean=lean) for card in cards}

    return await _listed(agent, info, ("record", lean), read)


def _read_placing(feed: Any) -> dict:
    """The task ids holding a session now, read once per query: the one field a card still reads live."""
    return {"interactive": feed.interactive()}


async def _placing(info: GraphQLResolveInfo) -> dict:
    """`_read_placing`, read once per query however many tasks ask."""
    context = info.context
    if "placing" not in context:
        context["placing"] = asyncio.ensure_future(_worker(info, _read_placing, context["feed"]))
    return await context["placing"]


@task.field("phase")
def _phase(agent: dict, _: GraphQLResolveInfo) -> str | None:
    return agent["stored"]["phase"]


@task.field("substate")
def _substate(agent: dict, _: GraphQLResolveInfo) -> str | None:
    return agent["stored"]["substate"]


@task.field("skill")
def _skill(agent: dict, info: GraphQLResolveInfo) -> dict | None:
    """The skill machine the stored flow name opens, drawn from the feed's machines."""
    name = agent["stored"]["skill"]
    machine = info.context["feed"].machines.get(name) if name else None
    return None if machine is None else skill_of(agent["stored"]["substate"], {"name": name, "machine": machine})


def _ref(agent: dict, key: str) -> dict:
    return {"id": agent["uuids"].get(key) or key, "key": key}


@task.field("milestone")
def _milestone(agent: dict, _: GraphQLResolveInfo) -> dict | None:
    return _ref(agent, agent["milestone"]) if agent["milestone"] else None


@task.field("dependencies")
def _dependencies(agent: dict, _: GraphQLResolveInfo) -> list[dict]:
    """Each entry a task, or one criterion of it as `TASK-5#2` names it; a Needs attention hold is no entry yet."""
    out = []
    for entry in agent["dependencies"]:
        key, _, criterion = entry.partition("#")
        number = int(criterion) if criterion.isdigit() else None
        out.append({"kind": "TASK", "task": _ref(agent, key.strip()), "criterion": number, "question": None})
    return out


@task.field("interactive")
async def _interactive(agent: dict, info: GraphQLResolveInfo) -> bool:
    return (await _placing(info))["interactive"].get(agent["id"], False)


@task.field("sessionActivity")
def _session_activity(agent: dict, _: GraphQLResolveInfo) -> dict | None:
    return agent.get("session_activity")


def _drawn(agent: dict, info: GraphQLResolveInfo, key: str, empty: Any, *, lean: bool = False) -> Any:
    """The card's `key`, else, awaitable, its record's, for a card drawn without it (a Done task's dot); `empty` when
    neither holds it. A card holding it answers without a coroutine, which a list of hundreds would pay for each."""
    if key in agent:
        return agent[key] if agent[key] is not None else empty
    return _recorded(agent, info, key, empty, lean)


async def _recorded(agent: dict, info: GraphQLResolveInfo, key: str, empty: Any, lean: bool) -> Any:
    record = await _record(agent, info, lean=lean)
    return empty if record is None or record[key] is None else record[key]


@task.field("criteria")
def _criteria(agent: dict, info: GraphQLResolveInfo) -> Any:
    return _drawn(agent, info, "criteria", [], lean=True)


@task.field("pauseReason")
def _pause_reason(agent: dict, info: GraphQLResolveInfo) -> Any:
    return _drawn(agent, info, "pause_reason", "", lean=True)


@task.field("readable")
def _readable(agent: dict, info: GraphQLResolveInfo) -> Any:
    return _drawn(agent, info, "readable", "")


@task.field("description")
def _description(agent: dict, info: GraphQLResolveInfo) -> Any:
    return _drawn(agent, info, "description", "", lean=True)


@_reads_record("moves")
async def _moves(agent: dict, info: GraphQLResolveInfo) -> list[dict]:
    """A list's cards leave their moves unjudged: the record judges them, as judging every card's costs seconds."""
    record = await _record(agent, info)
    judged = {} if record is None else record["moves"]
    out = []
    for to, raw in judged.items():
        move = Move.read(raw)
        actors = [{"actor": actor, **verdict.model_dump()} for actor, verdict in move.actors.items()]
        out.append({"to": to, **move.model_dump(exclude={"actors"}), "actors": actors})
    return out


def _week(api: Any, task: str) -> tuple[bytes, int]:
    """The task's week of spend, read from its sessions' fold rows and its peers' phase rows."""
    return spend_response(api.services.telemetry, task, {}, api.clock())


@task.field("spend")
async def _spend(agent: dict, info: GraphQLResolveInfo) -> list[dict]:
    body, status = await _worker(info, _week, info.context["api"], agent["id"])
    report = json.loads(body)
    if status != 200:
        raise GraphQLError(report.get("error", "the spend cannot be read"))
    return report["spend"]


@task.field("prs")
def _prs(agent: dict, info: GraphQLResolveInfo) -> Any:
    """The pull requests the task's row holds, the scalar fields a card draws: the list read's own, else one read of
    every card's row, no pull store read."""
    if (stored := agent["stored"]["prs"]) is not None:
        return stored
    feed = info.context["feed"]
    return _listed(agent, info, "prs", lambda cards: feed.stored_prs([card["id"] for card in cards]))


def _whole(record: dict, info: GraphQLResolveInfo) -> asyncio.Future[list[dict]]:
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

    async def resolve(record: dict, info: GraphQLResolveInfo) -> Any:
        if first not in record:
            found = await _whole(record, info)
            record = found[0] if found else {}
        value: Any = record
        for step in path or (field,):
            value = (value or {}).get(step)
        return value

    pull_request.field(field)(resolve)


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


def _history_key(agent: dict, info: GraphQLResolveInfo) -> str:
    keys = info.context["feed"].keys
    return keys.canonical(agent["id"]) if keys else agent["id"]


@task.field("lanePath")
async def _lane_path(agent: dict, info: GraphQLResolveInfo) -> list[dict]:
    lane_path = info.context["api"].history.lane_path
    return await _listed(
        agent, info, "lanePath", lambda cards: {card["id"]: lane_path(_history_key(card, info)) for card in cards}
    )


@task.field("machineStates")
async def _machine_states(agent: dict, info: GraphQLResolveInfo) -> list[dict]:
    states = info.context["api"].history.machine_states
    return await _listed(
        agent,
        info,
        "machineStates",
        lambda cards: {
            card["id"]: [
                {"machine": "board", "state": card["state"], "since": card["entered"]},
                *states(_history_key(card, info)),
            ]
            for card in cards
        },
    )


@task.field("machinePath")
async def _machine_path(agent: dict, info: GraphQLResolveInfo, machine: str) -> dict:
    if machine not in info.context["feed"].machines:
        raise GraphQLError(f"unknown machine {machine}")
    path, steps = await _worker(info, info.context["api"].history.machine_path, _history_key(agent, info), machine)
    return {"path": path, "steps": steps}


@task.field("planRevisions")
async def _plan_revisions(agent: dict, info: GraphQLResolveInfo) -> int:
    return await _worker(info, info.context["api"].history.plan_revisions, _history_key(agent, info))


@task.field("stays")
async def _stays(agent: dict, info: GraphQLResolveInfo, machine: str | None = None) -> list[dict]:
    if machine is not None and machine not in info.context["feed"].machines:
        raise GraphQLError(f"unknown machine {machine}")
    return await _worker(info, info.context["api"].history.stays, _history_key(agent, info), machine)


@task.field("traces")
async def _traces(agent: dict, info: GraphQLResolveInfo) -> list[dict]:
    return await _worker(info, info.context["api"].history.traces, _history_key(agent, info))


@task.field("events")
async def _events(agent: dict, info: GraphQLResolveInfo, since: float) -> list[dict]:
    return await _worker(
        info, info.context["api"].history.task_events, _history_key(agent, info), since, info.context["api"].clock()
    )


SCHEMA = make_executable_schema(task_graphql.type_defs(), query, task, task_list, occurrence, pull_request, board)


class _Leaves(IncrementalExecutor):
    """graphql-core's executor, passing a `_Spliced` list through as its encoded cards."""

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
        root_value={name: change},
        context_value={**context},  # a copy: what a resolver caches in it lives for this change only
        variable_values=payload.get("variables"),
        operation_name=payload.get("operationName"),
    )
    return encode("graphql", (await result if isawaitable(result) else result).formatted)


async def _follow(
    request: Request, payload: dict, document: DocumentNode, operation: OperationDefinitionNode, context: dict
) -> Response:
    errors = validate(SCHEMA, document)
    sent = payload.get("variables")
    if sent is not None and not isinstance(sent, dict):  # as ariadne rejects it on the request path this one bypasses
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

    def render(change: dict) -> str:
        return from_thread.run(_render, document, payload, context, name, change).decode()

    streams = seams(request).streams
    if name == "health":
        return await on_worker(request, lambda: streams.health(request, render))
    if name == "occurrenceChanges":
        return await on_worker(request, lambda: streams.ledger_changes(request, args["event"], render))
    follow = {"jobChanges": streams.job_changes, "schedulerChanges": streams.scheduler_changes}.get(
        name, streams.task_changes
    )
    return await on_worker(request, lambda: follow(request, args["from"], render))


def _label(payload: dict, document: DocumentNode | None, views: Mapping[str, str]) -> str:
    """The metric's `operation`: the name a view declares, else the schema's `root.child` fields the operation selects
    (`task.spend`), never a client-chosen name; more than `_LABEL_FIELDS` of them name only the root fields, and an
    operation that selects none is `other`."""
    name = payload.get("operationName")
    if isinstance(name, str) and any(name in task_graphql.operations(view) for view in views.values()):
        return name
    operation = get_operation_ast(document, name if isinstance(name, str) else None) if document else None
    if operation is None:
        return "other"
    roots = {**SCHEMA.query_type.fields, **SCHEMA.subscription_type.fields}
    selected = [s for s in operation.selection_set.selections if isinstance(s, FieldNode) and s.name.value in roots]
    parts = []
    for root in selected:
        fields = getattr(get_named_type(roots[root.name.value].type), "fields", {})
        children = root.selection_set.selections if root.selection_set else []
        names = [c.name.value for c in children if isinstance(c, FieldNode) and c.name.value in fields]
        parts += [f"{root.name.value}.{c}" for c in names] or [root.name.value]
    if len(parts) > _LABEL_FIELDS:
        parts = [root.name.value for root in selected]
    return "+".join(sorted(set(parts))) or "other"


@lru_cache(maxsize=64)  # a client picks the query, so the memo is bounded
def _checked(text: str) -> tuple[DocumentNode, list[GraphQLError]]:
    """`text` parsed, and the errors the schema's validation finds in it: once a query, as each costs a list read ms."""
    document = parse(text)
    return document, validate(SCHEMA, document)


async def _run(request: Request, operation: list[str]) -> Response:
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
        with suppress(GraphQLError):  # ariadne answers the parse error
            document, errors = _checked(payload["query"])
        operation[:] = [_label(payload, document, api.services.views)]
    context = {"feed": api.feed, "api": api, "pulls": api.services.pulls, "workers": request.app.state.workers}
    if document is not None and (subscribed := _subscription(payload, document)) is not None:
        return await _follow(request, payload, document, subscribed, context)
    spliced: dict[str, str] = {}
    succeeded, result = await graphql(
        SCHEMA,
        payload,
        context_value={**context, "spliced": spliced},
        query_document=document,
        query_validator=lambda *_, **__: list(errors),
        execution_context_class=_Leaves,
    )
    body = encode("graphql", result)
    for token, array in spliced.items():
        body = body.replace(f'["{token}"]'.encode(), array.encode(), 1)
    return answer(request, body, 200 if succeeded else 400)


async def serve(request: Request) -> Response:
    started = time.monotonic()
    operation = ["none"]
    client = request.headers.get("x-starpulse-client", "")
    try:
        return await _run(request, operation)
    finally:
        request_durations.observe("/graphql", frozenset(), b"", client, time.monotonic() - started, operation[0])


routes: list[ApiRoute] = [WriteRoute("/graphql", ("POST",), serve)]
