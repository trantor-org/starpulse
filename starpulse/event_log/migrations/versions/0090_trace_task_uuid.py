"""Give each Trace row its task's UUID, so a task's detail reads its Traces by index.

The column is filled for each existing row whose task key `starpulse_board_keys` resolves; the session ledger fills it as
it writes, and the read model's fold of a task fills the rows that lack it. The release before this one neither reads
nor writes the column.

Revision ID: 0090
Revises: 0089
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0090"
down_revision: str | tuple[str, ...] | None = "0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FILL = """
UPDATE starpulse_traces SET task_uuid = (
    SELECT token FROM starpulse_board_keys WHERE task_id = starpulse_traces.task AND kind = 'uuid'
)
WHERE task_uuid IS NULL
"""


def upgrade() -> None:
    if "task_uuid" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_traces")}:
        op.add_column("starpulse_traces", sa.Column("task_uuid", sa.String(), nullable=True))
    op.execute(_FILL)
    op.create_index("ix_starpulse_traces_task_uuid", "starpulse_traces", ["task_uuid", "started_at"], if_not_exists=True)


def downgrade() -> None:
    raise NotImplementedError("the column is additive, not dropped")
