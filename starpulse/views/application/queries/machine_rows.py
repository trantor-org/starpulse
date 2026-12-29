"""Machine rows as list resources: `GET /api/v1/tasks/{id}/rows` (every row of one task, the Board's lanes first, each with
its whole trail) and `GET /api/v1/machines/{name}/rows` (the rows one machine, or with `-` every one but the Board's, holds, none with a trail)."""

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from functools import cache
from operator import itemgetter
from typing import Any

from pydantic_core import from_json, to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import NotHere
from starpulse.event_log.schema.stamps import epoch_of, iso
from starpulse.machine_engine.model.transitions import Table
from starpulse.views.application.queries.task.detail import finished_rounds
from starpulse.views.model.machine_shape import BOARD

#: The machine name that reads every machine but the Board's at once (AIP-159).
EVERY = "-"

#: A machine row's fields as the page reads them, its trail steps beside them.
_FIELDS = tuple((name, name, None) for name in ("machine", "id", "title", "model", "task", "state", "steps", "active"))
ROW = (*_FIELDS, ("trail", "trail", tuple((name, name, None) for name in ("state", "event", "at", "id"))))


def task_rows(
    task: str, feed: BoardFeed, creation: Callable[[str], dict | None], only: str | None = None
) -> list[dict[str, Any]]:
    """`task`'s row on the board and on every machine it has one (`only`: that machine's alone), each with every step the
    log holds of it and the rounds of its machine the task finished; 404 for a task with no row that the board does not
    hold. A machine that records no events keeps the steps its row holds. `creation` reads who made a Board task. An
    `only` read reads no other machine's row, save to tell a run no Board holds from a task that is not there."""
    key, lane = feed.lane_of(task)
    rows, count = ("[]", 0) if only == BOARD else feed.machine_array(ROW, only, task=key)
    # a run no Board holds may have rows on other machines alone: its `only` read is an empty list, not a 404
    if not count and lane is None and not (only and feed.machine_array(ROW, task=key)[1]):
        raise NotHere(noun="task", ref=task).refused()
    logged = feed.task_events(key, only)
    items = _with_trails(rows, logged, feed)
    if lane is not None and only in (None, BOARD):
        items.insert(0, _board_row(key, lane, logged.get(BOARD, []), creation(key)))
    return items


def trail_rows(key: str, feed: BoardFeed) -> list[dict[str, Any]]:
    """The rows `rows_of_task` answers for the task filed under `key`, without the Board's."""
    return _with_trails(feed.machine_array(ROW, task=key)[0], feed.task_events(key), feed)


def v1_rows(
    rows: list[dict[str, Any]], feed: BoardFeed, known: Mapping[str, str] | None = None
) -> list[dict[str, Any]]:
    """`rows` as `/api/v1` sends them: each subject by `key`, its Task by id, its times named as the API record says.
    `known` is the ids, by key, a caller has already read; only the others are looked up."""
    ids = dict(known or {})
    if wanted := {row["id"] for row in rows} - ids.keys():
        ids |= feed.uuids(wanted)
    return [_v1_row(row, ids.get(row["id"])) for row in rows]


#: The fields of a page's row that `/api/v1` names otherwise or not at all.
_UNSENT = frozenset({"id", "title", "model", "task", "active"})


def _v1_row(row: dict[str, Any], task_id: str | None) -> dict[str, Any]:
    sent = {name: value for name, value in row.items() if name not in _UNSENT}
    sent |= {"key": row["id"], "taskId": task_id, "activeOn": row["active"]}
    if "trail" in row:
        sent["trail"] = [_v1_step(step) for step in row["trail"]]
    return sent


def _v1_step(step: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in step.items() if name != "at"} | {"occurredOn": step["at"]}


def _with_trails(rows: str, logged: dict, feed: BoardFeed) -> list[dict[str, Any]]:
    items = from_json(rows)
    points: list[dict[str, Any]] = []
    for row in items:
        if events := logged.get(row["machine"]):
            row["trail"] = _steps(feed.machines[row["machine"]], events, row["trail"])
            points += [{"machine": row["machine"], "state": step["state"]} for step in row["trail"]]
    rounds = finished_rounds(feed.machines, points, items)
    for row in items:
        row["finishedRounds"] = rounds.get(row["machine"], 0)
    return items


def _board_row(
    task: str, lane: str, events: list[tuple[str, str | None, datetime, str, str | None]], made: dict | None
) -> dict[str, Any]:
    """The Board's row of `task`: a step for each lane `events` took it into, the first by whoever `made` names as its
    creator."""
    trail: list[dict[str, Any]] = []
    for event, state, at, _, actor in events:
        if state and (not trail or trail[-1]["state"] != state):  # a second writer of a move repeats its lane
            trail.append({"state": state, "event": event, "at": iso(at), "id": None, "by": actor})
    if trail and made and made["by"]:
        trail[0]["by"] = made["by"]
    since = trail[-1]["at"] if trail else iso(made["at"] if made else 0.0)
    return {
        "machine": BOARD,
        "id": task,
        "title": task,
        "model": "",
        "task": task,
        "state": lane,
        "steps": len(trail),
        "active": since,
        "finishedRounds": 0,  # a lane is no round
        "trail": trail,
    }


