"""The newest checkpoint a pause left on a task, and the lanes the task has entered since."""

from typing import NamedTuple

from sqlalchemy import Engine, bindparam, select

from starpulse.event_log.machines import machine_refs
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.tables import comments
from starpulse.event_log.schema.tables import BOARD_MACHINE, machine_events

__all__ = ["Checkpointed", "newest"]


class Checkpointed(NamedTuple):
    at: float
    #: `(at, from, to)` for each lane change since `at`, oldest first.
    moves: list[tuple[float, str | None, str]]


_NOTE = (
    select(comments.c.at)
    .where(comments.c.task_id == task_uuid.of(bindparam("task")), comments.c.park_note)
    .order_by(comments.c.n.desc())
    .limit(1)
)
_LANES = (
    select(machine_events.c.occurred_on, machine_refs.key_of(machine_events.c.state_id))
    .where(
        machine_events.c.machine_id == machine_refs.id_of(BOARD_MACHINE),
        machine_events.c.task_id == task_uuid.of(bindparam("task")),
    )
    .order_by(machine_events.c.occurred_on, machine_events.c.seq)
)


def newest(engine: Engine, task: str) -> Checkpointed | None:
    """`task`'s newest checkpoint; None when no pause left one."""
    with engine.connect() as db:
        if (at := db.execute(_NOTE, {"task": task}).scalar()) is None:
            return None
        lanes = [(entered.timestamp(), lane) for entered, lane in db.execute(_LANES, {"task": task})]
    lefts = [None, *(lane for _, lane in lanes)]
    moves = [(entered, left, lane) for left, (entered, lane) in zip(lefts, lanes, strict=False)]
    return Checkpointed(at.timestamp(), [move for move in moves if move[0] >= at.timestamp() and move[1] != move[2]])
