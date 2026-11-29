"""Keep why a Task's History reads legacy on its read-model row.

`starpulse_tasks.legacy` holds the reason an Event no upcast reaches leaves a Task unreadable as the current model,
empty for a Task that reads as it. The fold sets it and a `Migrated` Event clears it. The release before this one
neither reads nor writes it.

Revision ID: 0086
Revises: 0085
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0086"
down_revision: str | tuple[str, ...] | None = "0085"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    held = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_tasks")}
    if "legacy" not in held:
        op.add_column("starpulse_tasks", sa.Column("legacy", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    raise NotImplementedError("the column is additive, not dropped")
