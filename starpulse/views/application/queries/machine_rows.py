"""Machine rows as list resources: `GET /api/tasks/{id}/rows` (every row of one task, each with its whole trail) and
`GET /api/machines/{name}/rows` (the rows one machine holds, none with a trail)."""

from collections.abc import Callable, Sequence
from datetime import datetime
from operator import itemgetter

from pydantic_core import from_json, to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import NotHere
from starpulse.contracts.stamps import epoch_of, iso
from starpulse.machine_engine.model.transitions import Table
from starpulse.views.model.machine_shape import BOARD

#: A machine row's fields as the page reads them, its trail steps beside them.
_FIELDS = tuple((name, name, None) for name in ("machine", "id", "title", "model", "task", "state", "steps", "active"))
ROW = (*_FIELDS, ("trail", "trail", tuple((name, name, None) for name in ("state", "event", "at", "id"))))


def rows_of_task(task: str, feed: BoardFeed, position: Callable[[], int]) -> bytes:
    """`task`'s row on every machine but the board, each with every step the log holds of it, as a page; 404 for a task with
    no row that the board does not hold. A machine that records no events keeps the steps its row holds."""
    at = position()  # before the rows: a change after it is replayed, none is missed
    rows, count = feed.machine_array(ROW, task=task)
    if not count and not any(feed.locate(task)[1:3]):
        raise NotHere(noun="task", ref=task).refused()
    return _page(at, _whole(rows, task, feed))


def _whole(rows: str, task: str, feed: BoardFeed) -> bytes:
    """The JSON array `rows` of `task`'s machine rows, each trail holding the steps of the events the log holds as well as
    its own: a row stores only its newest ones."""
    logged = feed.task_events(task)
    if not logged:
        return rows.encode()
    items = from_json(rows)
    for row in items:
        if events := logged.get(row["machine"]):
            row["trail"] = _steps(feed.machines[row["machine"]], events, row["trail"])
    return to_json(items)


def _steps(
    machine: dict, events: list[tuple[str, str | None, datetime, str]], stored: list[dict[str, str | None]]
) -> list[dict[str, str | None]]:
    """The steps `events` took on `machine` and those `stored` that the log lacks, oldest first. An event is a step when it
    changed the state, whatever the definition declares today, or the definition declares it from there; only a third
    party's step names its subject."""
    table = Table(machine)
    before, logged = table.initial, []
    for event, state, at, event_id in events:
        target = table.target(before, event)
        after = state or target or before
        if target is not None or after != before:
            step = {"state": after, "event": event, "at": iso(at), "id": event_id if machine.get("source") else None}
            logged.append((at.timestamp(), step))
        before = after
    unlogged = [
        (at, step)
        for step, at in ((step, epoch_of(str(step["at"]))) for step in stored)
        if not any(step["event"] == other["event"] and abs(at - when) < 0.001 for when, other in logged)
    ]
    return [step for _, step in sorted(logged + unlogged, key=itemgetter(0))]


def rows_of_machine(machine: str, tasks: Sequence[str], feed: BoardFeed, position: Callable[[], int]) -> bytes:
    """`machine`'s rows, none with a trail, as a page: those of the live board (a done task's only while the board keeps it), or each of `tasks` in the order named, a
    task it places nowhere as a row in its initial state; 404 for a machine the board does not draw or a task it does not hold."""
    if machine == BOARD or machine not in feed.machines:
        raise NotHere(noun="machine", ref=machine, known=sorted(set(feed.machines) - {BOARD})).refused()
    at = position()
    if not tasks:
        return _page(at, feed.machine_array(_FIELDS, machine)[0].encode())
    named = list(dict.fromkeys(tasks))
    placed, initial = feed.machine_rows(machine, named), Table(feed.machines[machine]).initial
    made = feed.created([task for task in named if task not in placed])
    return _page(
        at,
        to_json(
            [
                _row(machine, task, placed[task])
                if task in placed
                else _row(machine, task, _initial(task, initial, made.get(task) or _written(task, feed)))
                for task in named
            ]
        ),
    )


def _written(task: str, feed: BoardFeed) -> float:
    """When the Board task a key, UUID or alias names was last written, for the one the batch read by id did not find;
    404 for none."""
    _, open_, archived, updated = feed.locate(task)
    if not (open_ or archived):
        raise NotHere(noun="task", ref=task).refused()
    return updated or 0.0


def _initial(task: str, state: str, since: float) -> dict[str, object]:
    """The row of a task a machine places nowhere: it has been in the machine's initial state since it was made."""
    return {"title": task, "model": "", "state": state, "steps": 0, "active": since}


def _row(machine: str, task: str, agent: dict) -> dict[str, object]:
    return {
        "machine": machine,
        "id": task,
        "title": agent["title"],
        "model": agent["model"],
        "task": task,
        "state": agent["state"],
        "steps": agent["steps"],
        "active": iso(agent["active"]),
    }


def _page(at: int, rows: bytes) -> bytes:
    return b'{"position":%d,"items":%s}' % (at, rows)
