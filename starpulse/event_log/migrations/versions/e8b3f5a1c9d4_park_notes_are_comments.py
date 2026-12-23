"""Mark the comment a park's note is left as, and leave each stored note as one.

`tasks.checkpoint` keeps its values, which this release neither serves nor writes, so the release before it still opens the store.

Revision ID: e8b3f5a1c9d4
Revises: b6d1f8a3c5e9
"""

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "e8b3f5a1c9d4"
down_revision: str | tuple[str, ...] | None = "b6d1f8a3c5e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STORED = sa.text(
    "SELECT id, checkpoint, created_on, (SELECT coalesce(max(n), 0) FROM task_comments WHERE task_id = tasks.id) AS last"
    " FROM tasks WHERE checkpoint IS NOT NULL AND checkpoint != 'null'"
).columns(created_on=sa.DateTime)
_COMMENTS = sa.table(
    "task_comments",
    sa.column("id", sa.String),
    sa.column("task_id", sa.String),
    sa.column("n", sa.Integer),
    sa.column("at", sa.DateTime),
    sa.column("actor", sa.String),
    sa.column("text", sa.Text),
    sa.column("park_note", sa.Boolean),
)


def upgrade() -> None:
    op.add_column("task_comments", sa.Column("park_note", sa.Boolean(), nullable=False, server_default=sa.false()))
    bind = op.get_bind()
    notes = []
    for row in bind.execute(_STORED).mappings():
        note = json.loads(row["checkpoint"])
        # A note stored without `at` takes the task's creation, so it never counts for a later stretch of work.
        written = datetime.fromtimestamp(note["at"], UTC).replace(tzinfo=None) if "at" in note else row["created_on"]
        text = f"Where the work stands: {note['state'].strip()}\n\nNext step: {note['next'].strip()}"
        notes.append(
            {
                "id": str(uuid.uuid7()),
                "task_id": row["id"],
                "n": row["last"] + 1,
                "at": written,
                "actor": "agent",
                "text": text,
                "park_note": True,
            }
        )
    if notes:
        op.bulk_insert(_COMMENTS, notes)


def downgrade() -> None:
    with op.batch_alter_table("task_comments") as batch:
        batch.drop_column("park_note")
