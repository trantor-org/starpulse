"""Give a machine `last_version_id`, the version it last ran, which a retire writes.

A machine retired before this holds none, since no row said which of its versions ran last.

Revision ID: b9f4d1c7e3a5
Revises: a6e2d9c4f7b1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b9f4d1c7e3a5"
down_revision: str | tuple[str, ...] | None = "a6e2d9c4f7b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    reference = sa.ForeignKey("machine_versions.id", name="fk_machines_last_version_id")
    # in the column's own clause: SQLite adds no constraint to a table that exists
    op.add_column(
        "machines", sa.Column("last_version_id", sa.String(36), reference, nullable=True), inline_references=True
    )


def downgrade() -> None:
    with op.batch_alter_table("machines") as machines:
        machines.drop_column("last_version_id")
