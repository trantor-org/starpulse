"""The board document each read verb takes, built from the `/graphql` task query and the jobs list, each selecting only what its verb uses."""

import sys
import time
from collections import Counter
from collections.abc import Callable
from typing import Any, NamedTuple

from starpulse.board.model.feed.shared import DELIVERS
from starpulse.board.model.view import ran_deliver
from starpulse.cli import agent_wire
from starpulse.contracts.classification import from_labels
from starpulse.github.model.pulls import pull_url

_MACHINE = (
    "name source states { id name initial final role priority } transitions { source target event cite { skill quote } } "
    "submachines { state machine exits parent when routes skill } launches writers next { kind name } dagActors mainLine tiers"
)
_TASK = (
    "id uuid key aliases title state model impact urgency tier source assignee labels milestone { key } type kind size mode "
    "dependencies { kind task { key } criterion } workable created entered "
    "prs { repo number state isDraft mergeable checks threads mergedAt mergeSha files } "
    "interactive awaiting { event pr } frozen { by at reason } resumeHeld replyOwed updatedAt startCriteria ask follows released pauseReason"
)
_ROLES = "roles { initial final done working ready waiting review verifying attention startable lanes }"
_MOVES = "moves { to allowed reason skill writers actors { actor allowed reason skill } }"
_CRITERIA = "criteria { text checked }"
_SKILL = "phase substate skill { name states current next { kind name } }"
_FLOWS = (
    f"query Flows {{ board {{ {_ROLES} taskPrefix "
    f"machines {{ {_MACHINE} }} }} tasks {{ items {{ {_TASK} }} "
    "settled { id state at created title model milestone labels } "
    "machineTasks { machine id title model task state steps active trail { state event at id } } } }"
)
#: The `board` verb's cards, with no other machine's rows.
_CARDS = (
    f'query Cards($filter: TaskFilter) {{ board {{ {_ROLES} machines(only: "board") {{ name states {{ id name }} }} }} '
    f"tasks(filter: $filter) {{ items {{ {_TASK} {_CRITERIA} {_SKILL} }} settled {{ id state }} }} }}"
)
#: The server matches an assignee by one exact id and a session answers to several, so the holders are matched here.
_HOLDERS = "query Holders($filter: TaskFilter) { tasks(filter: $filter) { items { id assignee } } }"
#: What `task show` and `snapshot` print of a task that its stored card does not hold, so the server judges each one.
_VERDICT = f"{_MOVES} readable"
_MADE = " made: task(id: $id) { creation { at by } }"
_CREATION = "query($id: ID!) { task(id: $id) { creation { at by } } }"
#: What `task show` reads, as one request since a show is the commonest read: the task as the board holds it, its phase
#: the board's own answer so no machine and no other task is asked for, its stored file, which of its dependencies are
#: finished and its creation.
_SHOWN = (
    f"query Shown($ids: [ID!], $id: ID!) {{ board {{ {_ROLES} taskPrefix }} "
    f"tasks(filter: {{ids: $ids, archived: false}}) {{ items {{ {_TASK} {_VERDICT} {_CRITERIA} {_SKILL} "
    "links { role ref } } } "
    "file: task(id: $id) { record archived entered finishedDependencies }" + _MADE + " }"
)
#: One machine and the id and state of each task it holds: the board machine's are the tasks, every other's its own rows.
_ONE_MACHINE = f"query Machine($name: String!) {{ board {{ machines(only: $name) {{ {_MACHINE} }} }} "
_BOARD_HELD = "tasks { items { id state } }"
_MACHINE_HELD = "tasks(filter: {ids: []}) { machineTasks(only: $name) { id state } }"
_LINKS = "query Links($filter: TaskFilter) { tasks(filter: $filter) { items { id links { role ref } } } }"
_ACTIVE_ROLES = ("ready", "working", "review", "attention", "verifying")