def _steps(
    machine: dict,
    events: list[tuple[str, str | None, datetime, str, str | None]],
    stored: list[dict[str, str | None]],
) -> list[dict[str, str | None]]:
    """The steps `events` took on `machine` and those `stored` that the log lacks, oldest first. An event is a step when it
    changed the state, whatever the definition declares today, or the definition declares it from there; only a third
    party's step names its subject."""
    table, named = Table(machine), bool(machine.get("source"))
    target_of = cache(table.target)  # a long trail repeats its moves: each (state, event) is placed once
    before, logged, times = table.initial, [], defaultdict[str, list[float]](list)
    for event, state, at, event_id, actor in events:
        target = target_of(before, event)
        after = state or target or before
        if target is not None or after != before:
            step = {"state": after, "event": event, "at": iso(at), "id": event_id if named else None, "by": actor}
            logged.append((at.timestamp(), step))
            times[event].append(at.timestamp())
        before = after
    unlogged = [
        (at, step)
        for step, at in ((step, epoch_of(str(step["at"]))) for step in stored)
        if not any(abs(at - when) < 0.001 for when in times.get(str(step["event"]), ()))
    ]
    return [step for _, step in sorted(logged + unlogged, key=itemgetter(0))]


def _drawn(machine: str, feed: BoardFeed) -> list[str]:
    """The machines the board draws beside its own; 404 for a `machine` that is neither one of them nor `-`."""
    drawn = [name for name in feed.machines if name != BOARD]
    if machine != EVERY and machine not in drawn:
        raise NotHere(noun="machine", ref=machine, known=sorted(drawn)).refused()
    return drawn


def _machines_read(machine: str, feed: BoardFeed, named: set[str] | None) -> list[str]:
    """The machines a read of `machine` (`-`: every one the board draws but its own) keeps, those `named` alone when
    given; 404 for a machine the board does not draw."""
    drawn = _drawn(machine, feed)
    return [name for name in ([machine] if machine != EVERY else drawn) if named is None or name in named]


def rows_following_of_machine(
    machine: str,
    feed: BoardFeed,
    position: Callable[[], int],
    after: tuple[str, str],
    size: int,
    *,
    named: set[str] | None,
    open_only: bool,
) -> tuple[int, bytes, int, tuple[str, str] | None]:
    """The stream position and `BoardFeed.rows_page` of the machines read."""
    read = _machines_read(machine, feed, named)
    at = position()  # before the rows: a change after it is replayed, none is missed
    return at, *feed.rows_page(read, after, size, open_only=open_only)


def every_row_count(feed: BoardFeed, position: Callable[[], int]) -> tuple[int, list[tuple[str, str, int, int]]]:
    """The stream position and `BoardFeed.row_counts` of every machine but the Board's."""
    drawn = _drawn(EVERY, feed)
    at = position()
    return at, feed.row_counts(drawn)


def rows_of_machine(
    machine: str, tasks: Sequence[str], feed: BoardFeed, position: Callable[[], int], *, open_only: bool = False
) -> bytes:
    """`machine`'s rows (`-`: every one's but the Board's, one machine after another), none with a trail, as a page: those of
    the live board (a done task's only while the board keeps it), or each of `tasks` in the order named, a task a machine
    places nowhere as a row in its initial state; 404 for a machine the board does not draw or a task it does not hold. A
    run that is no Board task has a row only where a machine places it. `open_only` keeps the rows of open Tasks alone,
    of those named too."""
    drawn = _drawn(machine, feed)
    at = position()
    if not tasks:
        only = None if machine == EVERY else machine
        return _page(at, feed.machine_array(_FIELDS, only, open_only=open_only)[0].encode())
    named = list(dict.fromkeys(tasks))
    loose: set[str] = set()
    located: dict[str, tuple[str, bool, bool, float | None]] = {}
    if open_only:
        opened = feed.open_keys()
        located = feed.locate_many(named)
        # a name no Board task answers to stays for the check below, which refuses it as it does without `open`, and
        # gives no row: such a run is no open Task
        loose = {task for task, (_, board, archived, _) in located.items() if not (board or archived)}
        named = [task for task, (key, *_) in located.items() if key in opened or task in loose]
    placed = feed.machine_rows(drawn if machine == EVERY else [machine], named)
    held = set().union(*placed.values())
    unplaced = [task for task in named if any(task not in rows for rows in placed.values())]
    made = feed.created(unplaced)
    located |= feed.locate_many([task for task in unplaced if not made.get(task) and task not in located])
    since = {task: made.get(task) or _written(located[task]) for task in unplaced}
    if unknown := next((task for task in unplaced if since[task] is None and task not in held), None):
        raise NotHere(noun="task", ref=unknown).refused()
    found: list[dict[str, object]] = []
    for name, rows in placed.items():
        initial = Table(feed.machines[name]).initial
        for task in (task for task in named if task not in loose):
            if task in rows:
                found.append(_row(name, task, rows[task]))
            elif (at_start := since[task]) is not None:
                found.append(_row(name, task, _initial(task, initial, at_start)))
    return _page(at, to_json(found))


def _written(located: tuple[str, bool, bool, float | None]) -> float | None:
    """When the Board task `locate` found was last written, for the one the batch read by id did not find; None for no
    Board task."""
    _, open_, archived, updated = located
    return (updated or 0.0) if open_ or archived else None


def _initial(task: str, state: str, since: float) -> dict[str, object]:
    """The row of a task a machine places nowhere: it has been in the machine's initial state since it was made."""
    return {"title": task, "model": "", "state": state, "steps": 0, "active": since}


def _row(machine: str, task: str, task_row: dict) -> dict[str, object]:
    return {
        "machine": machine,
        "id": task,
        "title": task_row["title"],
        "model": task_row["model"],
        "task": task,
        "state": task_row["state"],
        "steps": task_row["steps"],
        "active": iso(task_row["active"]),
    }


def _page(at: int, rows: bytes) -> bytes:
    return b'{"position":%d,"items":%s}' % (at, rows)
