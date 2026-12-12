"""A Board task as a verb or a held-task stream reports it, read from a snapshot."""

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from starpulse.contracts.classification import ALLOWED, profile_of
from starpulse.contracts.legacy_lanes import PARKED_PHASE
from starpulse.github.model.pulls import pull_url
from starpulse.machine_engine.model.phase import phase_of
lazy from starpulse.contracts.adapters import Move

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


def _agent_moves(agent: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The verdict on each column as the agent meets it: a move the board machine leaves to others is refused."""
    return {
        column: Move.read(raw).for_actor(AGENT).model_dump(include={"allowed", "reason", "skill"})
        for column, raw in (agent.get("moves") or {}).items()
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
    roles = roles_of(snapshot)
    done = {task["id"] for task in board_flow(snapshot)["agents"] if _at(task["state"], roles.done)}
    done |= set(snapshot.get("cold_done", ()))
    return done | {task_id for task_id, entry in snapshot["settled"].items() if _at(entry["state"], roles.done)}


def _stored_pull(pull: dict[str, Any]) -> dict[str, Any] | None:
    """A pull request as a task record stores it (repo, number, state and a check list, no url) in the shape a view
    reads; one with a url is kept as stored, one naming neither a url nor a repo and number is dropped."""
    if pull.get("url"):
        return pull
    if not (pull.get("repo") and pull.get("number")):
        return None
    state = pull.get("state")
    url = pull_url(pull["repo"], pull["number"])
    return {**pull, "url": url, "merged": state == "MERGED", "closed": state == "CLOSED", "checks": ""}


def cold_agent(task_id: str, record: dict[str, Any], done: str, entered: float | None = None) -> dict[str, Any]:
    """A cold done task as a snapshot agent, built from its board record (the task query's `record`) for a verb to view whole:
    `entered` is when it entered its lane, and the record's stored pull requests ride as `pulls`."""
    pulls = [row for pull in record.get("pulls", []) if (row := _stored_pull(pull))]
    return {
        "id": task_id,
        "title": record["title"],
        "state": done,
        "profile": profile_of(record.get("model"), record.get("effort")),
        "milestone": record["milestone"],
        "type": record["type"],
        "impact": record.get("impact", ""),
        "urgency": record.get("urgency", ""),
        "source": record.get("source", ""),
        "follows": record.get("follows", ""),
        "labels": record["labels"],
        **{field: record[field] for field in ALLOWED if record.get(field) is not None},
        "model": record.get("model") or "",
        "effort": record.get("effort") or "",
        "dependencies": record["dependencies"],
        "criteria": [{"text": item["text"], "checked": item["checked"]} for item in record["acceptanceCriteria"]],
        "entered": entered,
        "prs": [pull["url"] for pull in pulls],
        "pulls": pulls,
        "moves": {},
        "description": record["description"],
    }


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
) -> str:
    """The lane a task in the `state` column reads in: the `final` one for an archived one outside the `done` column,
    else the `waiting` one while its `working` lane's phase is parked, whatever lane the board still holds. A board
    with none of those lanes reads the state as it is."""
    if archived and state != done and final:
        return final
    return waiting if waiting and working is not None and state == working and phase == PARKED_PHASE else state


#: The Deliver substates a pull request is open in, past the one that opens it; `review_fix` is every phase after.
_OPENED = ("pr_opened", "ci_green", "pr_ready")


def ran_deliver(phase: str | None, substate: str | None, delivery: str | None) -> bool:
    """Whether the holder's `delivery` run is at or past an open pull request, so the task owes a `delivers` link; a
    board with no delivery phase (None) owes none."""
    return delivery is not None and (phase == "review_fix" or (phase == delivery and substate in _OPENED))


def _unlinked(agent: dict[str, Any], phase: str | None, substate: str | None, delivery: str | None) -> str:
    """What a task read says of an In Progress task whose holder ran deliver and that has no `delivers` link: its pull request is on no task read."""
    return (
        ""
        if not ran_deliver(phase, substate, delivery) or agent.get("delivered")
        else f"{agent['id']} ran deliver and has no `delivers` link: its pull request is on no task until its holder reruns deliver (`command_run` of `deliver`)."
    )


def task_view(agent: dict[str, Any], snapshot: dict[str, Any], done: set[str] | None = None) -> dict[str, Any]:
    """A Board task as a verb reports it. It waits on each dependency not in `done`, read from `snapshot` when absent:
    a caller viewing many tasks passes it once rather than rescanning the board per task. A Done task of the snapshot
    is a slim card with no dependencies, pulls or moves: `task show` reads its record instead."""
    pulls = {pull["url"]: pull for pull in [*snapshot["pulls"].get(agent["id"], []), *agent.get("pulls", [])]}
    if done is None:
        done = done_ids(snapshot)
    phase, substate, skill = None, None, None
    roles = roles_of(snapshot)
    if _at(agent["state"], roles.working):
        if "phase" in agent:  # a one-task read carries the board's own answer, and its snapshot no machine rows
            phase, substate, skill = agent["phase"], agent["substate"], agent["skill"]
        else:
            phase, substate, flow = phase_of(agent, snapshot)
            skill = skill_of(substate, flow)
    entered = agent.get("entered")
    dependencies = agent.get("dependencies", [])
    return {
        "id": agent["id"],
        "title": agent["title"],
        "lane": read_lane(agent["state"], phase, working=roles.working, waiting=roles.waiting, final=roles.final),
        "phase": phase,
        "substate": substate,
        "skill": skill,
        "done_at": datetime.fromtimestamp(entered, UTC).isoformat()
        if _at(agent["state"], roles.done) and entered
        else None,
        "profile": agent["profile"],
        "assignee": agent.get("assignee", ""),
        "milestone": agent["milestone"],
        "type": agent.get("type", ""),
        "impact": agent.get("impact", ""),
        "urgency": agent.get("urgency", ""),
        "labels": agent["labels"],
        **{field: agent.get(field) for field in ALLOWED},
        "dependencies": dependencies,
        "waiting_on": [dependency for dependency in dependencies if dependency not in done],
        "criteria": agent.get("criteria", []),
        "start_criteria": agent.get("start_criteria") or [],
        "ask": agent.get("ask") or None,
        "pause_reason": agent.get("pause_reason", ""),
        "readable": agent.get("readable", ""),
        "unlinked": _unlinked(agent, phase, substate, snapshot.get("delivery_phase")),
        "source": agent.get("source", ""),
        "follows": agent.get("follows", ""),
        "prs": [pulls.get(url, {"url": url}) for url in agent.get("prs", [])],
        "moves": _review_held(_agent_moves(agent), pulls.values(), roles_of(snapshot).review),
        "released": agent.get("released"),
        "frozen": agent.get("frozen"),
        "resume_held": bool(agent.get("resume_held")),  # its holder is gone and the task actor holds its resume
        "reply_owed": agent.get("reply_owed"),  # the reply a send-back hold still waits on
        "updated_at": agent.get("updated_at", entered),  # a Done task's slim dot keeps only when it entered Done
    }


def listed_view(agent: dict[str, Any], snapshot: dict[str, Any], done: set[str] | None = None) -> dict[str, Any]:
    """A task as `board` lists it: `task_view` without the moves and `readable` verdict, which `task show` reads."""
    return {key: value for key, value in task_view(agent, snapshot, done).items() if key not in ("moves", "readable")}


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
