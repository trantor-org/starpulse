"""Hold `tasks.kind`, `tasks.size` and `tasks.mode` to the values the Task model's `Literal`s allow, by CHECK constraints.

A task's classification is a closed set in `starpulse.contracts.classification`; the table now refuses a value outside
it, as the model does. A stored row already holds only those values or NULL, so no row changes. Downgrade drops the
constraints.

Revision ID: c4e8a1b7d3f9
Revises: d5a2c8e61f47
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4e8a1b7d3f9"
down_revision: str | tuple[str, ...] | None = "d5a2c8e61f47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECKS = {
    "ck_tasks_kind": "kind IN ('mechanical', 'execute', 'diagnose', 'decide', 'spike', 'one-off')",
    "ck_tasks_size": "size IN (1, 2, 3, 5, 8)",
    "ck_tasks_mode": "mode IN ('attended', 'unattended')",
}


def _rebuild(change: str) -> None:
    """Rebuild `tasks` around a constraint change, which SQLite lets only a rebuild make; its indexes are made again after."""
    kept = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'tasks' AND sql IS NOT NULL"
            )
        )
        .all()
    )
    for name, _ in kept:
        op.drop_index(name)
    with op.batch_alter_table("tasks", recreate="always") as batch:
        for name, check in _CHECKS.items():
            if change == "add":
                batch.create_check_constraint(name, sa.text(check))
            else:
                batch.drop_constraint(name, type_="check")
    for _, ddl in kept:
        op.execute(ddl)


def upgrade() -> None:
    _rebuild("add")


def downgrade() -> None:
    _rebuild("drop")
