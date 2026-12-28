"""Store what each finished task spent beside its norm, in all and by phase, and each cell's step medians, for the
spend reads.

The `signal-folds` worker fills both at its start. A rollback leaves the tables and the trigger, which the release before
ignores; the trigger only deletes rows of one of those tables.

Revision ID: d5b2f9a4c8e3
Revises: f3c8a1d6b9e4
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d5b2f9a4c8e3"
down_revision: str | tuple[str, ...] | None = "f3c8a1d6b9e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: A task's record is of its cell and finish: an edit of either drops it, for the worker to weigh again.
_DRAWN_FROM = ("kind", "size", "labels", "completed_on")


def upgrade() -> None:
    """Create each table and the trigger unless a rollback left them."""
    op.execute(
        "CREATE TABLE IF NOT EXISTS spend_records (id VARCHAR NOT NULL, task_id VARCHAR NOT NULL, "
        "finished_on DATETIME NOT NULL, kind VARCHAR NOT NULL, size INTEGER NOT NULL, profile VARCHAR NOT NULL, "
        "steps INTEGER NOT NULL, wte FLOAT NOT NULL, norm FLOAT, steps_median FLOAT, wte_per_step_median FLOAT, "
        "PRIMARY KEY (id), CONSTRAINT uq_spend_records_task UNIQUE (task_id), "
        "FOREIGN KEY (task_id) REFERENCES tasks (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_spend_records_finished ON spend_records "
        "(finished_on, task_id, kind, size, wte, norm)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_spend_records_cell ON spend_records (kind, size)")
    op.execute(
        "CREATE TABLE IF NOT EXISTS spend_record_phases (id VARCHAR NOT NULL, task_id VARCHAR NOT NULL, "
        "phases VARCHAR NOT NULL, PRIMARY KEY (id), CONSTRAINT uq_spend_record_phases_task UNIQUE (task_id), "
        "FOREIGN KEY (task_id) REFERENCES tasks (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED)"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS spend_step_medians (id VARCHAR NOT NULL, kind VARCHAR NOT NULL, "
        "size INTEGER NOT NULL, profile VARCHAR NOT NULL, steps FLOAT, wte_per_step FLOAT, PRIMARY KEY (id), "
        "CONSTRAINT uq_spend_step_medians_cell_profile UNIQUE (kind, size, profile))"
    )
    moved = " OR ".join(f"old.{name} IS NOT new.{name}" for name in _DRAWN_FROM)
    op.execute(
        f"CREATE TRIGGER IF NOT EXISTS tg_tasks_update_drops_spend_record AFTER UPDATE OF {', '.join(_DRAWN_FROM)} "
        f"ON tasks WHEN {moved} BEGIN DELETE FROM spend_records WHERE task_id = old.id; END"
    )


def downgrade() -> None:
    """Leave them: the release before ignores them, and dropping them needs the release that stopped using them."""
