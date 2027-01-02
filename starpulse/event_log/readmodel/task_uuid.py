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

from starpulse.event_log.readmodel.queries import is_open
from starpulse.event_log.readmodel.tables import criteria, machine_tasks, task_relations, task_waits, tasks

#: Each written durable table that names a task.
TABLES = (
    "machine_events",
    "session_tasks",
)


def of(key: str | None | ColumnElement) -> ColumnElement[str]:
    """The UUID `key` names, as a value for an insert or a filter: the one its row holds, else the key itself, which is
    the name of a task stored under its key and of a task no row holds; null for a null key."""
    folded = select(tasks.c.uuid).where(tasks.c.id == key).scalar_subquery()
    return func.coalesce(folded, key)


def open_tasks() -> Select:
    """The UUID of each open task (`queries.is_open`), as a subquery to filter by."""
    return select(tasks.c.uuid).where(is_open())


def uuids(db: Connection, keys: Collection[str]) -> dict[str, str]:
    """The UUID of each of `keys` that a Task row holds, by key."""
    return dict(db.execute(select(tasks.c.id, tasks.c.uuid).where(tasks.c.id.in_(keys))).all())


def tokens(db: Connection, keys: Collection[str]) -> dict[str, list[str]]:
    """The keys of `keys` under the UUID `of` gives each, for a reader to ask many tasks of a table in one query."""
    named = uuids(db, keys)
    grouped: dict[str, list[str]] = {}
    for key in keys:
        grouped.setdefault(named.get(key) or key, []).append(key)
    return grouped


def key_of(uuid: ColumnElement) -> ColumnElement[str]:
    """The key the task stored under `uuid` answers to now, as a column to read; `uuid` itself for a task the read model
    does not hold."""
    held = select(tasks.c.id).where(tasks.c.uuid == uuid).scalar_subquery()
    return func.coalesce(held, uuid)


def sizing_of(uuid: ColumnElement) -> ColumnElement[str]:
    """The kind, size and criterion texts of the task stored under `uuid`, as a JSON array to read: what its default
    model and effort are read from; null for a task the read model does not hold."""
    numbered = (criteria.c.task_id == tasks.c.uuid, criteria.c.n.is_not(None))
    texts = select(func.json_group_array(criteria.c.text)).where(*numbered).scalar_subquery()
    sizing = func.json_array(tasks.c.kind, tasks.c.size, func.json(texts))
    return select(sizing).where(tasks.c.uuid == uuid).scalar_subquery()


def stored_sql(key: str) -> str:
    """The SQL of the name `tokens` groups the key the SQL `key` names under, to resolve a key inside a read of many."""
    uuid = f"SELECT {tasks.name}.id FROM {tasks.name} WHERE {tasks.name}.key = {key}"  # `tasks` stores its key as `key` and its UUID as `id`
    return f"coalesce(({uuid}), {key})"


def held(db: Connection, key: str) -> bool:
    """Whether a Task row holds the UUID `key` names: a row written for it is kept by the key to that row."""
    return db.execute(select(tasks.c.uuid).where(tasks.c.uuid == of(key))).first() is not None


@cache
def _renames() -> tuple[Executable, ...]:
    """The statements that rename a task's key to its UUID in each table that names one, built once: building them
    costs more than running them."""
    statements: list[Executable] = []
    for name in (*TABLES, machine_tasks.name):
        rows = table(name, column("task_id"))
        renamed = update(rows).where(rows.c.task_id == bindparam("key")).values(task_id=bindparam("uuid"))
        statements.append(
            renamed.prefix_with("OR IGNORE", dialect="sqlite")
        )  # a row the UUID already holds keeps the key
    statements.append(
        delete(machine_tasks).where(machine_tasks.c.task_id == bindparam("key"))
    )  # its fold row is the UUID's
    statements.append(  # the tasks waiting on it: the new row's foreign key is checked at the commit
        update(task_waits)
        .where(task_waits.c.depends_on_task_id == bindparam("key"))
        .values(depends_on_task_id=bindparam("uuid"))
        .prefix_with("OR IGNORE", dialect="sqlite")
    )
    statements.append(  # the tasks related to it
        update(task_relations)
        .where(task_relations.c.related_task_id == bindparam("key"))
        .values(related_task_id=bindparam("uuid"))
        .prefix_with("OR IGNORE", dialect="sqlite")
    )
    return tuple(statements)


def move(db: Connection, moved: list[dict[str, str]]) -> None:
    """Rename to its `uuid` each row a table holds under a task's `key`, named so before the task gave its UUID."""
    if not moved:
        return
    for statement in _renames():
        db.execute(statement, moved)


@cache
def _adoptions() -> tuple[Executable, ...]:
    statements: list[Executable] = []
    for name, extra in (("machine_events", {}), (machine_tasks.name, {"subject_kind": "task"})):
        adopted = table(name, column("task_id"), column("run"), column("subject_kind"))
        statements.append(
            update(adopted)
            .where(adopted.c.run == bindparam("key"), adopted.c.task_id.is_(None))
            .values(task_id=bindparam("uuid"), run=None, **extra)
            .prefix_with("OR IGNORE", dialect="sqlite")
        )
    return tuple(statements)


def adopt(db: Connection, named: list[dict[str, str]]) -> None:
    """Make a task's own each row that named it, by key or by UUID, as a run while no row held the task: `named` holds a
    `key` and `uuid` for each task whose row is new."""
    if not named:
        return
    both = [*named, *({"key": each["uuid"], "uuid": each["uuid"]} for each in named)]
    for statement in _adoptions():
        db.execute(statement, both)
