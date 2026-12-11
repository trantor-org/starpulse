"""Drop `github_inbox`, `github_inbox_state` and `github_reconcile_state`.

GitHub deliveries reach the consumers from the `intake` stream, and the reconcile cursors and ETags live in the `github-reads`
bucket. `starpulse migrate` runs the cutover (`starpulse.runtime.github_cutover`) before this revision, which publishes each
unfinished delivery and copies each cursor; a store the cutover did not reach loses what the tables held, so run `migrate`, not
this revision alone. Downgrade recreates the three tables empty.

Revision ID: d5a2c8e61f47
Revises: c5f7a1d3b9e2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d5a2c8e61f47"
down_revision: str | tuple[str, ...] | None = "c5f7a1d3b9e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    for table in ("github_inbox_state", "github_reconcile_state", "github_inbox"):
        op.drop_table(table, if_exists=True)


def downgrade() -> None:
    op.create_table(
        "github_inbox",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False, unique=True),
        sa.Column("delivery_id", sa.String(), nullable=False, unique=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("repository", sa.String(), nullable=False),
        sa.Column("body", sa.LargeBinary(), nullable=False),
        sa.Column("received_at", sa.Float(), nullable=False),
    )
    op.create_index("github_inbox_fact", "github_inbox", ["repository", "event", "action", "received_at"])
    op.create_table(
        "github_inbox_state",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("github_inbox_id", sa.String()),
        sa.Column("delivery_id", sa.String(), nullable=False),
        sa.Column("consumer", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.Float(), nullable=False),
        sa.Column("last_error", sa.String()),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.UniqueConstraint("delivery_id", "consumer"),
    )
    op.create_index("ix_github_inbox_state_due", "github_inbox_state", ["consumer", "status", "next_attempt_at"])
    op.create_table(
        "github_reconcile_state",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(), nullable=False, unique=True),
        sa.Column("cursor", sa.String(), nullable=False),
        sa.Column("etag", sa.String(), nullable=True),
    )
