"""Each criterion row holds what proves it, `word` for every one stored before, and an event proof's machine and event.

The columns are added in place: a rebuilt `task_criteria` would cascade away the waits linked to its rows.

Revision ID: c3f8a1d6e9b4
Revises: a8f2c6e1d4b7
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c3f8a1d6e9b4"
down_revision: str | tuple[str, ...] | None = "a8f2c6e1d4b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE task_criteria ADD COLUMN proof VARCHAR DEFAULT 'word' NOT NULL "
        "CONSTRAINT ck_task_criteria_proof CHECK (proof IN ('word', 'event', 'sign-off'))"
    )
    op.execute("ALTER TABLE task_criteria ADD COLUMN machine VARCHAR DEFAULT '' NOT NULL")
    op.execute("ALTER TABLE task_criteria ADD COLUMN event VARCHAR DEFAULT '' NOT NULL")


def downgrade() -> None:
    for column in ("event", "machine", "proof"):
        op.execute(f"ALTER TABLE task_criteria DROP COLUMN {column}")