def read_flows(base: str) -> dict[str, Any]:
    """The whole board, as the `snapshot` verb prints it: every machine and its rows, each active task judged, and the runs."""
    data = agent_wire.graphql(base, _FLOWS, {}, whole=True)
    runs = agent_wire.get_runs(base)
    board, tasks = data["board"], data["tasks"]
    agents = [_agent(task) for task in tasks["items"]]
    _add_detail(base, agents, board["roles"], f"{_VERDICT} {_CRITERIA}")
    return {
        "flows": [_flow(machine, agents, tasks["machineTasks"]) for machine in board["machines"]],
        "roles": board["roles"],
        "settled": {
            entry["id"]: {key: value for key, value in entry.items() if key != "id"} for entry in tasks["settled"]
        },
        **_beside(tasks["items"]),
        **_run_entries(runs),
        "domains": runs.get("domains", []),
        "now": time.time(),
    }


def read_board(
    base: str, narrowing: dict[str, Any], holds: Callable[[str | None], bool] | None = None
) -> dict[str, Any]:
    """The board as the `board` verb prints it: the board machine's lanes, the cards the `TaskFilter` `narrowing` keeps
    and the settled tasks a dependency no longer waits on. Unfiltered, the cards are one read the server has stored,
    followed by a links read when a card owes a `delivers` link. `holds` keeps the tasks whose assignee it accepts, found
    by a read of the assignees alone."""
    if holds is not None:
        listed = agent_wire.graphql(base, _HOLDERS, {"filter": narrowing or None}, whole=True)["tasks"]["items"]
        narrowing = {"ids": [task["id"] for task in listed if holds(task["assignee"])]}
    data = agent_wire.graphql(base, _CARDS, {"filter": narrowing or None}, whole=True)
    board, tasks = data["board"], data["tasks"]
    roles = board["roles"]
    active = {roles[role] for role in _ACTIVE_ROLES}
    agents = [
        {
            **_agent(task),
            **{key: task[key] for key in ("phase", "substate")},
            "skill": _present(task["skill"]),
            "criteria": task["criteria"] if task["state"] in active else [],
        }
        for task in tasks["items"]
    ]
    _add_delivered(base, agents)
    return {
        "flows": [_flow(board["machines"][0], agents, [])],
        "roles": roles,
        "settled": {entry["id"]: {"state": entry["state"]} for entry in tasks["settled"]},
        **_beside(tasks["items"]),
    }


def read_counts(base: str) -> list[dict[str, Any]]:
    """Each machine's name, state ids and how many tasks it holds, as `machine list` prints them."""
    data = agent_wire.graphql(
        base,
        "query Counts { board { machines { name states { id } } } tasks { items { id } machineTasks { machine } } }",
        {},
        whole=True,
    )
    held = Counter(row["machine"] for row in data["tasks"]["machineTasks"])
    held["board"] = len(data["tasks"]["items"])
    return [
        {"name": m["name"], "states": [state["id"] for state in m["states"]], "tasks": held[m["name"]]}
        for m in data["board"]["machines"]
    ]


def read_checked(base: str) -> dict[str, Any]:
    """What `doctor` checks of a server: that it holds tasks, and what its runs adapter lists and reports."""
    items = agent_wire.graphql(base, "query Checked { tasks { items { id } } }", {}, whole=True)["tasks"]["items"]
    return {"flows": [{"name": "board", "agents": items}], **_run_entries(agent_wire.get_runs(base))}


def _run_entries(runs: dict[str, Any]) -> dict[str, Any]:
    return {"dags": runs["items"], "error": runs["error"], "cues": runs.get("cues", [])}


def _beside(items: list[dict[str, Any]]) -> dict[str, Any]:
    """What a view reads beside a task's own card: its pull requests and whether a session holds it now."""
    return {
        "pulls": {task["id"]: [_pull(pull) for pull in task["prs"]] for task in items if task["prs"]},
        "interactive": {task["id"]: True for task in items if task["interactive"]},
    }


