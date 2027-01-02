"""The rows machines hold: one task's, each with its whole trail, as its record carries them, and how many sit in each
state of each machine."""

from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import datetime
from functools import cache
from operator import itemgetter
from typing import Any

from pydantic_core import from_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.tasks.keys import reply_key_parts
from starpulse.event_log.schema.stamps import epoch_of, iso
from starpulse.machine_engine.model.transitions import Table
from starpulse.views.application.queries.task.detail import finished_rounds
from starpulse.views.model.machine_shape import BOARD

#: A machine row's fields as the page reads them, its trail steps beside them.
ROW = (
    *((name, name, None) for name in ("rowId", "machine", "id", "title", "model", "task", "state", "steps", "active")),
    ("trail", "trail", tuple((name, name, None) for name in ("state", "event", "at", "id"))),
)


def trail_rows(key: str, feed: BoardFeed) -> list[dict[str, Any]]:
    """The row of the task filed under `key` on every machine it has one but the Board's, each with every step the log
    holds of it and the rounds of its machine the task finished. A machine that records no events keeps the steps its row
    holds."""
    return _with_trails(feed.machine_array(ROW, key), feed.task_events(key), feed)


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
_UNSENT = frozenset({"rowId", "id", "title", "model", "task", "active"})


def _v1_row(row: dict[str, Any], task_id: str | None) -> dict[str, Any]:
    sent = {name: value for name, value in row.items() if name not in _UNSENT}
    sent |= {"id": row["rowId"], "key": row["id"], "taskId": task_id, "activeOn": row["active"]}
    sent |= reply_key_parts(row["id"] if task_id else None)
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


def every_row_count(feed: BoardFeed, position: Callable[[], int]) -> tuple[int, list[tuple[str, str, int, int]]]:
    """The stream position and `BoardFeed.row_counts` of every machine but the Board's."""
    drawn = [name for name in feed.machines if name != BOARD]
    at = position()  # before the rows: a change after it is replayed, none is missed
    return at, feed.row_counts(drawn)
