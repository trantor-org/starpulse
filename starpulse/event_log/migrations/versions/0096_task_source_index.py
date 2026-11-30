"""Index the `source` each Task was filed under, so the Done Tasks filed under one are read by index.

`task find --source --done` asks for them, and a Done Task is mostly archived, past the live indexes; the index is
additive, and the release before this one never reads it.

Revision ID: 0096
Revises: 0095
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0096"
down_revision: str | tuple[str, ...] | None = "0095"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_starpulse_tasks_source", "starpulse_tasks", [sa.text("json_extract(meta, '$.source')")], if_not_exists=True
    )


def downgrade() -> None:
    raise NotImplementedError("the index is additive, not dropped")
