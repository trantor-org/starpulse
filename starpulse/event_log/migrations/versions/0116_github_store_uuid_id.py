"""The GitHub inbox, its state, the reconcile cursors and the pull request store take a UUID primary key `id`: the
inbox's integer position becomes `seq`, and a state row names its delivery by `github_inbox_id`.

A downgrade keeps, in nullable columns, an id the next upgrade could not derive again: one the release wrote."""

import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0116"
down_revision: str | None = "0115"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Each table's natural key, the inbox first: a state row reads its delivery's new id.
_KEYS = {
    "github_inbox": ("delivery_id",),
    "github_inbox_state": ("delivery_id", "consumer"),
    "github_reconcile_state": ("name",),
    "starpulse_pull_requests": ("repo", "number"),
}
#: A state row's `github_inbox_id`, read from the delivery it names.
_INBOX_ID = "(SELECT id FROM github_inbox WHERE github_inbox.delivery_id = {row}.delivery_id)"


def _derived(token: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, token))


@contextmanager
def _rewrite() -> Generator[None]:
    """`starpulse_uuid5` in SQL, and a 256 MiB page cache: on the default one the random ids thrash their indexes,
    which took the upgrade of a 6.9 GB store past a minute."""
    bind = op.get_bind()
    sqlite: Any = bind.connection.dbapi_connection
    sqlite.create_function("starpulse_uuid5", 1, _derived, deterministic=True)
    cache = bind.exec_driver_sql("PRAGMA cache_size").scalar_one()
    bind.exec_driver_sql("PRAGMA cache_size = -262144")
    try:
        yield
    finally:
        bind.exec_driver_sql(f"PRAGMA cache_size = {int(cache)}")


def _id(table: str, row: str, key: tuple[str, ...]) -> str:
    """The SQL of the id derived for the `row` of `table` that `key` names."""
    token = " || ':' || ".join(f'{row}."{column}"' for column in key)
    return f"starpulse_uuid5('{table}:' || {token})"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _rebuild(
    table: str, columns: dict[str, tuple[sa.Column, str]], drop: set[str], *constraints: sa.Constraint
) -> None:
    """Rebuild `table` as `columns` (each new column with the SQL that fills it from the old row, `old`) ahead of every
    old column not in `drop`, keeping its indexes."""
    held = sa.Table(table, sa.MetaData(), autoload_with=op.get_bind())
    kept = [column for column in held.columns if column.name not in drop]
    indexes = [(str(index.name), [column.name for column in index.columns]) for index in held.indexes]
    for name, _ in indexes:
        op.drop_index(name, table_name=table)  # an index name outlives a table rename
    op.rename_table(table, f"{table}_old")
    op.create_table(
        table,
        *(column for column, _ in columns.values()),
        *(sa.Column(column.name, column.type, nullable=column.nullable) for column in kept),
        *constraints,
    )
    names = [*columns, *(column.name for column in kept)]
    values = [*(value for _, value in columns.values()), *(f'old."{column.name}"' for column in kept)]
    quoted = ", ".join(f'"{name}"' for name in names)
    op.execute(f"INSERT INTO {table} ({quoted}) SELECT {', '.join(values)} FROM {table}_old AS old")  # noqa: S608
    op.drop_table(f"{table}_old")
    for name, on in indexes:
        op.create_index(name, table, on)


def upgrade() -> None:
    with _rewrite():
        for table, key in _KEYS.items():
            inbox = table == "github_inbox"
            held = _columns(table)
            primary = sa.inspect(op.get_bind()).get_pk_constraint(table)["constrained_columns"]
            # A store stamped back to an earlier revision runs this again on tables it already rebuilt.
            if "seq" in held if inbox else primary == ["id"]:
                continue
            kept = "uuid" if inbox else "id"  # the inbox's `id` is its position until here
            value = _id(table, "old", ("id",) if inbox else key)
            if kept in held:
                value = f'coalesce(old."{kept}", {value})'
            columns = {"id": (sa.Column("id", sa.String(), nullable=False), value)}
            unique = [sa.UniqueConstraint(*key)]
            if inbox:
                columns["seq"] = (sa.Column("seq", sa.Integer(), nullable=False), "old.id")
                unique.append(sa.UniqueConstraint("seq"))
            if table == "github_inbox_state":
                named = _INBOX_ID.format(row="old")
                if "github_inbox_id" in held:
                    named = f"coalesce(old.github_inbox_id, {named})"
                columns["github_inbox_id"] = (sa.Column("github_inbox_id", sa.String(), nullable=True), named)
            _rebuild(table, columns, {"id", kept, "github_inbox_id"}, sa.PrimaryKeyConstraint("id"), *unique)


def downgrade() -> None:
    with _rewrite():
        # Read before any rebuild: a state row's `github_inbox_id` is checked against the inbox's ids.
        written = {}
        for table, key in _KEYS.items():
            differs = f"id != {_id(table, table, ('seq',) if table == 'github_inbox' else key)}"
            if table == "github_inbox_state":
                differs += f" OR github_inbox_id IS NOT {_INBOX_ID.format(row=table)}"
            found = op.get_bind().exec_driver_sql(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE {differs})")  # noqa: S608
            written[table] = bool(found.scalar())
        for table, key in _KEYS.items():
            names = ("id", "github_inbox_id") if table == "github_inbox_state" else ("id",)
            columns: dict[str, tuple[sa.Column, str]] = {}
            if table == "github_inbox":
                columns["id"] = (sa.Column("id", sa.Integer(), nullable=False), "old.seq")
                if written[table]:
                    columns["uuid"] = (sa.Column("uuid", sa.String(), nullable=True), "old.id")
                constraints = (sa.PrimaryKeyConstraint("id"), sa.UniqueConstraint(*key))
            else:
                if written[table]:
                    columns = {name: (sa.Column(name, sa.String(), nullable=True), f"old.{name}") for name in names}
                constraints = (sa.PrimaryKeyConstraint(*key),)
            _rebuild(table, columns, {"id", "seq", "github_inbox_id"}, *constraints)
