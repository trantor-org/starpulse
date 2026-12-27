"""Store each finished task's spend per phase and the medians of each (kind, size) cell, which the reads look up.

The `signal-folds` worker fills both at its start. A rollback leaves the tables, which the release before ignores.

Revision ID: b4f9c2d7a1e3
Revises: b3e7c1a9d5f2
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b4f9c2d7a1e3"
down_revision: str | tuple[str, ...] | None = "b3e7c1a9d5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create each table unless a rollback left it."""
    op.execute(
        "CREATE TABLE IF NOT EXISTS spend_weights (id VARCHAR NOT NULL, task_id VARCHAR NOT NULL, "
        "phase VARCHAR NOT NULL, kind VARCHAR NOT NULL, size INTEGER NOT NULL, finished_on DATETIME NOT NULL, "
        "profile VARCHAR NOT NULL, wte FLOAT NOT NULL, steps INTEGER NOT NULL, PRIMARY KEY (id), "
        "CONSTRAINT uq_spend_weights_task_phase UNIQUE (task_id, phase), "
        "FOREIGN KEY (task_id) REFERENCES tasks (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_spend_weights_cell ON spend_weights (kind, size, finished_on)")
    op.execute(
        "CREATE TABLE IF NOT EXISTS spend_norms (id VARCHAR NOT NULL, kind VARCHAR NOT NULL, size INTEGER NOT NULL, "
        "phase VARCHAR NOT NULL, profile VARCHAR NOT NULL, finished_on DATETIME NOT NULL, median FLOAT NOT NULL, "
        "PRIMARY KEY (id), CONSTRAINT uq_spend_norms_cell_phase_profile UNIQUE (kind, size, phase, profile))"
    )


def downgrade() -> None:
    """Leave the tables: the release before ignores them, and dropping them needs the release that stopped using them."""
