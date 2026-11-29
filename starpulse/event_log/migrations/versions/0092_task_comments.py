"""Store each Task comment as its own row, numbered from 1 in the order the Task's list holds them.

Every comment in a row's `comments` list is carried over as it stands, so a new comment writes one row instead of the
whole list. The list column stays as it is for the release before this one, which still reads it; this release leaves
it frozen and a later one drops it.

Revision ID: 0092
Revises: 0091
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0092"
down_revision: str | tuple[str, ...] | None = "0091"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CARRY = """
INSERT INTO starpulse_task_comments (task_uuid, n, at, actor, text, created)
SELECT t.uuid, c.key + 1, json_extract(c.value, '$.at'), json_extract(c.value, '$.actor'), json_extract(c.value, '$.text'),
    json_extract(c.value, '$.created')
FROM starpulse_tasks t, json_each(t.comments) c
"""


def upgrade() -> None:
    op.create_table(
        "starpulse_task_comments",
        sa.Column("task_uuid", sa.String(), primary_key=True),
        sa.Column("n", sa.Integer(), primary_key=True),
        sa.Column("at", sa.Float(), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created", sa.String(), nullable=True),
        if_not_exists=True,
    )
    if not op.get_bind().execute(sa.text("SELECT 1 FROM starpulse_task_comments LIMIT 1")).first():
        op.execute(sa.text(_CARRY))


def downgrade() -> None:
    raise NotImplementedError("the table is additive, not dropped")
