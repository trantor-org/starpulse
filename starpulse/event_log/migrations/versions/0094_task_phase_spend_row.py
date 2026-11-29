"""Give each task_spend phase row its whole row, so a task's own spend read answers from it rather than its folds.

Existing rows take an empty row: the family's stamp changes with this release, so `views.adapters.outbound.task_spend`
empties and refolds the tables before any read answers from them. The release before this one neither reads nor writes
the column.

Revision ID: 0094
Revises: 0093
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0094"
down_revision: str | tuple[str, ...] | None = "0093"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "row" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_task_phase_spend")}:
        op.add_column("starpulse_task_phase_spend", sa.Column("row", sa.JSON(), nullable=False, server_default="{}"))


def downgrade() -> None:
    raise NotImplementedError("the column is additive, not dropped")
