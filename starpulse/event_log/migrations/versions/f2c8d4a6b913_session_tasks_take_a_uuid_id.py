"""`session_tasks` takes a UUID primary key `id`, keeps its session unique, and names its task by `task_id`, its UUID.

A row's `id` is the UUIDv5 of `session_tasks:`, its harness and its session. A task the `tasks` table holds by the key a
row names is stored under its UUID; one it does not hold, such as a task already deleted, keeps what the row held. A
downgrade writes each task's key back where `tasks` holds the UUID. An id this release minted cannot be derived again, so a
downgrade of a table holding one keeps its ids in a nullable column `uuid`, which the next upgrade reads back.

Revision ID: f2c8d4a6b913
Revises: e6b3a9d1c752
"""

import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "f2c8d4a6b913"
down_revision: str | tuple[str, ...] | None = "e6b3a9d1c752"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_KEPT = ("harness", "session", "at", "profile", "dispatch_name", "replaces", "rebind", "dispatched_at")


def _derived(harness: str, session: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"session_tasks:{harness}:{session}"))


def _rebuild(upgraded: bool) -> None:
    """Rebuild the table in the shape `upgraded` names, from the other, and recreate its index."""
    old, new = ("task", "task_id") if upgraded else ("task_id", "task")
    bind = op.get_bind()
    held = {column["name"] for column in sa.inspect(bind).get_columns("session_tasks")}
    minted = (
        not upgraded
        and bind.exec_driver_sql(
            "SELECT EXISTS (SELECT 1 FROM session_tasks WHERE id != starpulse_uuid5(harness, session))"
        ).scalar_one()
    )
    op.drop_index(f"ix_session_tasks_{old}", table_name="session_tasks")
    op.rename_table("session_tasks", "session_tasks_old")
    op.create_table(
        "session_tasks",
        *([sa.Column("id", sa.String(), nullable=False)] if upgraded else []),
        sa.Column("harness", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column(new, sa.String(), nullable=False),
        sa.Column("at", sa.Float()),
        sa.Column("profile", sa.String()),
        sa.Column("dispatch_name", sa.String()),
        sa.Column("replaces", sa.String()),
        sa.Column("rebind", sa.Boolean()),
        sa.Column("dispatched_at", sa.Float()),
        *([sa.Column("uuid", sa.String())] if minted else []),
        *([sa.PrimaryKeyConstraint("id"), sa.UniqueConstraint("harness", "session")] if upgraded else []),
        *([] if upgraded else [sa.PrimaryKeyConstraint("harness", "session")]),
    )
    task = (
        "coalesce((SELECT id FROM tasks WHERE tasks.key = old.task), old.task)"
        if upgraded
        else "coalesce((SELECT key FROM tasks WHERE tasks.id = old.task_id), old.task_id)"
    )
    key = "starpulse_uuid5(old.harness, old.session)"
    ids = f"{'coalesce(old.uuid, ' + key + ')' if 'uuid' in held else key}, " if upgraded else ""
    names = (*(["id"] if upgraded else []), new, *_KEPT, *(["uuid"] if minted else []))
    values = (*(f"old.{name}" for name in _KEPT), *(["old.id"] if minted else []))
    op.execute(
        f"INSERT INTO session_tasks ({', '.join(names)}) "  # noqa: S608
        f"SELECT {ids}{task}, {', '.join(values)} FROM session_tasks_old AS old"
    )
    op.drop_table("session_tasks_old")
    op.create_index(f"ix_session_tasks_{new}", "session_tasks", [new, "dispatched_at"])


def _with_derived(upgraded: bool) -> None:
    sqlite: Any = op.get_bind().connection.dbapi_connection
    sqlite.create_function("starpulse_uuid5", 2, _derived, deterministic=True)
    _rebuild(upgraded)


def upgrade() -> None:
    # A store stamped back to an earlier revision runs this again on a table it already rebuilt.
    if sa.inspect(op.get_bind()).get_pk_constraint("session_tasks")["constrained_columns"] != ["id"]:
        _with_derived(upgraded=True)


def downgrade() -> None:
    _with_derived(upgraded=False)
