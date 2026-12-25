"""Roles are rows the owner applies: the `roles` table, seeded with the six the engine held.

`machine_states` loses `ck_machine_states_role`, since a state now holds any role on the list. A downgrade clears a
role outside the six and the flags, and keeps the list.

Revision ID: b4e8d1c6a9f3
Revises: a7c3e9f1b5d2
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import sqlite

revision: str = "b4e8d1c6a9f3"
down_revision: str | tuple[str, ...] | None = "a7c3e9f1b5d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SEED = ("ready", "waiting", "working", "review", "attention", "done")
_HELD = "'initial', 'final', 'ready', 'working', 'review', 'attention', 'done', 'waiting'"


def upgrade() -> None:
    roles = op.create_table(
        "roles",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), nullable=False, unique=True),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("retired", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
    )
    seed = [
        {"id": str(uuid.uuid7()), "key": key, "label": key, "position": position, "version": 1}
        for position, key in enumerate(_SEED)
    ]
    # A rollback keeps the table, so this runs again over the owner's list and must leave it as it is.
    op.execute(sqlite.insert(roles).values(seed).on_conflict_do_nothing())
    with op.batch_alter_table("machine_states") as states:
        states.drop_constraint("ck_machine_states_role", type_="check")


def downgrade() -> None:
    op.execute(sa.text(f"UPDATE machine_states SET role = NULL WHERE role NOT IN ({_HELD})"))
    with op.batch_alter_table("machine_states") as states:
        states.create_check_constraint("ck_machine_states_role", f"role IN ({_HELD})")
    # `roles` stays: the release before ignores it, and dropping one needs the release that stopped using it.
