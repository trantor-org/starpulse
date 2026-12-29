"""Comments and recorded operator answers keep the harness that wrote them, "" for each one stored before.

Revision ID: b8e3f1a6c2d9
Revises: a6d2f8c4e1b7
"""

import json
from collections.abc import Callable, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "b8e3f1a6c2d9"
down_revision: str | tuple[str, ...] | None = "a6d2f8c4e1b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ANSWERS = ("operator_answer", "past_answer")


def _rewrite(change: Callable[[dict[str, Any]], object]) -> None:
    """`change` each recorded answer of each task, storing the tasks it changes."""
    db = op.get_bind()
    held = db.execute(sa.text("SELECT id, start_criteria FROM tasks WHERE start_criteria LIKE '%_answer%'")).all()
    for task, stored in held:
        entries = json.loads(stored)
        before = json.dumps(entries)
        for entry in entries:
            if entry.get("kind") in _ANSWERS and entry.get("met"):
                change(entry)
        if (after := json.dumps(entries)) != before:
            db.execute(
                sa.text("UPDATE tasks SET start_criteria = :held WHERE id = :task"), {"held": after, "task": task}
            )


def upgrade() -> None:
    op.add_column("task_comments", sa.Column("harness", sa.String(), nullable=False, server_default=""))
    _rewrite(lambda entry: entry.setdefault("harness", ""))


def downgrade() -> None:
    _rewrite(lambda entry: entry.pop("harness", None))  # the release before refuses the field
    op.drop_column("task_comments", "harness")
