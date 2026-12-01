"""Drop the Task row's declared-fields column: no deployment declared a field, so it held {} on every row.

A store that declared a queried field also holds its generated `field_<name>` column and partial index; both go first,
as SQLite keeps a column another column is generated from. The release before this one writes the column, so a
downgrade adds it back holding {}.

Revision ID: 0101
Revises: 0100
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0101"
down_revision: str | tuple[str, ...] | None = "0100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = [row[1] for row in bind.exec_driver_sql("PRAGMA table_xinfo(starpulse_tasks)")]
    for column in (name for name in columns if name.startswith("field_")):
        bind.exec_driver_sql(f"DROP INDEX IF EXISTS ix_starpulse_tasks_{column}")
        bind.exec_driver_sql(f"ALTER TABLE starpulse_tasks DROP COLUMN {column}")
    bind.exec_driver_sql("ALTER TABLE starpulse_tasks DROP COLUMN fields")


def downgrade() -> None:
    op.add_column("starpulse_tasks", sa.Column("fields", sa.JSON(), nullable=False, server_default="{}"))
