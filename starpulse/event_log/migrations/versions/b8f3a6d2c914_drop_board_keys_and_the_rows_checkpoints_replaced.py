"""Drop `board_keys` and delete the settings and worker state rows `checkpoints` replaced.

The release before this one neither reads nor writes `board_keys`, and classes it dead; it keeps every cursor, stamp and
state in `checkpoints`, so it reads none of the `UNREAD_KEYS` rows. Downgrade recreates `board_keys` empty; the rows
are not restored, since the release before this one reads their `checkpoints` copies.

Revision ID: b8f3a6d2c914
Revises: a7c4e91f3b26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b8f3a6d2c914"
down_revision: str | tuple[str, ...] | None = "a7c4e91f3b26"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("board_keys", if_exists=True)
    op.execute(
        "DELETE FROM settings WHERE key IN ('skill_cost_cursor', 'slice_metrics_cursor', 'signal_folds_revision',"
        " 'task_spend_cursor', 'conformance:checkpoint', 'github_inbox_carried', 'comment_parity_reconciled',"
        " 'event_log_archive_restored', 'migrate_parity_ledger')"
    )
    op.execute("DELETE FROM settings WHERE key GLOB 'derived_stamp:*'")
    op.execute("DELETE FROM worker_state WHERE name IN ('pulls.cursor', 'pulls.task_actor_checkpoint')")


def downgrade() -> None:
    op.create_table(
        "board_keys",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("token", sa.String(), nullable=False, unique=True),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
    )
    op.create_index("ix_board_keys_task", "board_keys", ["task_id"])
