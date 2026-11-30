"""A task's stored UUID, the one name each table that names a task gives it: a writer resolves it from the key it is
given, and a reader shows the key the task answers to now."""

from sqlalchemy import ColumnElement, Connection, bindparam, column, delete, func, select, table, update

from starpulse.event_log.readmodel.tables import board_keys, machine_tasks, tasks
from starpulse.event_log.store import stream_keyed

#: Each durable table that names a task; the read model's `machine_tasks` and `task_criteria` name it the same way.
TABLES = (
    "starpulse_machine_events",
    "starpulse_lane_changes",
    "starpulse_task_verdicts",
    "starpulse_scheduler_runs",
    "starpulse_stays",
    "starpulse_traces",
)


def of(key: str | None | ColumnElement) -> ColumnElement[str]:
    """The UUID `key` names, as a value for an insert or a filter: the one the read model gives it, else the one its
    stream's `TaskKeyed` Event carries before the read model folds it, else the key itself, which is the name of a stream
    stored under its key and of a task no stream holds; null for a null key."""
    folded = select(board_keys.c.token).where(board_keys.c.task_id == key, board_keys.c.kind == "uuid").scalar_subquery()
    return func.coalesce(folded, stream_keyed(key), key)


def key_of(uuid: ColumnElement) -> ColumnElement[str]:
    """The key the task stored under `uuid` answers to now, as a column to read; `uuid` itself for a task the read model
    does not hold."""
    held = select(tasks.c.id).where(tasks.c.uuid == uuid).scalar_subquery()
    stamped = select(board_keys.c.task_id).where(board_keys.c.token == uuid, board_keys.c.kind == "uuid").scalar_subquery()
    return func.coalesce(held, stamped, uuid)


def move(db: Connection, moved: list[dict[str, str]]) -> None:
    """Rename to its `uuid` each row a table holds under a task's `key`, named so before the task gave its UUID."""
    if not moved:
        return
    for name in (*TABLES, machine_tasks.name):
        rows = table(name, column("task_uuid"))
        renamed = update(rows).where(rows.c.task_uuid == bindparam("key")).values(task_uuid=bindparam("uuid"))
        db.execute(renamed.prefix_with("OR IGNORE", dialect="sqlite"), moved)  # a row the UUID already holds keeps the key
    db.execute(delete(machine_tasks).where(machine_tasks.c.task_uuid == bindparam("key")), moved)  # its fold row is the UUID's
