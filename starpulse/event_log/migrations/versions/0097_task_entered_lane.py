"""Store when each Task entered the lane it holds on its row.

The column is added empty and filled from each Task's own stream: the first `Transitioned` Event into the lane it holds
after its last one into another lane, or its creation when none took it there, as a refold of the Task events sets it.
The release before this one neither reads nor writes it.

Revision ID: 0097
Revises: 0096
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0097"
down_revision: str | tuple[str, ...] | None = "0096"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MOVES = """
    SELECT {pick} FROM starpulse_stream_events e
    WHERE e.subject_kind = 'task' AND e.subject_id = starpulse_tasks.uuid AND e.type = 'Transitioned'
      AND json_extract(e.payload, '$.to') {test} starpulse_tasks.state
"""
_BACKFILL = f"""
UPDATE starpulse_tasks SET entered_at = COALESCE((
    {_MOVES.format(pick="MIN(e.at)", test="=")}
      AND e.version > COALESCE(({_MOVES.format(pick="MAX(e.version)", test="<>")}), 0)
), created_at)
"""


def upgrade() -> None:
    if "entered_at" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_tasks")}:
        op.add_column("starpulse_tasks", sa.Column("entered_at", sa.Float(), nullable=False, server_default="0"))
    op.execute(sa.text(_BACKFILL))


def downgrade() -> None:
    raise NotImplementedError("the column is additive, not dropped")
