"""Cut every stored `alert-notice` row's `step_data` to the notice fields the Grafana adapter declares.

The paths are those declared when this ran. No release reads a dropped field. A dropped value comes back only from a
store snapshot taken before this revision, so there is no downgrade.

Revision ID: 9e4c1a7b3f5d
Revises: 4b8d1f6a9c3e
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from starpulse.intake.declaration import project

revision: str = "9e4c1a7b3f5d"
down_revision: str | tuple[str, ...] | None = "4b8d1f6a9c3e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KEPT = (
    "status",
    "groupKey",
    "alerts.status",
    "alerts.labels",
    "alerts.annotations",
    "alerts.startsAt",
    "alerts.fingerprint",
    "alerts.generatorURL",
)


def upgrade() -> None:
    db = op.get_bind()
    rows = sa.table("machine_tasks", sa.column("id", sa.String()), sa.column("step_data", sa.JSON(none_as_null=True)))
    machines = sa.table("machines", sa.column("id", sa.String()), sa.column("name", sa.String()))
    notice = sa.select(machines.c.id).where(machines.c.name == "alert-notice").scalar_subquery()
    held = sa.select(rows).where(sa.column("machine_id") == notice, rows.c.step_data.is_not(None))
    trimmed = [
        {"row": row.id, "step_data": [data and project(data, _KEPT) for data in row.step_data]}
        for row in db.execute(held)
    ]
    if trimmed:
        db.execute(sa.update(rows).where(rows.c.id == sa.bindparam("row")), trimmed)


def downgrade() -> None:
    pass
