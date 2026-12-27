"""The parts of a Task's Detail worked out from what a read answers."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from starpulse.contracts.policies.guards import Move
from starpulse.event_log.incident_scope import INCIDENT_LABEL, finders
from starpulse.event_log.stamps import Stamp

#: What an agent reads on the archived move: the move is the task actor's, and an agent asks for it through an edit.
ARCHIVE_REQUEST = (
    "An agent requests this: board_edit with changes: {archived: true} and a reason; the task actor archives it."
)


def move_rows(moves: Mapping[str, dict]) -> list[dict[str, Any]]:
    """A card's `moves`, by column, as the rows the API lists: each with its column and its actors' verdicts."""
    out = []
    for to, raw in moves.items():
        move = Move.read(raw)
        actors = [{"actor": actor, **verdict.model_dump()} for actor, verdict in move.actors.items()]
        row = {"to": to, **move.model_dump(exclude={"actors"}), "actors": actors}
        if to == "archived" and move.allowed and not move.reason:
            row["reason"] = ARCHIVE_REQUEST
        out.append(row)
    return out


def owned_fields(record: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of `record` the Detail serves at its top: the text, links, checklists, comments and seed,
    and the `model` and `effort` it names itself, never the default a card draws."""
    return {
        **{name: record.get(name) or "" for name in ("description", "notes", "plan", "finalSummary")},
        **{
            name: record.get(name) or [] for name in ("references", "documentation", "modifiedFiles", "dependencyNeeds")
        },
        **{
            name: record.get(name) or "" for name in ("adrNeeded", "duplicateSearch", "duplicateResolution", "causedBy")
        },
        "seed": {"cleared": None, **seed} if (seed := record.get("seed")) else None,
        **{name: record.get(name) or None for name in ("model", "effort")},
        "criteria": _numbered(record.get("acceptanceCriteria")),
        "definitionOfDone": _numbered(record.get("definitionOfDone")),
        "comments": [comment_fields(n, each) for n, each in enumerate(record.get("comments") or [], start=1)],
    }


def comment_fields(n: int, comment: Mapping[str, Any]) -> dict[str, Any]:
    """A record's `comment`, the `n`th of its Task, as the API gives it."""
    return {
        "n": n,
        "at": _written(comment.get("created", "")),
        "actor": comment.get("author", ""),
        "text": comment["text"],
        "parkNote": bool(comment.get("parkNote")),
    }


def _numbered(items: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    return [{"n": n, **each} for n, each in enumerate(items or [], start=1)]  # a board's own number, else its place


def _written(created: str) -> datetime:
    if isinstance(created, Stamp):
        return created.at
    try:
        return datetime.fromisoformat(created).astimezone()  # a record stamps a comment in this server's local time
    except ValueError:
        return datetime.fromtimestamp(0, UTC)


def incident_row(record: Mapping[str, Any], fixes: list[str]) -> dict[str, Any] | None:
    """The incident the task's `record` holds, its owner's record as the API lists it with the pull requests `fixes`
    names; none for a task that owns no incident."""
    if not (held := (record.get("actorMemory") or {}).get(INCIDENT_LABEL)):
        return None
    return {
        "source": held["source"],
        "openedAt": held.get("at"),
        "finders": finders(held),
        "topic": held["source"].split(".")[1],
        "failingPull": held.get("failingPull", False),
        "fixPulls": fixes,
        "parked": [{"id": name, "key": name} for name in held.get("parked", [])],
    }


def finished_rounds(
    machines: Mapping[str, Mapping[str, Any]], points: Sequence[dict[str, Any]], rows: Sequence[dict[str, Any]]
) -> dict[str, int]:
    """By machine, how often the task entered a final state: in its history's `points`, and once more where its live
    row in `rows` holds a final state the history, a copy that lags the machine, has not reached."""
    finals = {name: {s["id"] for s in machine["states"] if s.get("final")} for name, machine in machines.items()}
    finals.pop("board", None)  # a lane is no round
    rounds: dict[str, int] = {}
    last: dict[str, str] = {}
    live = [{"machine": row["machine"], "state": row["state"]} for row in rows]
    for point in (*points, *live):
        machine, state = point["machine"], point["state"]
        if state in finals.get(machine, ()) and last.get(machine) != state:
            rounds[machine] = rounds.get(machine, 0) + 1
        last[machine] = state
    return rounds
