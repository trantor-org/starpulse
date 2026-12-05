"""Tasks, retired tasks and board keys take a UUID primary key `id`: each task key moves to `key`, and a board key
names its task by that UUID.

Revision ID: c3b20a2478a5
Revises: 782dc198010a
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3b20a2478a5"
down_revision: str | None = "782dc198010a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_KEYS, _INDEX = "starpulse_board_keys", "ix_starpulse_board_keys_task"
#: Each renamed column, in an order that frees `id` before `uuid` takes it.
_RENAMED = (
    ("starpulse_tasks", "id", "key"),
    ("starpulse_tasks", "uuid", "id"),
    ("starpulse_retired_tasks", "task", "key"),
    ("starpulse_retired_tasks", "uuid", "id"),
)


def _derived(token: str) -> str:
    """The id a board key written without one takes: the UUIDv5 of the table name and its old primary key."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{_KEYS}:{token}"))


def _held() -> list[dict]:
    return [dict(row) for row in op.get_bind().execute(sa.text(f"SELECT * FROM {_KEYS}")).mappings()]


def _rekey(rows: list[dict], *columns: sa.Column) -> None:
    op.drop_table(_KEYS)
    table = op.create_table(_KEYS, *columns)
    op.create_index(_INDEX, _KEYS, ["task_id"])
    if rows:
        op.bulk_insert(table, rows)


def _name(held: str, wanted: str) -> None:
    """Take each `task_id` from the task's `held` column to its `wanted` one; one naming no task keeps it."""
    named = f'SELECT "{wanted}" FROM starpulse_tasks WHERE "{held}" = {_KEYS}.task_id'
    op.execute(f"UPDATE {_KEYS} SET task_id = coalesce(({named}), task_id)")


def _columns(*, keyed: bool, ids: bool) -> list[sa.Column]:
    columns = [
        sa.Column("token", sa.String(), nullable=False, primary_key=not keyed, unique=keyed),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
    ]
    if ids:
        columns.insert(0, sa.Column("id", sa.String(), nullable=not keyed, primary_key=keyed))
    return columns


def upgrade() -> None:
    _name("id", "uuid")  # before the tasks columns are renamed
    rows = _held()
    for table, old, new in _RENAMED:
        op.alter_column(table, old, new_column_name=new)
    _rekey([row | {"id": row.get("id") or _derived(row["token"])} for row in rows], *_columns(keyed=True, ids=True))


def downgrade() -> None:
    for table, old, new in reversed(_RENAMED):
        op.alter_column(table, new, new_column_name=old)
    _name("uuid", "id")
    rows = _held()
    # An id the release minted cannot be derived again, so it stays in a column the release before never reads.
    minted = any(row["id"] != _derived(row["token"]) for row in rows)
    kept = rows if minted else [{name: value for name, value in row.items() if name != "id"} for row in rows]
    _rekey(kept, *_columns(keyed=False, ids=minted))
