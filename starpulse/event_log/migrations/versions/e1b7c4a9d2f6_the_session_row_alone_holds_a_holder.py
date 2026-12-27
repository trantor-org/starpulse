"""Delete each `holds` link, refuse the role and drop `tasks.assignee`: a task's holder is stored in its session row alone.

The release before reads and writes none of the three. It is marked as every drop is: a rollback's downgrade puts back the
column, empty, its index and the wider check, and the deleted links and text return from a snapshot alone.

Revision ID: e1b7c4a9d2f6
Revises: a9d4e7c2b5f8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e1b7c4a9d2f6"
down_revision: str | tuple[str, ...] | None = "a9d4e7c2b5f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def _check_roles(roles: str) -> None:
    with op.batch_alter_table("task_links") as batch:
        batch.drop_constraint("ck_task_links_role", type_="check")
        batch.create_check_constraint("ck_task_links_role", f"role IN ({roles})")


def upgrade() -> None:
    op.execute("DELETE FROM task_links WHERE role = 'holds'")
    _check_roles("'delivers', 'cites'")
    op.drop_index("ix_tasks_live_assignee", "tasks")
    op.drop_column("tasks", "assignee")


def downgrade() -> None:
    op.add_column("tasks", sa.Column("assignee", sa.String(), nullable=False, server_default=""))
    op.create_index("ix_tasks_live_assignee", "tasks", ["assignee"], sqlite_where=sa.text("archived_on IS NULL"))
    _check_roles("'delivers', 'cites', 'holds'")
