"""The scheduler's run ledger and the learned steps take a UUID primary key `id`: the integer position `id` becomes `seq`,
kept unique, and a run names its task by `task_id`.

A stored row's id is the UUIDv5 of its table name and old integer id. An id this release minted cannot be derived
again, so a downgrade of a table holding one keeps its ids in a nullable column, which the next upgrade reads back."""

import re
import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "6f1c9e2a7d34"
down_revision: str | None = "3a9e5c71d4b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: The table that named its task `task_uuid`.
_TASKED = "scheduler_runs"
_TABLES = (_TASKED, "learned_steps")
_INDEXES = "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :table AND sql IS NOT NULL"


def _derived(table: str, position: int) -> str:
    """The UUIDv5 of a table name and a row's old integer id, formatted here: SQL's `||` rounds a REAL."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{table}:{position}"))


@contextmanager
def _rewrite() -> Generator[None]:
    """`starpulse_uuid5` in SQL, and a 256 MiB page cache: on the default one the random ids thrash their indexes."""
    bind = op.get_bind()
    sqlite: Any = bind.connection.dbapi_connection
    sqlite.create_function("starpulse_uuid5", 2, _derived, deterministic=True)
    cache = bind.exec_driver_sql("PRAGMA cache_size").scalar_one()
    bind.exec_driver_sql("PRAGMA cache_size = -262144")
    try:
        yield
    finally:
        bind.exec_driver_sql(f"PRAGMA cache_size = {int(cache)}")


def _rebuild(
    table: str,
    added: dict[str, tuple[sa.Column, str]],
    dropped: set[str],
    renamed: tuple[str, str],
    position: tuple[str, str],
    *constraints: sa.Constraint,
) -> None:
    """Rebuild `table` as the `added` columns (each with the SQL filling it from the old row) ahead of every old column
    not in `dropped`, whose `renamed` and `position` names its indexes take."""
    bind = op.get_bind()
    held = sa.Table(table, sa.MetaData(), autoload_with=bind, resolve_fks=False)
    kept = [column for column in held.columns if column.name not in dropped]
    indexes = bind.execute(sa.text(_INDEXES), {"table": table}).all()
    for name, _ in indexes:
        op.drop_index(name, table_name=table)  # an index name outlives a table rename
    op.rename_table(table, f"{table}_old")
    columns = [column for column, _ in added.values()]
    names = list(added)
    values = [value for _, value in added.values()]
    for column in kept:
        new = column.name.replace(*renamed)
        default = getattr(column.server_default, "arg", None)
        columns.append(sa.Column(new, column.type, nullable=column.nullable, server_default=default))
        names.append(new)
        values.append(f'old."{column.name}"')
    op.create_table(table, *columns, *constraints, sqlite_autoincrement=any(c.autoincrement is True for c in columns))
    quoted = ", ".join(f'"{name}"' for name in names)
    op.execute(f"INSERT INTO {table} ({quoted}) SELECT {', '.join(values)} FROM {table}_old AS old")  # noqa: S608
    op.drop_table(f"{table}_old")
    for _, sql in indexes:
        op.execute(re.sub(rf"\b{position[0]}\b", position[1], sql.replace(*renamed)))


def _uniques(table: str, *, leaving: set[str]) -> list[sa.UniqueConstraint]:
    """The unique constraints `table` holds on columns that stay."""
    found = sa.inspect(op.get_bind()).get_unique_constraints(table)
    return [
        sa.UniqueConstraint(*each["column_names"], name=each["name"])
        for each in found
        if not leaving.intersection(each["column_names"])
    ]


def upgrade() -> None:
    with _rewrite():
        for table in _TABLES:
            bind = op.get_bind()
            held = {column["name"] for column in sa.inspect(bind).get_columns(table)}
            # A store stamped back to an earlier revision runs this again on tables it already rebuilt.
            if "seq" in held and sa.inspect(bind).get_pk_constraint(table)["constrained_columns"] == ["id"]:
                continue
            value = f"starpulse_uuid5('{table}', old.\"id\")"
            if "uuid" in held:  # ids a downgrade kept
                value = f'coalesce(old."uuid", {value})'
            _rebuild(
                table,
                {
                    "id": (sa.Column("id", sa.String(), nullable=False), value),
                    "seq": (sa.Column("seq", sa.Integer(), nullable=False), 'old."id"'),
                },
                {"id", "uuid"},
                ("task_uuid", "task_id") if table == _TASKED else ("", ""),
                ("id", "seq"),
                sa.PrimaryKeyConstraint("id"),
                *_uniques(table, leaving=set()),
                sa.UniqueConstraint("seq"),
            )


def downgrade() -> None:
    with _rewrite():
        # Read before any rebuild: each table's ids are checked against what its old integer derives.
        minted = {
            table: bool(
                op.get_bind()
                .exec_driver_sql(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE id != starpulse_uuid5('{table}', seq))")  # noqa: S608
                .scalar()
            )
            for table in _TABLES
        }
        for table in _TABLES:
            added = {"id": (sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True), 'old."seq"')}
            if minted[table]:
                added["uuid"] = (sa.Column("uuid", sa.String(), nullable=True), 'old."id"')
            _rebuild(
                table,
                added,
                {"id", "seq"},
                ("task_id", "task_uuid") if table == _TASKED else ("", ""),
                ("seq", "id"),
                *_uniques(table, leaving={"seq"}),
            )
