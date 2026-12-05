"""Back-fill a slim Trajectory point for each tasked machine-event row.

The Trajectory was the machine-event rows themselves, so archiving a Done task's rows would erase its path. A row
recorded before states were kept gives a point with a null state. A downgrade drops the tables, which the next upgrade
fills again from the rows.

Revision ID: 782dc198010a
Revises: 20a8f31739a7
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "782dc198010a"
down_revision: str | tuple[str, ...] | None = "20a8f31739a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TASKED = "FROM starpulse_machine_events WHERE task_uuid IS NOT NULL"
_TASKS = f"""
INSERT INTO trajectory_tasks (task_uuid)
SELECT task_uuid {_TASKED} GROUP BY task_uuid ORDER BY min(occurred_at)
"""
_CODES = "INSERT INTO trajectory_codes (text) " + " UNION ".join(
    f"SELECT {column} {_TASKED} AND {column} IS NOT NULL" for column in ("machine", "event", "state", "machine_version")
)
# Written in key order, which fills the table's pages; `seq` keeps points of one time in the order they were recorded.
_POINTS = """
INSERT INTO trajectory_points (task, at, seq, machine, event, state, version)
SELECT t.code, r.occurred_at, row_number() OVER (PARTITION BY t.code, r.occurred_at ORDER BY r.id) - 1,
    m.code, e.code, s.code, v.code
FROM starpulse_machine_events r
JOIN trajectory_tasks t ON t.task_uuid = r.task_uuid
JOIN trajectory_codes m ON m.text = r.machine
JOIN trajectory_codes e ON e.text = r.event
LEFT JOIN trajectory_codes s ON s.text = r.state
LEFT JOIN trajectory_codes v ON v.text = r.machine_version
ORDER BY 1, 2, 3
"""


def upgrade() -> None:
    held = sa.inspect(op.get_bind()).get_table_names()
    if "trajectory_points" not in held:
        op.create_table(
            "trajectory_points",
            sa.Column("task", sa.Integer(), nullable=False),
            sa.Column("at", sa.Float(), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("machine", sa.Integer(), nullable=False),
            sa.Column("event", sa.Integer(), nullable=False),
            sa.Column("state", sa.Integer()),
            sa.Column("version", sa.Integer()),
            sa.PrimaryKeyConstraint("task", "at", "seq"),
            sqlite_with_rowid=False,
        )
    if "trajectory_tasks" not in held:
        op.create_table(
            "trajectory_tasks",
            sa.Column("code", sa.Integer(), primary_key=True),
            sa.Column("task_uuid", sa.String(), nullable=False),
        )
        op.create_index("ix_trajectory_tasks_task_uuid", "trajectory_tasks", ["task_uuid"])
    if "trajectory_codes" not in held:
        op.create_table(
            "trajectory_codes",
            sa.Column("code", sa.Integer(), primary_key=True),
            sa.Column("text", sa.String(), nullable=False, unique=True),
        )
    for statement in (_TASKS, _CODES, _POINTS):
        op.execute(statement)


def downgrade() -> None:
    for table in ("trajectory_points", "trajectory_tasks", "trajectory_codes"):
        op.drop_table(table)
