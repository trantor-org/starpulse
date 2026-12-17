"""A task's Trajectory: its machine-event rows on the machines that keep history, read in the order they were recorded.

The board machine's rows are its lane moves, which `HistoryStore` reads as lanes, so they are left out here.
"""

import json

from sqlalchemy import Connection, Row, bindparam, func, select

from starpulse.event_log import machine_refs
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import BOARD_MACHINE, epoch, machine_events

__all__ = ["of_task", "path_of"]

_C = machine_events.c
_ORDER = (_C.occurred_at, _C.seq)


#: Every event of the task named `task` on a machine but the board's, built once since building it per call cost more than running it.
_OF_TASK = (
    select(
        epoch(_C.occurred_at).label("at"),
        machine_refs.name_of(_C.machine_id).label("machine"),
        _C.event,
        machine_refs.key_of(_C.state_id).label("state"),
        machine_refs.hash_of(_C.machine_version_id).label("version"),
    )
    .where(_C.task_id == task_uuid.of(bindparam("task")), _C.machine_id != machine_refs.id_of(BOARD_MACHINE))
    .order_by(*_ORDER)
)


def of_task(db: Connection, task: str, machine: str | None = None) -> list[Row]:
    """The task's events, on `machine` or on every machine but the board's for None, oldest first, as `(at, machine,
    event, state, version)` rows."""
    query = _OF_TASK if machine is None else _OF_TASK.where(_C.machine_id == machine_refs.id_of(machine))
    return list(db.execute(query, {"task": task}).all())


def path_of(db: Connection, task: str, machine: str) -> list[tuple[float, str, str | None]]:
    """`task`'s events on `machine`, oldest first, as `(at, event, state)`, read as one row so a busy server is waited
    on once rather than at every event."""
    step = func.json_array(
        func.printf("%!.17g", epoch(_C.occurred_at)), _C.event, machine_refs.key_of(_C.state_id)
    )  # the time whole
    query = select(func.json_group_array(step).aggregate_order_by(*_ORDER)).where(
        _C.task_id == task_uuid.of(task),
        _C.machine_id == machine_refs.id_of(machine),
        _C.machine_id != machine_refs.id_of(BOARD_MACHINE),
    )
    return [(float(at), event, state) for at, event, state in json.loads(db.execute(query).scalar_one())]
