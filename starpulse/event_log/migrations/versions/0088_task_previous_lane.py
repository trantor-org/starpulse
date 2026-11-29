"""Store each Task's previous lane on its row.

The column is added empty and filled from the lane history: the lane the Task's newest real lane change left. The
release before this one neither reads nor writes it, and a refold of the Task events sets it the same way.

Revision ID: 0088
Revises: 0087
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0088"
down_revision: str | tuple[str, ...] | None = "0087"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BACKFILL = """
UPDATE starpulse_tasks SET previous = COALESCE((
    SELECT c.old_status FROM starpulse_lane_changes c
    WHERE (c.task_uuid = starpulse_tasks.uuid OR (c.task_uuid IS NULL AND c.task = starpulse_tasks.id))
      AND c.old_status IS NOT NULL AND c.old_status <> c.new_status
    ORDER BY c.observed_at DESC, c.id DESC LIMIT 1
), '')
"""


def upgrade() -> None:
    if "previous" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_tasks")}:
        op.add_column("starpulse_tasks", sa.Column("previous", sa.String(), nullable=False, server_default=""))
    op.execute(sa.text(_BACKFILL))


def downgrade() -> None:
    raise NotImplementedError("the column is additive, not dropped")
