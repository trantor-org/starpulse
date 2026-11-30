"""Name a task in every table by its stored UUID alone: drop the key columns beside `task_uuid`.

Each durable row still without a `task_uuid` takes the UUID its key resolves to, the read model's, else the one its
stream's `TaskKeyed` Event carries, else the key itself, the name of a task no stream holds; a machine event of a run
alone keeps none. Then each table is rebuilt without its key column and the indexes on it: `task_uuid` becomes not null
and, in `starpulse_stays` and `starpulse_traces`, takes the key's place in the primary key. The read model's
`starpulse_machine_tasks` and `starpulse_task_criteria` keep their rows and drop their key column the same way.

The revision is one transaction; a failed run leaves the store at 0094. The release before this one writes the key
column, so a rollback restores the pre-revision store copy.

Revision ID: 0095
Revises: 0094
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0095"
down_revision: str | tuple[str, ...] | None = "0094"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = """
UPDATE {table} SET task_uuid = coalesce(
    (SELECT token FROM starpulse_board_keys WHERE task_id = {table}.task AND kind = 'uuid'),
    (SELECT subject_id FROM starpulse_stream_events
     WHERE type = 'TaskKeyed' AND json_extract(payload, '$.key') = {table}.task ORDER BY id DESC LIMIT 1),
    task
)
WHERE task_uuid IS NULL AND task IS NOT NULL
"""


def _rebuilt() -> tuple[sa.Table, ...]:
    """Each table as it stands after this revision; every index it keeps is named, as a rebuild drops the rest."""
    meta = sa.MetaData()
    machine_events = sa.Table(
        "starpulse_machine_events",
        meta,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(), nullable=False, unique=True),
        sa.Column("run", sa.String()),
        sa.Column("machine", sa.String(), nullable=False),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("actor", sa.String()),
        sa.Column("occurred_at", sa.Float(), nullable=False),
        sa.Column("sha", sa.String()),
        sa.Column("task_uuid", sa.String()),
        sa.Column("state", sa.String()),
        sa.Column("machine_version", sa.String()),
        sa.Index("ix_starpulse_machine_events_task_uuid", "task_uuid", "machine", "occurred_at"),
        sa.Index("ix_starpulse_machine_events_run", "run", "machine", "occurred_at"),
    )
    lane_changes = sa.Table(
        "starpulse_lane_changes",
        meta,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(), nullable=False, unique=True),
        sa.Column("old_status", sa.String()),
        sa.Column("new_status", sa.String(), nullable=False),
        sa.Column("observed_at", sa.Float(), nullable=False),
        sa.Column("actor", sa.String()),
        sa.Column("task_uuid", sa.String(), nullable=False),
        sa.Column("machine_version", sa.String()),
        sa.Index("ix_starpulse_lane_changes_task_uuid", "task_uuid", "observed_at"),
        sa.Index("ix_starpulse_lane_changes_observed", "observed_at", "id"),
    )
    task_verdicts = sa.Table(
        "starpulse_task_verdicts",
        meta,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(), nullable=False, unique=True),
        sa.Column("lens", sa.String(), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("occurred_at", sa.Float(), nullable=False),
        sa.Column("task_uuid", sa.String(), nullable=False),
        sa.Index("ix_starpulse_task_verdicts_task_uuid", "task_uuid", "occurred_at"),
    )
    scheduler_runs = sa.Table(
        "starpulse_scheduler_runs",
        meta,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tier", sa.String(), nullable=False),
        sa.Column("points", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("duration_s", sa.Float(), nullable=False),
        sa.Column("peak", sa.JSON(), nullable=False),
        sa.Column("recorded_at", sa.Float(), nullable=False),
        sa.Column("task_uuid", sa.String(), nullable=False),
        sa.Index("ix_starpulse_scheduler_runs_tier_points", "tier", "points"),
        sa.Index("ix_starpulse_scheduler_runs_task_uuid", "task_uuid"),
        sqlite_autoincrement=True,
    )
    stays = sa.Table(
        "starpulse_stays",
        meta,
        sa.Column("task_uuid", sa.String(), nullable=False),
        sa.Column("machine", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("entered_at", sa.Float(), nullable=False),
        sa.Column("seconds", sa.Float()),
        sa.Column("reconstructed", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("spend", sa.JSON(none_as_null=True)),
        sa.PrimaryKeyConstraint("task_uuid", "machine", "entered_at"),
    )
    traces = sa.Table(
        "starpulse_traces",
        meta,
        sa.Column("harness", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column("task_uuid", sa.String(), nullable=False),
        sa.Column("skill", sa.String(), nullable=False),
        sa.Column("started_at", sa.Float(), nullable=False),
        sa.Column("ended_at", sa.Float(), nullable=False),
        sa.Column("activities", sa.JSON(), nullable=False),
        sa.Column("cluster_key", sa.String(), nullable=False),
        sa.Column("unfinished", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("harness", "session", "task_uuid", "skill", "started_at"),
        sa.Index("ix_starpulse_traces_cluster_key", "cluster_key"),
        sa.Index("ix_starpulse_traces_task_uuid", "task_uuid", "started_at"),
    )
    machine_tasks = sa.Table(
        "starpulse_machine_tasks",
        meta,
        sa.Column("machine", sa.String(), primary_key=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("agent", sa.JSON(), nullable=False),
        sa.Column("active_at", sa.Float(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("task_uuid", sa.String(), primary_key=True),
        sa.Index("ix_starpulse_machine_tasks_machine_active", "machine", "active_at"),
        sa.Index("ix_starpulse_machine_tasks_seq", "seq"),
        sa.Index("ix_starpulse_machine_tasks_active", "active_at"),
        sa.Index("ix_starpulse_machine_tasks_task_uuid", "task_uuid"),
    )
    sa.Table("starpulse_tasks", meta, sa.Column("uuid", sa.String(), primary_key=True))
    criteria = sa.Table(
        "starpulse_task_criteria",
        meta,
        sa.Column("task_uuid", sa.String(), sa.ForeignKey("starpulse_tasks.uuid", ondelete="CASCADE"), primary_key=True),
        sa.Column("kind", sa.String(), primary_key=True),
        sa.Column("n", sa.Integer(), primary_key=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("checked", sa.Boolean(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
    )
    return machine_events, lane_changes, task_verdicts, scheduler_runs, stays, traces, machine_tasks, criteria


def upgrade() -> None:
    bind = op.get_bind()
    tables = _rebuilt()
    for table in tables[:6]:
        bind.exec_driver_sql(_NAME.format(table=table.name))
    for table in tables:
        with op.batch_alter_table(table.name, copy_from=table, recreate="always"):
            pass


def downgrade() -> None:
    raise NotImplementedError("a dropped key column is restored from the pre-revision store copy")
