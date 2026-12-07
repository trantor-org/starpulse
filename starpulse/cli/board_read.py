"""The server reads `doctor` and the board tools make through `/graphql` and the jobs list, each selecting only what it uses."""

import sys
from typing import Any

from starpulse.cli import agent_wire

_MACHINE = (
    "name source states { id name initial final role priority } transitions { source target event cite { skill quote } } "
    "submachines { state machine exits parent when routes skill } launches writers next { kind name } dagActors mainLine tiers"
)
_CREATION = "query($id: ID!) { task(id: $id) { creation { at by } } }"
#: One machine and the id and state of each task it holds: the board machine's are the tasks, every other's its own rows.
_ONE_MACHINE = f"query Machine($name: String!) {{ board {{ machines(only: $name) {{ {_MACHINE} }} }} "
_BOARD_HELD = "tasks { items { id state } }"
_MACHINE_HELD = "tasks(filter: {ids: []}) { machineTasks(only: $name) { id state } }"


def read_checked(base: str) -> dict[str, Any]:
    """What `doctor` checks of a server: that it holds tasks, and what its runs adapter lists and reports."""
    items = agent_wire.graphql(base, "query Checked { tasks { items { id } } }", {}, whole=True)["tasks"]["items"]
    return {"flows": [{"name": "board", "agents": items}], **_run_entries(agent_wire.get_runs(base))}


def _run_entries(runs: dict[str, Any]) -> dict[str, Any]:
    return {"dags": runs["items"], "error": runs["error"], "cues": runs.get("cues", [])}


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


def creation_of(base: str, task_id: str) -> dict[str, Any] | None:
    """`{at, by}` of the task's creation; None when its History records none, or when the server refuses the field, as
    one a release behind does, which is named on stderr."""
    try:
        found = agent_wire.graphql(base, _CREATION, {"id": task_id}).get("task")
    except agent_wire.CliError as refused:
        print(f"starpulse: creation left unread: {refused}", file=sys.stderr)
        return None
    return (found or {}).get("creation")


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