def read_machine(base: str, name: str) -> dict[str, Any] | None:
    """The flow of the machine `name`, each of its tasks as its id and state, or None when the server draws no such
    machine. A whole-board read outlasts the client's timeout on a busy server, so this asks for no other machine."""
    held = _BOARD_HELD if name == "board" else _MACHINE_HELD
    data = agent_wire.graphql(base, f"{_ONE_MACHINE}{held} }}", {"name": name}, whole=True)
    if not (machines := data["board"]["machines"]):
        return None
    tasks = data["tasks"]
    return _flow(
        machines[0], tasks.get("items", []), [{"machine": name, **row} for row in tasks.get("machineTasks", [])]
    )


class Shown(NamedTuple):
    """What `task show` reads: the board narrowed to the task as `snapshot`, its roles and that task alone, in whichever
    case the id is asked and none when the board does not hold it; the board's task `prefix`; the task's stored file as
    `document` (its UUID as `id`; None when the board holds no record of it); and its `creation`."""

    snapshot: dict[str, Any]
    prefix: str
    document: dict[str, Any] | None
    creation: dict[str, Any] | None


def read_shown(base: str, task_id: str) -> Shown:
    # The board matches an id exactly and holds every key in capitals, so an id typed in another case is asked for in both.
    variables = {"ids": sorted({task_id, task_id.upper()}), "id": task_id}
    try:
        data = agent_wire.graphql(base, _SHOWN, variables, whole=True)
        creation = (data["made"] or {}).get("creation")
    except agent_wire.CliError as refused:
        if "retry_after" in refused.extra:
            raise
        # A server one release behind lacks a field, or its creation read failed: ask again for what the show needs, which
        # settles the dependencies itself, and read the creation alone. Any other refusal is raised again here.
        needed = _SHOWN.replace(_MADE, "").replace(" finishedDependencies", "")
        data = agent_wire.graphql(base, needed, variables, whole=True)
        creation = creation_of(base, task_id)
    if (file := data["file"]) is not None:
        file = {**file, "id": file["record"].get("uuid") or ""}
    return Shown(_one(data), data["board"]["taskPrefix"], file, creation)


def creation_of(base: str, task_id: str) -> dict[str, Any] | None:
    """`{at, by}` of the task's creation; None when its History records none, or when the server refuses the field, as
    one a release behind does, which is named on stderr."""
    try:
        found = agent_wire.graphql(base, _CREATION, {"id": task_id}).get("task")
    except agent_wire.CliError as refused:
        print(f"starpulse: creation left unread: {refused}", file=sys.stderr)
        return None
    return (found or {}).get("creation")


def _one(data: dict[str, Any]) -> dict[str, Any]:
    items = data["tasks"]["items"][:1]
    agents = [
        {
            **_agent(task),
            "moves": read_moves(task["moves"]),
            **{key: task[key] for key in ("criteria", "readable", "phase", "substate")},
            "skill": _present(task["skill"]),
            "delivered": _delivered(task["links"]),
        }
        for task in items
    ]
    return {
        "flows": [{"name": "board", "machine": {}, "agents": agents}],
        "roles": data["board"]["roles"],
        "settled": {},
        **_beside(items),
    }


def _add_delivered(base: str, agents: list[dict[str, Any]]) -> None:
    """The `delivers` links of each card that owes one. A link read costs the server a store read a task, so the stored
    cards select none and no other task's are asked for."""
    if owing := {agent["id"]: agent for agent in agents if ran_deliver(agent["phase"], agent["substate"])}:
        data = agent_wire.graphql(base, _LINKS, {"filter": {"ids": list(owing)}}, whole=True)
        for task in data["tasks"]["items"]:
            owing[task["id"]]["delivered"] = _delivered(task["links"])


def _delivered(links: list[dict[str, str]]) -> list[str]:
    return [link["ref"] for link in links if link["role"] in DELIVERS]


