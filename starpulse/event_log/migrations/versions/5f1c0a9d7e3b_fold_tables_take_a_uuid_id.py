"""The fold tables take a UUID primary key `id` and keep their natural key unique.

Every row is copied with an id derived from its old key. The task sessions and task phase spend refold under their new
definition's stamp, but a downgrade must restore their rows, so the revision copies them too.

An id this release minted cannot be derived again, so a downgrade keeps the `id` column of a table holding one,
nullable for the rows the release before writes, and the next upgrade derives an id for each of those."""

import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "5f1c0a9d7e3b"
down_revision: str | None = "d5e8a3b71f04"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Each table's old primary key, which its natural key stays as, and the name of that key's old constraint.
_KEYS: dict[str, tuple[tuple[str, ...], str | None]] = {
    "daily_report": (("machine", "day", "from_state", "to_state"), "pk_starpulse_daily_report"),
    "signal_folds": (("view", "harness", "session"), None),
    "signal_fold_parts": (("view", "harness", "session", "part"), None),
    "snapshot_deltas": (("seq",), None),
    "task_sessions": (("task", "harness", "session"), None),
    "task_phase_spend": (("task", "phase"), None),
}
_INDEXES = "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :table AND sql IS NOT NULL"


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


def _rebuild(table: str, identity: str | None, *constraints: sa.Constraint) -> None:
    """Rebuild `table` with an `id` column filled by the SQL `identity`, if any, ahead of every other column, and keep
    its indexes."""
    bind = op.get_bind()
    held = sa.Table(table, sa.MetaData(), autoload_with=bind, resolve_fks=False)
    kept = [column for column in held.columns if column.name != "id"]
    indexes = bind.execute(sa.text(_INDEXES), {"table": table}).all()
    for name, _ in indexes:
        op.drop_index(name, table_name=table)  # an index name outlives a table rename
    op.rename_table(table, f"{table}_old")
    columns = [sa.Column("id", sa.String(), nullable=identity == "id")] if identity else []  # a kept id is nullable
    for column in kept:
        default = getattr(column.server_default, "arg", None)
        columns.append(sa.Column(column.name, column.type, nullable=column.nullable, server_default=default))
    op.create_table(table, *columns, *constraints)
    names = [f'"{column.name}"' for column in kept]
    into = ", ".join([*(['"id"'] if identity else []), *names])
    values = ", ".join([*([identity] if identity else []), *names])
    op.execute(f"INSERT INTO {table} ({into}) SELECT {values} FROM {table}_old")  # noqa: S608
    op.drop_table(f"{table}_old")
    for _, sql in indexes:
        op.execute(sql)


def _derivation(table: str, key: tuple[str, ...]) -> str:
    return f"starpulse_uuid5('{table}', {', '.join(f'"{name}"' for name in key)})"


def upgrade() -> None:
    with _rewrite():
        for table, (key, _) in _KEYS.items():
            found = sa.inspect(op.get_bind())
            if found.get_pk_constraint(table)["constrained_columns"] == ["id"]:
                continue  # a store stamped back to an earlier revision runs this again on tables it already rebuilt
            kept = "id" in {column["name"] for column in found.get_columns(table)}  # ids a downgrade kept
            _rebuild(
                table,
                f"coalesce(id, {_derivation(table, key)})" if kept else _derivation(table, key),
                sa.PrimaryKeyConstraint("id"),
                sa.UniqueConstraint(*key),
            )


def downgrade() -> None:
    with _rewrite():
        for table, (key, name) in _KEYS.items():
            differs = f"SELECT EXISTS (SELECT 1 FROM {table} WHERE id != {_derivation(table, key)})"  # noqa: S608
            minted = op.get_bind().exec_driver_sql(differs).scalar_one()
            _rebuild(table, "id" if minted else None, sa.PrimaryKeyConstraint(*key, name=name))
