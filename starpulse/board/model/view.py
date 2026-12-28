"""A Board task as a verb or a held-task stream reports it, read from a snapshot."""

from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from starpulse.contracts.tasks.classification import SHAPE
from starpulse.contracts.values.state_values import MachineState
from starpulse.machine_engine.model.phase import linked_phases, phase_of, waits
lazy from starpulse.contracts.policies.guards import Move

__all__ = ["read_lane"]

#: Who `task move` moves as: the machine YAML's writers say which moves an agent may make.
AGENT = "agent"


def board_flow(snapshot: dict[str, Any]) -> dict[str, Any]:
    return next(flow for flow in snapshot["flows"] if flow["name"] == "board")


def _at(state: str | None, point: str | None) -> bool:
    """Whether `state` is the State a role points at; a role the machine does not declare is no State."""
    return point is not None and state == point


def roles_of(snapshot: dict[str, Any]) -> SimpleNamespace:
    """The snapshot's state roles, each point an attribute: `roles_of(snapshot).done` is the State where work is done."""
    return SimpleNamespace(**snapshot["roles"])


def _agent_session_moves(task: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each column's verdict as an agent session meets it: a move the board machine leaves to others is refused."""
    return {
        column: Move.read(raw).for_actor(AGENT).model_dump(include={"allowed", "reason", "skill"})
        for column, raw in (task.get("moves") or {}).items()
    }


#: What the board says of a pull request whose checks keep a task out of the review lane.
_CHECKS_SAID = {"pending": "required checks not all passed", "failing": "has failing checks"}


def _review_held(
    moves: dict[str, dict[str, Any]], pulls: Iterable[dict[str, Any]], review: str | None
) -> dict[str, dict[str, Any]]:
    """`moves` with the review lane refused for every actor while a pull request the task cites has pending or failing
    checks: the verdict the write-time hook gives (`board_validate._not_green`), which the move set alone cannot see."""
    held = next(
        (pull for pull in pulls if pull["checks"] in _CHECKS_SAID and not pull["merged"] and not pull["closed"]), None
    )
    if held is None or review not in moves:
        return moves
    reason = f"PR {held['repo']}#{held['number']} {_CHECKS_SAID[held['checks']]}"
    return {**moves, review: {**moves[review], "allowed": False, "reason": reason}}


def done_ids(snapshot: dict[str, Any]) -> set[str]:
    """The tasks a dependency no longer waits on: those in the done lane, those past their hot day (`cold_done`, held
    by a feed's own snapshot, never the stored one) and those settled in the done state."""
    points = roles_of(snapshot)
    done = {task["id"] for task in board_flow(snapshot)["agents"] if _at(task["state"], points.done)}
    done |= set(snapshot.get("cold_done", ()))
    return done | {task_id for task_id, entry in snapshot["settled"].items() if _at(entry["state"], points.done)}


def skill_of(substate: str | None, flow: dict[str, Any] | None) -> dict[str, Any] | None:
    """The skill a held task is in: its machine's states in order, the state it holds, and the next edge its machine declares."""
    if flow is None:
        return None
    return {
        "name": flow["name"],
        "states": [state["id"] for state in flow["machine"]["states"]],
        "current": substate,
        "next": flow["machine"].get("next"),
    }


def read_lane(
    state: str,
    phase: str | None = None,
    *,
    archived: bool = False,
    done: str | None = None,
    working: str | None = None,
    waiting: str | None = None,
    final: str | None = None,
    waiting_role: str | None = None,
    phases: Mapping[str, Any] | None = None,
) -> str:
    """The lane a task in the `state` column reads in: the `final` one for an archived one outside the `done` column,
    else the `waiting` one while the drawn phase machine `phases` types its `working` lane's phase with `waiting_role`,
    whatever lane the board still holds. A board with none of those lanes reads the state as it is."""
    if archived and state != done and final:
        return final
    parked = working is not None and state == working and waits(phases, phase, waiting_role)
    return waiting if waiting and parked else state


#: The Deliver substates a pull request is open in, past the one that opens it; `review_fix` is every phase after.
_OPENED = (MachineState.PR_OPENED, MachineState.PR_READY)


def ran_deliver(phase: str | None, substate: str | None, delivery: str | None) -> bool:
    """Whether the holder's `delivery` run is at or past an open pull request, so the task owes a `delivers` link; a
    board with no delivery phase (None) owes none."""
    return delivery is not None and (phase == MachineState.REVIEW_FIX or (phase == delivery and substate in _OPENED))


def _unlinked(task: dict[str, Any], phase: str | None, substate: str | None, delivery: str | None) -> str:
    """What a task read says of an In Progress task whose holder ran deliver and that has no `delivers` link: its pull request is on no task read."""
    return (
        ""
        if not ran_deliver(phase, substate, delivery) or task.get("delivered")
        else f"{task['id']} ran deliver and has no `delivers` link: its pull request is on no task until its holder reruns deliver (`command_run` of `deliver`)."
    )


def task_view(task: dict[str, Any], snapshot: dict[str, Any], done: set[str] | None = None) -> dict[str, Any]:
    """A Board task as a verb reports it. It waits on each dependency not in `done`, read from `snapshot` when absent:
    a caller viewing many tasks passes it once rather than rescanning the board per task. A Done task of the snapshot
    is a slim card with no dependencies, pulls or moves: `task show` reads its record instead."""
    pulls = {pull["url"]: pull for pull in [*snapshot["pulls"].get(task["id"], []), *task.get("pulls", [])]}
    if done is None:
        done = done_ids(snapshot)
    phase, substate, skill = None, None, None
    points = roles_of(snapshot)
    if _at(task["state"], points.working):
        if "phase" in task:  # a one-task read carries the board's own answer, and its snapshot no machine rows
            phase, substate, skill = task["phase"], task["substate"], task["skill"]
        else:
            phase, substate, flow = phase_of(task, snapshot)
            skill = skill_of(substate, flow)
    entered = task.get("entered")
    dependencies = task.get("dependencies", [])
    phases = (linked_phases(snapshot) or {}).get("machine")
    drawn = board_flow(snapshot)["machine"]["states"] if phase else ()
    waiting_role = next((state.get("role") for state in drawn if state["id"] == points.waiting), None)
    lane = read_lane(
        task["state"],
        phase,
        working=points.working,
        waiting=points.waiting,
        final=points.final,
        waiting_role=waiting_role,
        phases=phases,
    )
    return {
        "id": task["id"],
        "title": task["title"],
        "lane": lane,
        "phase": phase,
        "substate": substate,
        "skill": skill,
        "done_at": datetime.fromtimestamp(entered, UTC).isoformat()
        if _at(task["state"], points.done) and entered
        else None,
        "assignee": task.get("assignee", ""),
        "milestone": task["milestone"],
        "type": task.get("type", ""),
        "impact": task.get("impact", ""),
        "urgency": task.get("urgency", ""),
        "labels": task["labels"],
        **{field: task.get(field) for field in SHAPE},
        "dependencies": dependencies,
        "waiting_on": [dependency for dependency in dependencies if dependency not in done],
        "criteria": task.get("criteria", []),
        "start_criteria": task.get("start_criteria") or [],
        "ask": task.get("ask") or None,
        "pause_reason": task.get("pause_reason", ""),
        "readable": task.get("readable", ""),
        "unlinked": _unlinked(task, phase, substate, snapshot.get("delivery_phase")),
        "source": task.get("source", ""),
        "follows": task.get("follows", ""),
        "prs": [pulls.get(url, {"url": url}) for url in task.get("prs", [])],
        "moves": _review_held(_agent_session_moves(task), pulls.values(), roles_of(snapshot).review),
        "frozen": task.get("frozen"),
        "resume_held": bool(task.get("resume_held")),  # its holder is gone and the task actor holds its resume
        "reply_owed": task.get("reply_owed"),  # the reply a send-back hold still waits on
        "updated_at": task.get("updated_at", entered),  # a Done task's slim dot keeps only when it entered Done
    }


def listed_view(task: dict[str, Any], snapshot: dict[str, Any], done: set[str] | None = None) -> dict[str, Any]:
    """A task as `board` lists it: `task_view` without the moves and `readable` verdict, which `task show` reads."""
    return {key: value for key, value in task_view(task, snapshot, done).items() if key not in ("moves", "readable")}


def board_columns(
    snapshot: dict[str, Any], kept: Callable[[dict[str, Any]], bool], state: str | None = None
) -> dict[str, Any]:
    """Each Board column, or only `state`'s, with the tasks in it that `kept` keeps."""
    board = board_flow(snapshot)
    done = done_ids(snapshot)
    return {
        "columns": [
            {
                "state": column["id"],
                "name": column["name"],
                "tasks": [
                    view
                    for a in board["agents"]
                    if kept(a)
                    for view in [listed_view(a, snapshot, done)]
                    if view["lane"] == column["id"]
                ],
            }
            for column in board["machine"]["states"]
            if not column.get("hidden") and (not state or column["id"] == state)
        ]
    }
