"""What meets a task's open event criteria: every run of the criterion's machine the task delivers has posted the event
since the task last opened. A merged pull request is read from its record; every other event from what the machine
posted for the task. A render approval is met by a merge too, unless a bot made it unasked."""

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from starpulse.board.model.acceptance import resolved, worded
from starpulse.contracts.values.task_values import ProofKind

__all__ = ["PULLS", "awaits", "met", "names_approval", "opened", "unmerged"]

#: The machine whose runs are pull requests, each one a task delivers, else each it cites.
PULLS = "pull-request"
_MERGED = "PR_MERGED"

#: One machine's events of a task, oldest first, as (event, state it left the task in, when, id, actor).
Events = Sequence[tuple[str, str | None, datetime, str, str | None]]


def names_approval(text: str, approval: str) -> bool:
    """Whether a criterion's `text` opens with the board's render `approval` phrase, in any case, as the board's Review
    guard matches it; a board with none has no such criterion."""
    return bool(approval) and text.lstrip().lower().startswith(approval.lower())


def _met_by(item: Mapping[str, Any], approval: str) -> tuple[str, str] | None:
    """The machine and event that meet `item` while it is open, None for one they never meet."""
    if resolved(item):
        return None
    if item.get("proof") == ProofKind.EVENT:
        return item["machine"], item["event"]
    # merging approves the render
    if worded(item) and names_approval(item["text"], approval):
        return PULLS, _MERGED
    return None


def awaits(agent: Mapping[str, Any], machine: str | None = None, approval: str = "") -> bool:
    """Whether `agent` has an open criterion an event meets, of `machine` when it names one; one opening with the
    board's render `approval` phrase is met by a merge."""
    return any((by := _met_by(item, approval)) and machine in (None, by[0]) for item in agent.get("criteria", ()))


def opened(board: Events, created: float, closed: Collection[str | None]) -> float:
    """When the task last opened: its creation, or its last move on the `board` machine out of a `closed` state."""
    at, was = created, None
    for _event, state, when, *_ in board:
        if was in closed and state and state not in closed:
            at = when.timestamp()
        was = state or was
    return at


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat()


#: The pull request records a task waits for, by page; None for one the store holds no record of.
Records = Mapping[str, dict[str, Any] | None]


def _merged_at(record: dict[str, Any] | None) -> float | None:
    if record is None or record.get("state") != "MERGED" or not (said := record["verdict"]["merged_at"]):
        return None
    return datetime.fromisoformat(said).timestamp()


def _without_duplicates(records: Records, landed: Callable[[dict[str, Any]], bool]) -> Records:
    """`records` less each closed unmerged one whose head branch, in its repository, another of them merged and landed."""
    landed_branches = {
        (record["repo"], record["verdict"].get("branch"))
        for record in records.values()
        if record and _merged_at(record) is not None and landed(record)
    }
    return {
        url: record
        for url, record in records.items()
        if not (record and record.get("state") == "CLOSED")
        or not (branch := record["verdict"].get("branch"))
        or (record["repo"], branch) not in landed_branches
    }


def _merges(records: Records, landed: Callable[[dict[str, Any]], bool]) -> dict[str, Any] | None:
    merged = []
    for record in records.values():
        if record is None or (at := _merged_at(record)) is None or not landed(record):
            return None
        merged.append(at)
    return {"by": PULLS, "at": _iso(max(merged)), "refs": list(records)} if merged else None


def _since(records: Records, since: float, landed: Callable[[dict[str, Any]], bool]) -> Records:
    """The records that stand for a task's work since it last opened at `since`, replaced ones left out."""
    # a pull request merged before then delivered an earlier opening: it can post nothing more
    records = {url: record for url, record in records.items() if (at := _merged_at(record)) is None or at >= since}
    return _without_duplicates(records, landed)


def unmerged(records: Records, since: float, landed: Callable[[dict[str, Any]], bool]) -> Records | None:
    """The pull requests of `records`, a task's work, not merged onto the default branch since it last opened at
    `since`, by page; None where none of them stands for that opening."""
    if not (standing := _since(records, since, landed)):
        return None
    return {url: record for url, record in standing.items() if _merges({url: record}, landed) is None}


def _approved(records: Records, asked: bool) -> bool:
    """Whether every merge approves the render: a person made it, or a bot one the task `asked` for. A merge whose maker
    nothing named approves nothing."""
    allowed = (False, True) if asked else (False,)
    return all(record is not None and record["verdict"].get("merged_by_bot") in allowed for record in records.values())


def _posted_for_pulls(
    records: Records, trail: Sequence[Mapping[str, Any]], event: str, since: float
) -> dict[str, Any] | None:
    posted = {
        (data.get("repository"), data.get("pull_request")): step["at"]
        for step in trail
        if step["event"] == event and step["at"] >= since and (data := step.get("data"))
    }
    times = [at for record in records.values() if record and (at := posted.get((record["repo"], record["number"])))]
    if not times or len(times) != len(records):
        return None
    return {"by": PULLS, "at": _iso(max(times)), "refs": list(records)}


def _posted(events: Events, machine: str, event: str, since: float) -> dict[str, Any] | None:
    for named, _state, when, event_id, actor in reversed(events):
        if named == event and when.timestamp() >= since:
            return {"by": actor or machine, "at": when.astimezone(UTC).isoformat(), "refs": [event_id]}
    return None


def met(
    agent: Mapping[str, Any],
    events: Mapping[str, Events],
    trail: Sequence[Mapping[str, Any]],
    records: Records,
    since: float,
    landed: Callable[[dict[str, Any]], bool],
    merge_label: str | None = None,
    approval: str = "",
) -> dict[int, dict[str, Any]]:
    """What now meets each open event criterion and render approval of `agent`, by its number. `events` are the task's
    by machine, `records` the pull requests it waits for by page, `trail` what the pull request machine posted for it
    and `landed` says whether a merge reached the default branch. A task labelled `merge_label` asked for a bot's
    merge."""
    found: dict[int, dict[str, Any]] = {}
    records = _since(records, since, landed)
    for item in agent.get("criteria", ()):
        if not (by := _met_by(item, approval)) or (
            item.get("proof") != ProofKind.EVENT and not _approved(records, merge_label in agent.get("labels", ()))
        ):
            continue
        machine, event = by
        if machine != PULLS:
            evidence = _posted(events.get(machine, ()), machine, event, since)
        elif event == _MERGED:
            evidence = _merges(records, landed)
        else:
            evidence = _posted_for_pulls(records, trail, event, since)
        if evidence:
            found[item["n"]] = evidence
    return found
