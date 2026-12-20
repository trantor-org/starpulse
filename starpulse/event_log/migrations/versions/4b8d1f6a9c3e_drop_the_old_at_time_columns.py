"""Drop every `_at` time column: its `_on` column holds the time, and the release before this one reads only that.

A downgrade adds each column again and fills it from its `_on` column.

Revision ID: 4b8d1f6a9c3e
Revises: 7e3a9c5d1f84
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4b8d1f6a9c3e"
down_revision: str | tuple[str, ...] | None = "7e3a9c5d1f84"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_STEMS = {
    "adapter_config": ("updated",),
    "machine_active": ("activated",),
    "machine_events": ("occurred",),
    "machine_tasks": ("active",),
    "machine_versions": ("created",),
    "policy_versions": ("created",),
    "pull_requests": ("updated",),
    "run_history": ("occurred",),
    "runs": ("started", "finished"),
    "scheduler_settings": ("enabled",),
    "session_tasks": ("dispatched",),
    "tasks": ("created", "updated", "entered", "archived", "completed"),
}


def upgrade() -> None:
    for table, stems in _STEMS.items():
        for stem in stems:
            op.drop_column(table, f"{stem}_at")


def _old(table: str, name: str) -> sa.Column:
    if (table, name) == ("tasks", "entered_at"):
        return sa.Column(name, sa.DateTime(), nullable=False, server_default="1970-01-01 00:00:00.000000")
    return sa.Column(name, sa.String() if table == "pull_requests" else sa.DateTime(), nullable=True)


def downgrade() -> None:
    for table, stems in _STEMS.items():
        for stem in stems:
            op.add_column(table, _old(table, f"{stem}_at"))
        op.execute(f"UPDATE {table} SET " + ", ".join(f"{stem}_at = {stem}_on" for stem in stems))
