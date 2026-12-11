"""A task's machine events are its Trajectory: each point without a row is written as one, and the Trajectory tables are dropped.

A point is a `machine_events` row without an event id, run, actor and sha, so each point a task's rows no longer hold
(an archived Done task's) is written as a row under the event id `trajectory:<task code>:<time>:<seq>`, with its actor,
sha and run null. The tables are dropped only once no point lacks a row: otherwise the upgrade stops and the store is
left as it was. A downgrade recreates the tables and writes a point for each tasked row of a machine but the board's,
as the revision that made them did, then removes the rows this revision wrote: the release before reads them as points.

Revision ID: c5f7a1d3b9e2
Revises: f8c2a6d4b913
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5f7a1d3b9e2"
down_revision: str | tuple[str, ...] | None = "f8c2a6d4b913"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

renames_or_drops = True

_TABLES = ("trajectory_points", "trajectory_tasks", "trajectory_codes")
#: Each point with the number it is among the points of its task, machine, event and time, and each such group's rows
#: held: a point is missing a row when it numbers past the rows its group holds.
_MISSING = """
FROM (
    SELECT t.task_uuid, p.task AS code, p.at, p.seq, m.text AS machine, e.text AS event, s.text AS state, v.text AS version,
        row_number() OVER (PARTITION BY t.task_uuid, m.text, e.text, p.at ORDER BY p.seq, p.task) AS n
    FROM trajectory_points p
    JOIN trajectory_tasks t ON t.code = p.task
    JOIN trajectory_codes m ON m.code = p.machine
    JOIN trajectory_codes e ON e.code = p.event
    LEFT JOIN trajectory_codes s ON s.code = p.state
    LEFT JOIN trajectory_codes v ON v.code = p.version
) p
LEFT JOIN (
    SELECT task_uuid, machine, event, occurred_at, count(*) AS n FROM machine_events
    WHERE task_uuid IS NOT NULL GROUP BY task_uuid, machine, event, occurred_at
) h ON h.task_uuid = p.task_uuid AND h.machine = p.machine AND h.event = p.event AND h.occurred_at = p.at
WHERE p.n > coalesce(h.n, 0)
"""
_WRITE = (
    "INSERT OR IGNORE INTO machine_events (event_id, machine, event, occurred_at, task_uuid, state, machine_version) "
    "SELECT 'trajectory:' || p.code || ':' || printf('%!.17g', p.at) || ':' || p.seq, p.machine, p.event, p.at, "
    "p.task_uuid, p.state, p.version " + _MISSING + " ORDER BY p.at, p.code, p.seq"
)
_COUNT = "SELECT count(*) " + _MISSING
_TASKED = "FROM machine_events WHERE task_uuid IS NOT NULL AND machine != 'board'"
_RESTORE = (
    f"INSERT INTO trajectory_tasks (task_uuid) SELECT task_uuid {_TASKED} AND task_uuid IN (SELECT id FROM tasks) "
    "GROUP BY task_uuid ORDER BY min(occurred_at)",
    "INSERT INTO trajectory_codes (text) "
    + " UNION ".join(
        f"SELECT {column} {_TASKED} AND {column} IS NOT NULL"
        for column in ("machine", "event", "state", "machine_version")
    ),
    """
INSERT INTO trajectory_points (task, at, seq, machine, event, state, version)
SELECT t.code, r.occurred_at, row_number() OVER (PARTITION BY t.code, r.occurred_at ORDER BY r.id) - 1,
    m.code, e.code, s.code, v.code
FROM machine_events r
JOIN trajectory_tasks t ON t.task_uuid = r.task_uuid
JOIN trajectory_codes m ON m.text = r.machine
JOIN trajectory_codes e ON e.text = r.event
LEFT JOIN trajectory_codes s ON s.text = r.state
LEFT JOIN trajectory_codes v ON v.text = r.machine_version
WHERE r.task_uuid IS NOT NULL AND r.machine != 'board'
ORDER BY 1, 2, 3
""",
)


def upgrade() -> None:
    db = op.get_bind()
    if "trajectory_points" not in sa.inspect(db).get_table_names():
        return
    db.execute(sa.text(_WRITE))
    if lacking := db.execute(sa.text(_COUNT)).scalar_one():
        raise RuntimeError(f"{lacking} Trajectory points have no machine_events row: the tables are not dropped")
    for table in _TABLES:
        op.drop_table(table)


def downgrade() -> None:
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
        sa.ForeignKeyConstraint(
            ["task"],
            ["trajectory_tasks.code"],
            name="fk_trajectory_points_task_trajectory_tasks",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sqlite_with_rowid=False,
    )
    op.create_table(
        "trajectory_tasks",
        sa.Column("code", sa.Integer(), primary_key=True),
        sa.Column("task_uuid", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["task_uuid"],
            ["tasks.id"],
            name="fk_trajectory_tasks_task_uuid_tasks",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    op.create_index("ix_trajectory_tasks_task_uuid", "trajectory_tasks", ["task_uuid"])
    op.create_table(
        "trajectory_codes",
        sa.Column("code", sa.Integer(), primary_key=True),
        sa.Column("text", sa.String(), nullable=False, unique=True),
    )
    for statement in _RESTORE:
        op.execute(sa.text(statement))
    op.execute(sa.text("DELETE FROM machine_events WHERE event_id LIKE 'trajectory:%'"))
