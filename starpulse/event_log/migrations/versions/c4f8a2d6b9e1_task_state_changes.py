"""Keep each change of a task's state, with its reason, in `task_state_changes`.

Revision ID: c4f8a2d6b9e1
Revises: c4e8a2f6b1d9
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4f8a2d6b9e1"
down_revision: str | tuple[str, ...] | None = "c4e8a2f6b1d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TYPES = "'TRANSITION', 'FREEZE', 'UNFREEZE', 'ASK', 'ANSWER', 'ARCHIVE', 'UNARCHIVE'"
#: A row is never rewritten, and goes only with its task: the cascade runs once the task's row is gone.
_TRIGGERS = {
    "tg_task_state_changes_refuses_update": "BEFORE UPDATE ON task_state_changes",
    "tg_task_state_changes_refuses_delete": (
        "BEFORE DELETE ON task_state_changes WHEN EXISTS (SELECT 1 FROM tasks WHERE id = old.task_id)"
    ),
}


def _state(column: str) -> tuple[sa.Column, sa.ForeignKeyConstraint]:
    return sa.Column(column, sa.String(36)), sa.ForeignKeyConstraint(
        [column], ["machine_states.id"], deferrable=True, initially="DEFERRED"
    )


def upgrade() -> None:
    (left, left_key), (entered, entered_key) = _state("from_state_id"), _state("to_state_id")
    op.create_table(
        "task_state_changes",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        left,
        entered,
        sa.Column("session_id", sa.String()),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("created_on", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        left_key,
        entered_key,
        sa.CheckConstraint(f"type IN ({_TYPES})", name="ck_task_state_changes_type"),
        if_not_exists=True,  # a downgrade leaves the table
    )
    for name, columns in (
        ("task_id", ["task_id", "created_on", "id"]),
        ("from_state_id", ["from_state_id"]),
        ("to_state_id", ["to_state_id"]),
    ):
        op.create_index(f"ix_task_state_changes_{name}", "task_state_changes", columns, if_not_exists=True)
    for name, when in _TRIGGERS.items():
        op.execute(
            f"CREATE TRIGGER IF NOT EXISTS {name} {when} BEGIN SELECT RAISE(ABORT, 'task_state_changes is append-only');"
            " END"
        )


def downgrade() -> None:
    """Drop the triggers, which would stop an earlier downgrade rebuilding `tasks`, which one names. Leave the table,
    which the release before ignores."""
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
