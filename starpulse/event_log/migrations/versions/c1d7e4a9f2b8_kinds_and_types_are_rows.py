"""The owner's kinds, each kind's path of phases and the types are rows, seeded with the lists the code held.

A downgrade leaves the tables, which the release before ignores, so an owner's applied lists survive a rollback; the
next upgrade finds them and seeds nothing.

Revision ID: c1d7e4a9f2b8
Revises: b4e8d1c6a9f3
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c1d7e4a9f2b8"
down_revision: str | tuple[str, ...] | None = "b4e8d1c6a9f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BUILT = ("start", "build", "qa", "deliver")
#: Each seeded kind's path; its label, as a seeded type's, is its key.
_SEEDED_KINDS = {
    "mechanical": _BUILT,
    "execute": _BUILT,
    "diagnose": _BUILT,
    "decide": ("start",),
    "spike": ("start",),
    "one-off": ("start",),
    "docs": ("start", "qa", "deliver"),
    "retro": ("start",),
}
_SEEDED_TYPES = ("spike", "story", "bug", "chore", "incident", "check", "retro")


def _list_table(name: str) -> sa.Table:
    return op.create_table(
        name,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), nullable=False, unique=True),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("retired", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
    )


def upgrade() -> None:
    kinds = _list_table("task_kinds")
    types = _list_table("task_types")
    paths = op.create_table(
        "task_kind_paths",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind_id", sa.String(), sa.ForeignKey("task_kinds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("phase", sa.String(), nullable=False),
        sa.UniqueConstraint("kind_id", "position"),
    )
    if op.get_bind().execute(sa.select(sa.func.count()).select_from(kinds)).scalar_one():
        return
    ids = {key: str(uuid.uuid7()) for key in _SEEDED_KINDS}
    op.bulk_insert(
        kinds,
        [
            {"id": ids[key], "key": key, "label": key, "position": at, "version": 1}
            for at, key in enumerate(_SEEDED_KINDS)
        ],
    )
    op.bulk_insert(
        paths,
        [
            {"id": str(uuid.uuid7()), "kind_id": ids[key], "position": at, "phase": phase}
            for key, path in _SEEDED_KINDS.items()
            for at, phase in enumerate(path)
        ],
    )
    op.bulk_insert(
        types,
        [
            {"id": str(uuid.uuid7()), "key": key, "label": key, "position": at, "version": 1}
            for at, key in enumerate(_SEEDED_TYPES)
        ],
    )


def downgrade() -> None:
    """Leave the tables: the release before ignores them."""
