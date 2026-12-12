"""Hold `tasks.tier` to the one value a task stores: the `regression` override.

A task derives its tier from its type and kind; every other stored tier (`bug`, `leverage`, `standard`, `decide`)
becomes NULL, which reads as the tier its type and kind derive. The History keeps each Event as written; the fold reads
the same way. Downgrade restores the wider check and keeps the NULLs.

Revision ID: c5d1e8a47b36
Revises: a3f7c1e9b5d2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5d1e8a47b36"
down_revision: str | tuple[str, ...] | None = "a3f7c1e9b5d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_WIDE = ("regression", "bug", "leverage", "standard", "decide")


def _recheck(values: Sequence[str]) -> None:
    """Rebuild `tasks` with `ck_tasks_tier` holding `values`, which SQLite lets only a rebuild change; its indexes are
    made again after."""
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
        batch.drop_constraint("ck_tasks_tier", type_="check")
        batch.create_check_constraint("ck_tasks_tier", sa.text(f"tier IN ({', '.join(f'{v!r}' for v in values)})"))
    for _, ddl in kept:
        op.execute(ddl)


def upgrade() -> None:
    op.execute(sa.text("UPDATE tasks SET tier = NULL WHERE tier IS NOT NULL AND tier != 'regression'"))
    _recheck(("regression",))


def downgrade() -> None:
    _recheck(_WIDE)
