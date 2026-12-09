"""A task's stored UUID, what each table that names a task holds: a writer resolves it from the key it is given, and a
reader shows the key the task answers to now."""

from collections.abc import Collection
from functools import cache

from sqlalchemy import (
    ColumnElement,
    Connection,
    Executable,
    Select,
    bindparam,
    column,
    delete,
    func,
    select,
    table,
    update,
)

from starpulse.event_log.readmodel.tables import board_keys, machine_tasks, tasks
from starpulse.event_log.store import keyed_sql, stream_keyed, streams_keyed
from starpulse.event_log.tables import point_spend, scheduler_runs, stays, traces

#: Each written durable table that names a task.
TABLES = (
    "machine_events",
    "latest_events",
    "lane_changes",
    "scheduler_runs",
    "stays",
    "point_spend",
    "traces",
    "trajectory_tasks",
)
#: Those whose column naming the task is `task_id`; the rest still call it `task_uuid`.
_BY_ID = (stays.name, point_spend.name, traces.name, machine_tasks.name, scheduler_runs.name)


def _uuid_tokens(*columns: ColumnElement) -> Select:
    """`columns` of each Task joined to the row naming its stamped UUID."""
    return (
        select(*columns)
        .select_from(board_keys.join(tasks, tasks.c.uuid == board_keys.c.task_id))
        .where(board_keys.c.kind == "uuid")
    )


def of(key: str | None | ColumnElement) -> ColumnElement[str]:
    """The UUID `key` names, as a value for an insert or a filter: the one the read model gives it, else the one its
    stream's `TaskKeyed` Event carries before the read model folds it, else the key itself, which is the name of a stream
    stored under its key and of a task no stream holds; null for a null key."""
    folded = _uuid_tokens(board_keys.c.token).where(tasks.c.id == key).scalar_subquery()
    return func.coalesce(folded, stream_keyed(key), key)


def tokens(db: Connection, keys: Collection[str]) -> dict[str, list[str]]:
    """The keys of `keys` under the UUID `of` gives each, for a reader to ask many tasks of a table in one query."""
    named = dict(db.execute(_uuid_tokens(tasks.c.id, board_keys.c.token).where(tasks.c.id.in_(keys))).all())
    streams = streams_keyed(db, [key for key in keys if key not in named])
    grouped: dict[str, list[str]] = {}
    for key in keys:
        grouped.setdefault(named.get(key) or streams.get(key) or key, []).append(key)
    return grouped


def key_of(uuid: ColumnElement) -> ColumnElement[str]:
    """The key the task stored under `uuid` answers to now, as a column to read; `uuid` itself for a task the read model
    does not hold."""
    held = select(tasks.c.id).where(tasks.c.uuid == uuid).scalar_subquery()
    stamped = _uuid_tokens(tasks.c.id).where(board_keys.c.token == uuid).scalar_subquery()
    return func.coalesce(held, stamped, uuid)


def stored_sql(key: str) -> str:
    """The SQL of the name `tokens` groups the key the SQL `key` names under, to resolve a key inside a read of many."""
    held, named = board_keys.name, tasks.name  # `tasks` stores its key as `key` and its UUID as `id`
    joined = f"{named} CROSS JOIN {held} ON {held}.task_id = {named}.id"  # the key seeks first, then its names
    uuid = f"SELECT {held}.token FROM {joined} WHERE {named}.key = {key} AND {held}.kind = 'uuid'"
    return f"coalesce(({uuid}), ({keyed_sql(key)}), {key})"


@cache
def _renames() -> tuple[Executable, ...]:
    """The statements that rename a task's key to its UUID in each table that names one, built once: building them
    costs more than running them."""
    statements: list[Executable] = []
    for name in (*TABLES, machine_tasks.name):
        held = "task_id" if name in _BY_ID else "task_uuid"
        rows = table(name, column(held))
        renamed = update(rows).where(rows.c[held] == bindparam("key")).values({held: bindparam("uuid")})
        statements.append(
            renamed.prefix_with("OR IGNORE", dialect="sqlite")
        )  # a row the UUID already holds keeps the key
    statements.append(
        delete(machine_tasks).where(machine_tasks.c.task_id == bindparam("key"))
    )  # its fold row is the UUID's
    return tuple(statements)


def move(db: Connection, moved: list[dict[str, str]]) -> None:
    """Rename to its `uuid` each row a table holds under a task's `key`, named so before the task gave its UUID."""
    if not moved:
        return
    for statement in _renames():
        db.execute(statement, moved)
