"""Settings, leases, worker state and the machine and policy versions take a UUID primary key `id`, with each natural key
kept unique; the active pointers name their version by that id, and the active policy's old integer id becomes `slot`."""

import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "8b26433ee2d7"
down_revision: str | None = "0119"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Each table that only changes its primary key, with its columns; the first is the natural key.
_KEYED = {
    "starpulse_settings": {"key": sa.String, "value": sa.JSON, "updated_at": sa.Float},
    "starpulse_leases": {"name": sa.String, "holder": sa.Integer, "taken_at": sa.Float},
    "starpulse_worker_state": {"name": sa.String, "state": sa.JSON, "version": sa.Integer, "updated_at": sa.Float},
    "starpulse_machine_versions": {
        "hash": sa.String,
        "machine": sa.String,
        "document": sa.JSON,
        "created_at": sa.Float,
    },
    "starpulse_policy_versions": {"hash": sa.String, "document": sa.JSON, "created_at": sa.Float},
}
#: Each active pointer: its version table, the column naming the version, its natural key before and after, that key's
#: type, and the column a downgrade keeps an underivable id in.
_ACTIVE = {
    "starpulse_machine_active": (
        "starpulse_machine_versions", "machine_version_id", "machine", "machine", sa.String, "id"
    ),
    "starpulse_policy_active": ("starpulse_policy_versions", "policy_version_id", "id", "slot", sa.Integer, "uuid"),
}  # fmt: skip


def _derived(table: str, key: object) -> str:
    """The id a row written without one takes: the UUIDv5 of the table name and its old primary key."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{table}:{key}"))


def _column(name: str, kind: type, *args: sa.ForeignKey, **kwargs: Any) -> sa.Column:
    kwargs.setdefault("nullable", False)
    return sa.Column(name, kind(), *args, **kwargs)


def _read(table: str) -> list[dict]:
    """The stored values as the driver holds them, so a JSON document is written back byte for byte."""
    return [dict(row) for row in op.get_bind().execute(sa.text(f"SELECT * FROM {table}")).mappings()]


def _replace(table: str, rows: list[dict], *columns: sa.Column) -> None:
    op.drop_table(table)
    op.create_table(table, *columns)
    if rows:
        names, values = ", ".join(f'"{name}"' for name in rows[0]), ", ".join(f":{name}" for name in rows[0])
        op.get_bind().execute(sa.text(f"INSERT INTO {table} ({names}) VALUES ({values})"), rows)


def _versions(table: str, key: str, value: str) -> dict[str, str]:
    return dict(op.get_bind().execute(sa.text(f"SELECT {key}, {value} FROM {table}")).tuples().all())


def upgrade() -> None:
    for table, columns in _KEYED.items():
        natural, *rest = columns
        rows = _read(table)
        for row in rows:
            row["id"] = row.get("id") or _derived(table, row[natural])
        _replace(
            table,
            rows,
            _column("id", sa.String, primary_key=True),
            _column(natural, columns[natural], unique=True),
            *(_column(name, columns[name]) for name in rest),
        )
    for table, (versions, reference, old, new, kind, kept) in _ACTIVE.items():
        ids = _versions(versions, "hash", "id")
        rows = [
            {
                "id": row.get(kept) or _derived(table, row[old]),
                new: row[old],
                reference: ids.get(row["hash"], row["hash"]),
                "activated_at": row["activated_at"],
            }
            for row in _read(table)
        ]
        _replace(
            table,
            rows,
            _column("id", sa.String, primary_key=True),
            _column(new, kind, unique=True),
            _column(reference, sa.String, sa.ForeignKey(f"{versions}.id")),
            _column("activated_at", sa.Float),
        )


def downgrade() -> None:
    """An id this release minted cannot be derived again, so a table holding one keeps its ids in a nullable column."""
    for table, (versions, reference, old, new, kind, kept) in _ACTIVE.items():
        hashes = _versions(versions, "id", "hash")
        held = _read(table)
        minted = any(row["id"] != _derived(table, row[new]) for row in held)
        rows = [
            {old: row[new], "hash": hashes.get(row[reference], row[reference]), "activated_at": row["activated_at"]}
            | ({kept: row["id"]} if minted else {})
            for row in held
        ]
        _replace(
            table,
            rows,
            _column(old, kind, primary_key=True, autoincrement=False),
            _column("hash", sa.String, sa.ForeignKey(f"{versions}.hash")),
            _column("activated_at", sa.Float),
            *([_column(kept, sa.String, nullable=True)] if minted else []),
        )
    for table, columns in _KEYED.items():
        natural, *rest = columns
        rows = _read(table)
        minted = any(row["id"] != _derived(table, row[natural]) for row in rows)
        if not minted:
            for row in rows:
                del row["id"]
        _replace(
            table,
            rows,
            _column(natural, columns[natural], primary_key=True),
            *(_column(name, columns[name]) for name in rest),
            *([_column("id", sa.String, nullable=True)] if minted else []),
        )
