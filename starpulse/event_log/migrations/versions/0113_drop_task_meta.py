"""Stop a Task row needing its `meta` bag: the column gets a default, and the release after this one drops it.

Every key the bag held is a typed column, and the fold reads an older Event's keys as fields, so this release declares
no `meta` and writes none. The release before it still reads the column, so it stays, empty by default; a later
migration drops it once no kept release reads it (expand/contract). The source index moves to the `source` column.

Revision ID: 0113
Revises: 0112
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0113"
down_revision: str | tuple[str, ...] | None = "0112"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    db = op.get_bind()
    if "meta" in {column["name"] for column in sa.inspect(db).get_columns("starpulse_tasks")}:
        kept = db.execute(
            sa.text(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'starpulse_tasks'"
                " AND sql IS NOT NULL AND name != 'ix_starpulse_tasks_source'"
            )
        ).all()
        for name, _ in kept:
            op.drop_index(name, "starpulse_tasks")
        with op.batch_alter_table("starpulse_tasks", recreate="always") as batch:
            batch.alter_column("meta", existing_type=sa.JSON(), existing_nullable=False, server_default="{}")
        for _, ddl in kept:
            op.execute(ddl)
    op.drop_index("ix_starpulse_tasks_source", "starpulse_tasks", if_exists=True)
    op.create_index("ix_starpulse_tasks_source", "starpulse_tasks", ["source"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_starpulse_tasks_source", "starpulse_tasks", if_exists=True)
    op.create_index(
        "ix_starpulse_tasks_source", "starpulse_tasks", [sa.text("json_extract(meta, '$.source')")], if_not_exists=True
    )
