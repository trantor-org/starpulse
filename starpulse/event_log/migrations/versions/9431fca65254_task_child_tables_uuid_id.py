"""Criteria, comments, machine rows, links, stays and traces take a UUID primary key `id`, keep their natural key unique
and name their task by `task_id`; comments now go with their task, as criteria do.

An id this release minted cannot be derived again, so a downgrade of a table holding one keeps its ids in a nullable
column, which the next upgrade reads back."""

import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "9431fca65254"
down_revision: str | None = "b7d41e9a2c56"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Each table's old name for the column naming its task, and its natural key.
_TABLES = {
    "starpulse_task_criteria": ("task_uuid", ("task_id", "kind", "n")),
    "starpulse_task_comments": ("task_uuid", ("task_id", "n")),
    "starpulse_machine_tasks": ("task_uuid", ("machine", "task_id")),
    "starpulse_task_links": ("task", ("task_id", "role", "ref")),
    "starpulse_stays": ("task_uuid", ("task_id", "machine", "entered_at")),
    "starpulse_traces": ("task_uuid", ("harness", "session", "task_id", "skill", "started_at")),
}
#: The tables whose rows live no longer than their task, so `task_id` is a foreign key to it.
_CHILDREN = ("starpulse_task_criteria", "starpulse_task_comments")
_INDEXES = "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :table AND sql IS NOT NULL"
#: What ends an index name that spells the column naming the task, before and after.
_SUFFIXES = ("_task_uuid ON", "_task_id ON")


def _derived(*key: object) -> str:
    """The UUIDv5 of a table name and a row's old primary key, formatted here: SQL's `||` rounds a REAL."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, ":".join(map(str, key))))


@contextmanager
def _rewrite() -> Generator[None]:
    """`starpulse_uuid5` in SQL, and a 256 MiB page cache: on the default one the random ids thrash their indexes."""
    bind = op.get_bind()
    sqlite: Any = bind.connection.dbapi_connection
    sqlite.create_function("starpulse_uuid5", -1, _derived, deterministic=True)
    cache = bind.exec_driver_sql("PRAGMA cache_size").scalar_one()
    bind.exec_driver_sql("PRAGMA cache_size = -262144")
    try:
        yield
    finally:
        bind.exec_driver_sql(f"PRAGMA cache_size = {int(cache)}")


def _gone_with_its_task(table: str) -> sa.ForeignKeyConstraint:
    # A Task that takes its UUID late moves its comments before its new row is written, so theirs waits for the commit.
    deferred: dict[str, Any] = (
        {"deferrable": True, "initially": "DEFERRED"} if table == "starpulse_task_comments" else {}
    )
    return sa.ForeignKeyConstraint(["task_id"], ["starpulse_tasks.id"], ondelete="CASCADE", **deferred)


def _rebuild(
    table: str, identity: str | None, renamed: tuple[str, str], *constraints: sa.Constraint, optional: bool = False
) -> None:
    """Rebuild `table` with an `id` column filled by the SQL `identity`, if any, ahead of every other column, keeping
    its indexes, whose names take the `renamed` ending."""
    bind = op.get_bind()
    held = sa.Table(table, sa.MetaData(), autoload_with=bind, resolve_fks=False)
    kept = [column for column in held.columns if column.name != "id"]
    indexes = bind.execute(sa.text(_INDEXES), {"table": table}).all()
    for name, _ in indexes:
        op.drop_index(name, table_name=table)  # an index name outlives a table rename
    op.rename_table(table, f"{table}_old")
    added = {"id": identity} if identity else {}
    columns = [sa.Column(name, sa.String(), nullable=optional) for name in added]
    for column in kept:
        default = getattr(column.server_default, "arg", None)
        columns.append(sa.Column(column.name, column.type, nullable=column.nullable, server_default=default))
    op.create_table(table, *columns, *constraints)
    names = [column.name for column in kept]
    into = ", ".join(f'"{name}"' for name in (*added, *names))
    values = ", ".join([*added.values(), *(f'"{name}"' for name in names)])
    op.execute(f"INSERT INTO {table} ({into}) SELECT {values} FROM {table}_old")  # noqa: S608
    op.drop_table(f"{table}_old")
    for _, sql in indexes:
        op.execute(sql.replace(*renamed))


def _derivation(table: str, key: tuple[str, ...]) -> str:
    columns = ", ".join(f'"{name}"' for name in key)
    return f"starpulse_uuid5('{table}', {columns})"


def upgrade() -> None:
    with _rewrite():
        for table, (old, key) in _TABLES.items():
            found = sa.inspect(op.get_bind())
            # A store stamped back to an earlier revision runs this again on tables it already rebuilt.
            if found.get_pk_constraint(table)["constrained_columns"] == ["id"]:
                continue
            kept = "id" in {column["name"] for column in found.get_columns(table)}  # ids a downgrade kept
            op.alter_column(table, old, new_column_name="task_id")
            derived = _derivation(table, key)
            _rebuild(
                table,
                f"coalesce(id, {derived})" if kept else derived,
                _SUFFIXES,
                sa.PrimaryKeyConstraint("id"),
                sa.UniqueConstraint(*key),
                *([_gone_with_its_task(table)] if table in _CHILDREN else []),
            )


def downgrade() -> None:
    with _rewrite():
        for table, (old, key) in _TABLES.items():
            differs = f"SELECT EXISTS (SELECT 1 FROM {table} WHERE id != {_derivation(table, key)})"  # noqa: S608
            minted = op.get_bind().exec_driver_sql(differs).scalar_one()
            # Only criteria declared the foreign key before.
            constraints = [_gone_with_its_task(table)] if table == "starpulse_task_criteria" else []
            identity = "id" if minted else None
            _rebuild(table, identity, _SUFFIXES[::-1], sa.PrimaryKeyConstraint(*key), *constraints, optional=True)
            op.alter_column(table, "task_id", new_column_name=old)
