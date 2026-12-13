"""Drop `stream_events`, which nothing writes or reads, and the columns the streams left: the `event_id` of
`milestones` and `task_links`, and `tasks.legacy`.

The release before this one still declares the three columns, so the deploy holds its `serve` while this runs.
`ALTER TABLE ... DROP COLUMN` drops them, as a batch rebuild loses the expression indexes of `tasks`. A rollback gets
the schema back and an empty `stream_events`, each dropped column empty: the rows return from the pre-deploy snapshot.

Revision ID: c9f4a2e7b816
Revises: b7e1d3a95c20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9f4a2e7b816"
down_revision: str | tuple[str, ...] | None = "b7e1d3a95c20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

renames_or_drops = True


def upgrade() -> None:
    op.drop_table("stream_events")
    op.drop_column("milestones", "event_id")
    op.drop_column("task_links", "event_id")
    op.drop_column("tasks", "legacy")


def downgrade() -> None:
    op.create_table(
        "stream_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(), nullable=False, unique=True),
        sa.Column("subject_kind", sa.String(), nullable=False),
        sa.Column("subject_id", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("at", sa.Float(), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("writer", sa.String(), nullable=False),
        sa.Column("definition_hash", sa.String()),
        sa.Column("causation_id", sa.String()),
        sa.Column("correlation_id", sa.String()),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("subject_kind", "subject_id", "version", name="uq_starpulse_stream_events_version"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_stream_events_task_key",
        "stream_events",
        [sa.text("json_extract(payload, '$.key')")],
        sqlite_where=sa.text("type = 'TaskKeyed'"),
    )
    op.add_column("tasks", sa.Column("legacy", sa.Text(), nullable=False, server_default=""))
    for table in ("milestones", "task_links"):
        op.add_column(table, sa.Column("event_id", sa.String(), nullable=False, server_default=""))
        with op.batch_alter_table(table, recreate="always") as batch:  # the column held no default
            batch.alter_column("event_id", server_default=None)
