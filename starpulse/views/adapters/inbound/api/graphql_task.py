"""The `Task` type's resolvers, and the `task`, `finished` and `doneWithSource` queries."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

import strawberry
from graphql import (
    GraphQLError,
    GraphQLResolveInfo,
)

from starpulse.board.model.view import skill_of
from starpulse.contracts.adapters import Move
from starpulse.event_log.incident_scope import INCIDENT_LABEL, finders
from starpulse.views.adapters.inbound.api.graphql_board import _runs
from starpulse.views.adapters.inbound.api.graphql_runtime import (
    _together,
    _worker,
    query,
    task,
)
from starpulse.views.adapters.inbound.api.graphql_selection import _PROJECTED, _fields
from starpulse.views.adapters.inbound.api.tasks import stored_record, stored_records
from starpulse.views.application.queries.responses import spend_response

#: The `Task` fields whose resolver costs a store read a card of a list, which a stored view query must not select.
RECORD_FIELDS: set[str] = set()


def _reads_record(name: str) -> Callable[[Any], Any]:
    RECORD_FIELDS.add(name)
    return task(name)


def _pins(api: Any, keys: set[str]) -> dict[str, list[dict]]:
    pins = api.history.sessions(keys)
    return {key: [{"harness": api.services.harness, **pin} for pin in pins[key]] for key in keys}


@task("machineTasks")
async def _own_machine_tasks(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    placed = await _worker(info, info.context["feed"].machine_agents, None, agent["id"])
    return [{"machine": name, **row} for name, row in placed]


#: The fields the task's id alone answers: its spend reads its Stays by that id, its split-out members the read
#: model's members records, its creation, lane path, machine path, stays, events, sessions and plan revisions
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
        "sessions",
        "moves",
        "prs",
        "__typename",
    }
)


#: The fields a lean card answers: the id-only ones and the machine states, which draw the card's state and entry.
_HISTORY_ONLY = _ID_ONLY | {"machineStates"}


#: The fields the task's stored file answers alone, an archived task's too.
_FILE_ONLY = frozenset(
    {"id", "uuid", "key", "record", "archived", "entered", "finishedDependencies", "incident", "__typename"}
)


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


@task("model")
def _model(agent: strawberry.Parent[dict]) -> str | None:
    return agent.get("model") or None


@task("effort")
def _effort(agent: strawberry.Parent[dict]) -> str | None:
    return agent.get("effort") or None


@task("profile")
def _profile(agent: strawberry.Parent[dict]) -> str | None:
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
    """Each entry a task, or one criterion of it as `TASK-5#2` names it, then each incident park whose dependency its
    owner's archive removed; a Needs attention hold is no entry yet."""
    marks, named = agent.get("dependency_kinds") or {}, agent["dependencies"]
    out = []
    for entry in (*named, *sorted(set(marks) - set(named))):
        key, _, criterion = entry.partition("#")
        number = int(criterion) if criterion.isdigit() else None
        source = marks[entry]["source"] if entry in marks else None
        kind = "TASK" if source is None else "INCIDENT"
        task_ref = _ref(agent, key.strip())
        out.append({"kind": kind, "task": task_ref, "criterion": number, "question": None, "source": source})
    return out


@_reads_record("incident")
async def _incident(agent: strawberry.Parent[dict], info: strawberry.Info) -> dict | None:
    record = (await _held_file(agent, info))["record"]
    if not (held := (record.get("actorMemory") or {}).get(INCIDENT_LABEL)):
        return None
    return {
        "source": held["source"],
        "openedAt": held.get("at"),
        "finders": finders(held),
        "kinds": held.get("kinds", []),
        "areas": held.get("areas", []),
        "failingPull": held.get("failingPull", False),
        "fixPulls": await _worker(info, info.context["feed"].delivered, agent["id"]),
        "parked": [_ref(agent, name) for name in held.get("parked", [])],
    }


@task("waitingForRoom")
def _waiting_for_room(agent: strawberry.Parent[dict]) -> bool | None:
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


_PROJECTED.update(
    {
        ("Task", "model"): _model,
        ("Task", "effort"): _effort,
        ("Task", "profile"): _profile,
        ("Task", "milestone"): _milestone,
        ("Task", "follows"): _follows,
    }
)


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


@task("worked")
async def _worked(agent: strawberry.Parent[dict], info: strawberry.Info) -> dict:
    read = partial(info.context["api"].history.worked, state=info.context["feed"].roles.working)
    return await _listed_by_key(agent, info, "worked", read)


@task("links")
async def _links(agent: strawberry.Parent[dict], info: strawberry.Info) -> list[dict]:
    feed = info.context["feed"]

    def read(cards: list[dict]) -> dict[str, list]:
        with feed.pinned_rows():
            return {card["id"]: feed.links(card["id"]) for card in cards}

    return await _listed(agent, info, "links", read)


@task("events")
async def _events(agent: strawberry.Parent[dict], info: strawberry.Info, since: float) -> list[dict]:
    return await _worker(
        info, info.context["api"].history.task_events, _history_key(agent["id"], info.context["feed"]), since
    )
