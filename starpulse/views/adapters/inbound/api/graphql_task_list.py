"""The `tasks` query, its `TaskFilter`, and the `TaskPage` type's resolvers."""

import asyncio
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from functools import lru_cache, partial
from typing import Any, cast

import strawberry
from graphql import (
    FieldNode,
    GraphQLError,
    GraphQLObjectType,
    GraphQLOutputType,
    GraphQLResolveInfo,
    GraphQLSchema,
    get_named_type,
)
from pydantic_core import to_json

from starpulse.board.model.feed.views import CARD_FIELDS
from starpulse.event_log.readmodel.hot_sql import Shape
from starpulse.event_log.stream import Unavailable
from starpulse.github.model.pulls import cited_pull
from starpulse.sessions.identity import same_session
from starpulse.views.adapters.inbound.api.graphql_runtime import (
    _worker,
    query,
    task_list,
)
from starpulse.views.adapters.inbound.api.graphql_selection import (
    _fields,
    _list_selection,
    _plain,
    _project,
    _selected,
    _splice,
    _spread,
    _Unplain,
)
from starpulse.views.adapters.inbound.api.graphql_task import _pins
from starpulse.views.adapters.inbound.api.tasks import history_key
from starpulse.views.model.encoding import milestone_done, recent_settled

#: The row columns and derived parts (`BoardFeed.listed`) each `Task` field of a listed card is drawn from, beyond its
#: key and lane: every `Task` field is named.
_CARD_READS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(("__typename", "id", "key", "state", "lanePath", "machinePath", "planRevisions", "events"), ()),
    "creation": (),
    "uuid": ("uuid",),
    "aliases": ("aliases",),
    **dict.fromkeys(("moves", "spend", "spendSplits", "runs", "links"), ()),
    # these resolvers read by the card's id alone
    **dict.fromkeys(
        ("machineTasks", "stays", "worked", "sessions", "record", "archived", "finishedDependencies", "incident"), ()
    ),
    **{name: (name,) for name in ("impact", "urgency", "source", "frozen", "kind", "size", "mode")},
    "tier": ("tier", "type", "kind"),
    "created": ("created_at",),
    "entered": ("entered_at",),
    "prs": ("prs",),
    "description": ("description",),
    "pauseReason": ("description", "ask"),  # the detail a description reads draws it, from the ask
    **{name: (name,) for name in ("title", "assignee", "labels", "type")},
    "milestone": ("milestone",),
    "dependencies": ("dependencies", "dependency_kinds"),
    "machineStates": ("entered_at",),
    **{name: (name,) for name in ("workable", "criteria", "readable", "phase", "substate")},
    **dict.fromkeys(("model", "effort", "profile"), ("model", "effort", "kind", "size")),
    "previousLane": ("previous",),
    "skill": ("skill", "substate"),
    "sessionActivity": ("assignee", "active"),
    "awaiting": ("actor_memory", "assignee", "active"),
    "resumeHeld": ("actor_memory",),
    "replyOwed": ("actor_memory",),
    "waitingForRoom": ("actor_memory",),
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
    "profile": ("model", "effort", "kind", "size"),
    "source": ("source",),
    "milestone": ("milestone",),
    "assignee": ("assignee",),
    "doneWithinDays": ("entered_at",),
}


#: The `TaskFilter` fields a subscription refuses, as no change carries what they narrow on.
_UNFOLLOWED = ("archived", "doneWithinDays", "pull", "cites")


#: The `TaskFilter` fields that only narrow the board's live tasks, so SQL writes the cards of a read naming these.
_WRITABLE = frozenset({"status", "q", "label", "type", "profile", "source", "milestone", "assignee"})


