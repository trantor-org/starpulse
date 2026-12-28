"""A task's Trajectory: its machine-event rows on the machines that keep history, read in the order they were recorded.

The board machine's rows are its lane moves, which `HistoryStore` reads as lanes, so they are left out here.
"""

from sqlalchemy import Connection, Row, bindparam, select

from starpulse.event_log.machines import machine_refs
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.schema.tables import BOARD_MACHINE, epoch, machine_events

__all__ = ["of_task"]

_C = machine_events.c
_ORDER = (_C.occurred_on, _C.seq)


#: Every event of the task named `task` on a machine but the board's, built once since building it per call cost more than running it.
_OF_TASK = (
    select(
        epoch(_C.occurred_on).label("at"),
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
