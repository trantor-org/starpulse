"""A working task's phase, substate and flow, read from the machine rows it holds in a snapshot of the machines."""

from collections.abc import Mapping
from typing import Any


def phase_machine(machines: Mapping[str, Mapping[str, Any]], board: str, state: str | None) -> str | None:
    """The machine that `board`'s `state` links with exits: the phases of the work done in it, none when `state` links none."""
    return next(
        (
            link["machine"]
            for link in machines.get(board, {}).get("submachines", ())
            if link["state"] == state and link.get("exits")
        ),
        None,
    )


def waits(machine: Mapping[str, Any] | None, phase: str | None, role: str | None) -> bool:
    """Whether the drawn phase machine `machine` types `phase` with `role`, the one the board's waiting lane declares: a
    task there waits, whatever lane the board holds."""
    states = (machine or {}).get("states", ())
    return role is not None and any(state["id"] == phase and state.get("role") == role for state in states)


def standing(states: Mapping[str, Mapping[str, Any]], placed: Mapping[str, Any] | None, entered: float) -> str | None:
    """The state of `states` that `placed` still holds its task in; None for a task placed nowhere, or finished with
    before it `entered` the working lane."""
    if not placed or (states.get(placed["state"], {}).get("final") and placed["active"] < entered):
        return None
    return placed["state"]


def linked_phases(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    """The snapshot's entry for the machine the Board machine links first, whose states are a working task's phases."""
    board = next(f for f in snapshot["flows"] if f["name"] == "board")
    inner = board["machine"].get("submachines") or [{}]
    return next((f for f in snapshot["flows"] if f["name"] == inner[0].get("machine")), None)


def _newest(snapshot: dict[str, Any], flow: str, task: str) -> dict[str, Any] | None:
    """`task`'s newest row in machine `flow`, the earlier on a tie; None when the machine holds none."""
    machine = next((f for f in snapshot["flows"] if f["name"] == flow), None)
    rows = [a for a in machine["agents"] if a.get("task") == task] if machine else []
    return max(rows, key=lambda a: a.get("active") or 0, default=None)


def _holding(
    snapshot: dict[str, Any], links: list[dict[str, Any]], task: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The link among `links` whose submachine holds `task` in its newest row, and that row."""
    held = [(link, row) for link in links if (row := _newest(snapshot, link["machine"], task))]
    return max(held, key=lambda pair: pair[1].get("active") or 0, default=None)


def phase_of(agent: dict[str, Any], snapshot: dict[str, Any]) -> tuple[str | None, str | None, dict[str, Any] | None]:
    """An In Progress task's `(phase, substate, flow)`, picked as the kanban card's `climb` does: the newest row among
    the submachines its In Progress row's state links, else among all the In Progress machine links, names the phase
    (that link's state), the substate (that row's state) and the flow. A task held by no submachine reads the In
    Progress row's state alone. A caller asks only for a task in the working lane: one in any other has no phase."""
    machine = linked_phases(snapshot)
    if machine is None:
        return None, None, None
    row = _newest(snapshot, machine["name"], agent["id"])
    links = [link for link in machine["machine"].get("submachines", []) if link["machine"] != machine["name"]]
    linked = _holding(snapshot, [link for link in links if row and link["state"] == row["state"]], agent["id"])
    held = linked or _holding(snapshot, links, agent["id"])
    # the phase machine's row is the position: once it moved on in this stay, past every step machine, they say nothing
    moved_on = (
        row is not None
        and not linked
        and (row.get("active") or 0) >= (agent.get("entered") or 0)
        and (held is None or (row.get("active") or 0) > (held[1].get("active") or 0))
    )
    if held is None or moved_on:
        return (row["state"], None, None) if row else (None, None, None)
    link, held_row = held
    return link["state"], held_row["state"], next(f for f in snapshot["flows"] if f["name"] == link["machine"])