_DAY = 86400.0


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
        description="True: the archived tasks only, newest first, a Done task that was archived included. False: the board's tasks less the archived ones. Null: the board's open\n"
        "tasks and the Done ones it still draws, and archived tasks too when `ids` or `doneWithinDays` names them.",
    )
    q: str | None = strawberry.field(
        default=None, description="The tasks whose id, title or a label holds it, case aside."
    )
    label: str | None = strawberry.field(default=None, description="The tasks carrying this label.")
    type: str | None = strawberry.field(default=None, description="The tasks of this type (`spike`).")
    profile: str | None = strawberry.field(
        default=None, description="The tasks routed to this agent profile (`Task.profile`)."
    )
    milestone: strawberry.ID | None = strawberry.field(default=None, description="The tasks of this milestone.")
    assignee: str | None = strawberry.field(
        default=None, description="The tasks this session holds, named by any of its ids."
    )
    doneWithinDays: int | None = strawberry.field(
        default=None, description="The tasks in a done lane that entered it in the last this many days."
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
    cites: list[str] | None = strawberry.field(
        default=None,
        description="The tasks with a `cites` link to any of these refs, matched exactly "
        "(`test:pytest:owner/name:tests/test_a.py`). With no `archived` or `doneWithinDays`, none archived, and with "
        "no `status` either, open ones only.",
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
        and all(agent.get(name) == narrowing[name] for name in ("milestone", "source", "type") if name in narrowing)
        and ("assignee" not in narrowing or same_session(agent.get("assignee"), narrowing["assignee"]))
        and ("profile" not in narrowing or agent["profile"] == narrowing["profile"])
        and (placed is None or state is not None and narrowing.get("machineState") in (None, state))
        and ("doneWithinDays" not in narrowing or agent["state"] == finished[0] and agent["entered"] >= finished[1])
    )


def _archived_page(
    feed: Any, milestone: str | None, limit: int, offset: int, label: str | None, described: bool
) -> tuple[list[dict], int]:
    cards = feed.archived_cards(None, None, milestone, limit, offset, label, described)
    return cards, feed.archived_count(milestone, label)


def _candidates(feed: Any, reads: set[str], narrowing: Mapping[str, Any], since: float | None) -> list[dict]:
    """The cards `narrowing` picks from before it narrows them: the archived ones, the board's, or both when it names
    tasks by id or finish, the board's first. Ids it names are the only cards read."""
    archived, ids = narrowing.get("archived"), narrowing.get("ids")
    described = "description" in reads
    if archived:
        return feed.archived_cards(ids, since, label=narrowing.get("label"), described=described)
    board = feed.listed(reads, only=ids)
    if archived is False:
        done = feed.roles.done
        settled = {card["id"] for card in feed.archived_cards([a["id"] for a in board if a["state"] == done])}
        return [agent for agent in board if agent["id"] not in settled]
    if ids is None and since is None:
        return board
    held = {agent["id"] for agent in board}
    return board + [card for card in feed.archived_cards(ids, since, described=described) if card["id"] not in held]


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


def _task_field_type(schema: GraphQLSchema, name: str) -> GraphQLOutputType:
    return cast(GraphQLObjectType, schema.type_map["Task"]).fields[name].type


@lru_cache(maxsize=1 << 15)  # a left Stay rarely changes, and projecting every one on each read outlasts its budget
def _stay_json(schema: GraphQLSchema, shape: Shape, stay_of: Callable[[tuple], dict], row: tuple) -> bytes:
    kind = get_named_type(_task_field_type(schema, "stays"))
    return to_json(_project(kind, stay_of(row), shape))


def _written_stays(api: Any, schema: GraphQLSchema, shape: Shape, keys: set[str]) -> dict[str, str]:
    found = api.history.stay_rows(keys)
    return {
        key: f"[{b','.join(_stay_json(schema, shape, api.history.stay_of, row) for row in rows).decode()}]"
        for key, rows in found.items()
    }


def _written_sessions(api: Any, schema: GraphQLSchema, shape: Shape, keys: set[str]) -> dict[str, str]:
    kind = _task_field_type(schema, "sessions")
    return {key: to_json(_project(kind, pins, shape)).decode() for key, pins in _pins(api, keys).items()}


def _written_worked(api: Any, schema: GraphQLSchema, shape: Shape, keys: set[str]) -> dict[str, str]:
    kind = get_named_type(_task_field_type(schema, "worked"))
    found = api.history.worked(keys, api.feed.roles.working)
    return {key: to_json(_project(kind, total, shape)).decode() for key, total in found.items()}


#: The `Task` fields the History answers for many task keys at once, which written cards take too: each as the
#: JSON of each key's.
_HISTORY_LISTS: dict[str, Callable[[Any, GraphQLSchema, Shape, set[str]], dict[str, str]]] = {
    "sessions": _written_sessions,
    "stays": _written_stays,
    "worked": _written_worked,
}


# The History field `name` of each task in `ids`, as the JSON the executor answers its `shape` with.
def _history_list(api: Any, schema: GraphQLSchema, name: str, shape: Shape, ids: list[str]) -> dict[str, str]:
    keys = {task: history_key(task, api.feed) for task in ids}
    found = _HISTORY_LISTS[name](api, schema, shape, set(keys.values()))
    return {task: found[key] for task, key in keys.items()}


def _written(api: Any, schema: GraphQLSchema, shape: Shape, narrowing: Mapping[str, Any]) -> tuple[str, int]:
    """The live Tasks `narrowing` keeps as `feed.cards` writes them: a filter reads only what it narrows on."""
    feed, only = api.feed, None
    if narrowing:
        reads = {read for name in narrowing for read in _FILTER_READS.get(name, ())}
        finished = (feed.roles.done, 0.0)
        only = [agent["id"] for agent in feed.listed(reads) if _keeps(agent, narrowing, None, finished)]
    listed = {
        key: partial(_history_list, api, schema, name, sub or ()) for key, name, sub in shape if name in _HISTORY_LISTS
    }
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
    # read before the cards: a change after it is replayed, none is missed. Only when selected: it asks the stream.
    position = await _position(info) if "position" in asked else 0
    narrowing = _named(filter, info.context["feed"].roles)
    if not narrowing and asked.isdisjoint({"items", "total"}):
        return {
            "position": position,
            "asked": asked,
        }  # nothing asked of the tasks, so none is listed; a filter is still checked
    spliced = info.context.get("spliced")
    whole = narrowing.keys() <= _WRITABLE and limit is None and offset == 0
    if spliced is not None and whole and (shape := _card_shape(info._raw_info)) is not None:
        with suppress(_Unplain, GraphQLError, TypeError, ValueError):  # the executor's path names what is wrong
            array, total = await _worker(info, _written, info.context["api"], info._raw_info.schema, shape, narrowing)
            return {"position": position, "asked": asked, "items": _splice(info, array, total), "total": total}
    feed = info.context["feed"]
    if "pull" in narrowing:
        linked = await _worker(info, _linked, feed, narrowing["pull"])
        narrowing["ids"] = [task for task in linked if task in narrowing.get("ids", linked)]
    if "cites" in narrowing:
        done = feed.roles.done if narrowing.keys().isdisjoint({"archived", "status", "doneWithinDays"}) else None
        linked = await _worker(info, feed.citers, narrowing["cites"], done)
        narrowing["ids"] = [task for task in linked if task in narrowing.get("ids", linked)]
        if "doneWithinDays" not in narrowing:  # which reads the Done tasks the board no longer draws
            narrowing.setdefault("archived", False)
    days = narrowing.get("doneWithinDays")
    since = None if days is None else info.context["api"].clock() - days * _DAY
    if limit is not None and narrowing.keys() <= {"archived", "milestone", "label"} and narrowing.get("archived"):
        # a page of the archive walks one index range until it is full, never loading every archived card; that index holds
        # the labels, so with no milestone a labelled page or count reads no row of a Task without the label
        milestone, label = narrowing.get("milestone"), narrowing.get("label")
        # one hop for both: each hop waits for the loop and the interpreter again, a wait that is most of this read's own
        described = "description" in _card_reads(info._raw_info, narrowing)
        items, total = await _worker(info, _archived_page, feed, milestone, limit, offset, label, described)
        listed = {agent["id"]: agent for agent in items}
        info.context.setdefault("lists", {}).update({id(agent): listed for agent in items})
        return {"position": position, "asked": asked, "items": items, "total": total}
    agents = await _worker(info, _candidates, feed, _card_reads(info._raw_info, narrowing), narrowing, since)
    placed = await _worker(info, _placed, feed, narrowing, agents) if "machine" in narrowing else None
    finished = (feed.roles.done, since or 0.0)
    found = [agent for agent in agents if _keeps(agent, narrowing, placed, finished)]
    items = found[offset : None if limit is None else offset + limit]
    listed = {agent["id"]: agent for agent in items}
    info.context.setdefault("lists", {}).update({id(agent): listed for agent in items})
    return {"position": position, "asked": asked, "items": items, "total": len(found)}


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
        info.schema.type_map["Task"],
        _spread(info, items[0].selection_set.selections),
        CARD_FIELDS | _HISTORY_LISTS.keys(),
    )


def _card_reads(info: GraphQLResolveInfo, filters: Iterable[str]) -> set[str]:
    """The `BoardFeed.listed` reads the `tasks` field's `items` and `filters` need."""
    items = [node for node in _selected(info) if node.name.value == "items" and node.selection_set]
    names = {field.name.value for item in items for field in _fields(info, item.selection_set.selections)}
    return {read for name in names for read in _CARD_READS[name]} | {
        read for name in filters for read in _FILTER_READS.get(name, ())
    }


#: The feed reads each done field of a page answers from.
_DONE_READS = {
    "settled": ("settled",),
    "milestoneDone": ("settled", "milestone_counts"),
    "archivedToday": ("archived_today",),
}


def _done(parent: dict, info: strawberry.Info) -> asyncio.Future:
    # The done reads the query's `tasks` fields ask for, once per page and in one worker hop: each hop costs CPU.
    if "done" not in parent:
        names = {read for name in parent["asked"] for read in _DONE_READS.get(name, ())}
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
