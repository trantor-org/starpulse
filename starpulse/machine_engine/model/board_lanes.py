"""The Board machine a project's statuses make: the state id a status names, and the moves out of each lane."""

from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotation only
    from starpulse.machine_engine.model.machine_definition import Writer

from starpulse.contracts.legacy_lanes import ARCHIVED, COMPLETED
lazy from starpulse.contracts.adapters import Move

__all__ = [
    "ARCHIVED",
    "COMPLETED",
    "DEFAULT_STATUSES",
    "board_machine",
    "board_moves",
    "done_lanes",
    "lane_id",
    "status_key",
]


#: Upstream's own defaults, used for a project with no `config.yml`.
DEFAULT_STATUSES = ("To Do", "In Progress", "Done")


def status_key(status: str) -> str:
    """The key a board that declares no machine gives a status: lower-cased, spaces as `_`."""
    return status.lower().replace(" ", "_")


#: The name the packages that still guess a state from its label import; the board, event log, machine engine and flow metrics read none.
lane_id = status_key


def done_lanes(done: str) -> tuple[str, str]:
    """The lanes in which a dependency is done to its dependents: the Board's done lane `done`, or `completed`."""
    return done, COMPLETED


def board_machine(statuses: tuple[str, ...]) -> dict:
    """The Board machine a project's statuses make: a state each, and a transition between any two.

    Backlog.md lets a task move to any status, so the machine does too; `to_<state>` names the event.
    """
    ids = [status_key(status) for status in statuses]
    return {
        "states": [
            {"id": status_key(s), "name": s, "initial": i == 0, "final": i == len(statuses) - 1, "priority": 0}
            for i, s in enumerate(statuses)
        ],
        "transitions": [
            {"source": source, "target": target, "event": f"to_{target}"}
            for source in ids
            for target in ids
            if source != target
        ],
        "mainLine": ids,
    }


def board_moves(
    machine: dict, writers: Mapping[str, tuple[Writer, ...]] = {}, lanes: Collection[str] | None = None
) -> dict[str, dict[str, Move]]:
    """The move verdicts out of each lane of a Board machine, by lane and then by the lane reached.

    A machine state that is not among `lanes` (a creation or archive state) is neither left nor reached; `None`
    counts every state as a lane.

    A move's writers are the actors the YAML declares for the events that make it; when any of those events
    declares none, anyone may make the move.
    """
    events: dict[tuple[str, str], list[str]] = {}
    for t in machine["transitions"]:
        if t["source"] != t["target"] and (lanes is None or {t["source"], t["target"]} <= set(lanes)):
            events.setdefault((t["source"], t["target"]), []).append(t["event"])
    moves: dict[str, dict[str, Move]] = {}
    for (source, target), names in events.items():
        declared = [writers.get(name, ()) for name in names]
        actors = () if not all(declared) else tuple(dict.fromkeys(w.actor for ws in declared for w in ws))
        moves.setdefault(source, {})[target] = Move(allowed=True, writers=actors)
    return moves