def read_moves(listed: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The board's verdict on each column from a task's `moves`, in the shape a snapshot card holds."""
    return {
        move["to"]: {
            **{key: move[key] for key in ("allowed", "reason", "skill", "writers")},
            "actors": {
                actor["actor"]: {key: actor[key] for key in ("allowed", "reason", "skill")} for actor in move["actors"]
            },
        }
        for move in listed
    }


def _agent(task: dict[str, Any]) -> dict[str, Any]:
    labels = task["labels"]
    agent: dict[str, Any] = {
        key: task[key]
        for key in (
            "id",
            "uuid",
            "aliases",
            "title",
            "state",
            "impact",
            "urgency",
            "tier",
            "source",
            "assignee",
            "labels",
            "type",
            "ask",
            "follows",
            "frozen",
            "released",
            "awaiting",
            "created",
            "entered",
            "workable",
        )
    }
    agent.update(
        model=task["model"] or "",
        profile=task["model"] or "",
        milestone=(task["milestone"] or {}).get("key", ""),
        dependencies=[_dependency(dep) for dep in task["dependencies"] if dep["task"]],
        prs=[pull_url(pull["repo"], pull["number"]) for pull in task["prs"]],
        updated_at=task["updatedAt"],
        start_criteria=task["startCriteria"],
        pause_reason=task["pauseReason"],
    )
    agent.update(from_labels(labels))
    agent.update({key: task[key] for key in ("kind", "size", "mode") if task[key] is not None})
    if task["resumeHeld"]:
        agent["resume_held"] = True
    if task["replyOwed"]:
        agent["reply_owed"] = task["replyOwed"]
    return agent


def _dependency(dependency: dict[str, Any]) -> str:
    key = dependency["task"]["key"]
    return key if dependency["criterion"] is None else f"{key}#{dependency['criterion']}"


def _pull(pull: dict[str, Any]) -> dict[str, Any]:
    opened = pull["state"] == "OPEN"
    return {
        "number": pull["number"],
        "repo": pull["repo"],
        "url": pull_url(pull["repo"], pull["number"]),
        "checks": pull["checks"],
        "merged": pull["state"] == "MERGED",
        "closed": pull["state"] == "CLOSED",
        "conflicting": opened and pull["mergeable"] == "CONFLICTING",
        "draft": opened and pull["isDraft"],
        "merge_sha": pull["mergeSha"],
        "merged_at": pull["mergedAt"],
        "files": pull["files"],
        "threads": pull["threads"],
        "stale": False,
    }


def _flow(machine: dict[str, Any], agents: list[dict[str, Any]], machine_tasks: list[dict[str, Any]]) -> dict[str, Any]:
    name = machine["name"]
    rows = (
        agents
        if name == "board"
        else [
            {key: value for key, value in row.items() if key != "machine"}
            for row in machine_tasks
            if row["machine"] == name
        ]
    )
    return {"name": name, "machine": _present(machine), "agents": rows}


def _present(value: Any) -> Any:
    """A GraphQL object without its null fields, as the machine documents the verbs read hold it."""
    if isinstance(value, dict):
        return {key: _present(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_present(item) for item in value]
    return value


def _add_detail(base: str, agents: list[dict[str, Any]], roles: dict[str, Any], fields: str) -> None:
    """`fields` of each active task, moves among them, onto its agent: a second read of the active lanes alone."""
    query = f"query Active($active: [String!]) {{ tasks(filter: {{status: $active}}) {{ items {{ id {fields} }} }} }}"
    active = [roles[role] for role in _ACTIVE_ROLES if roles[role]]
    items = agent_wire.graphql(base, query, {"active": active})["tasks"]["items"]
    by_id = {agent["id"]: agent for agent in agents}
    for item in items:
        if agent := by_id.get(item["id"]):
            agent.update(item, moves=read_moves(item["moves"]))
