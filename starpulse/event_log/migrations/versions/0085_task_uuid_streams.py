"""Store every Task stream of History under its UUID and give `starpulse_retired_tasks` the UUID as its key.

Each task stream whose `subject_id` is not a UUID takes the UUID of its newest `meta.uuid` (the stamp 0074 left) as
`subject_id`, then one `TaskKeyed` Event at the end of the stream carries the key the stream was stored under, so a
read by key finds it. A stream with no stamp stops the revision: every board consumer reads the rewritten store. The
retired Tasks take the same UUID as their primary key and keep `task` as a unique column. The derived read-model
tables change shape with their metadata, so the table-schema stamp rebuilds them from the rewritten streams.

The revision is one transaction; a failed run leaves the store at 0084.

Revision ID: 0085
Revises: 0084
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0085"
down_revision: str | tuple[str, ...] | None = "0084"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_RETIRED = "starpulse_retired_tasks"


def _stamped(bind: sa.Connection) -> dict[str, str]:
    stamps: dict[str, str | None] = {}
    for key, stamp in bind.exec_driver_sql(
        "SELECT subject_id, json_extract(payload, '$.meta.uuid') FROM starpulse_stream_events "
        "WHERE subject_kind = 'task' AND json_type(payload, '$.meta.uuid') IS NOT NULL ORDER BY id"
    ):
        stamps[key] = stamp
    return {key: stamp for key, stamp in stamps.items() if stamp}


def _derived() -> tuple[sa.Table, ...]:
    """The read model's Task tables as they stand after this revision, empty: the fold fills them under the new stamp."""
    meta = sa.MetaData()
    tasks = sa.Table(
        "starpulse_tasks",
        meta,
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.Column("archived_at", sa.Float(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("priority", sa.String(), nullable=False),
        sa.Column("milestone", sa.String(), nullable=False),
        sa.Column("assignee", sa.String(), nullable=False),
        sa.Column("released", sa.JSON(), nullable=True),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("plan", sa.Text(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("final_summary", sa.Text(), nullable=False),
        sa.Column("labels", sa.JSON(), nullable=False),
        sa.Column("dependencies", sa.JSON(), nullable=False),
        sa.Column("references", sa.JSON(), nullable=False),
        sa.Column("documentation", sa.JSON(), nullable=False),
        sa.Column("modified_files", sa.JSON(), nullable=False),
        sa.Column("comments", sa.JSON(), nullable=False),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.Column("uuid", sa.String(), primary_key=True),
        sa.Column("phase", sa.String()),
        sa.Column("substate", sa.String()),
        sa.Column("skill", sa.String()),
        sa.Column("prs", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("open_dependencies", sa.Integer(), nullable=False, server_default="0"),
        sa.Index("ux_starpulse_tasks_id", "id", unique=True),
        sa.Index("ix_starpulse_tasks_seq", "seq"),
        sa.Index("ix_starpulse_tasks_lower_id", sa.text("lower(id)")),
        sa.Index("ix_starpulse_tasks_live_id", "id", sqlite_where=sa.text("archived = 0")),
        sa.Index("ix_starpulse_tasks_live_state", "state", "id", sqlite_where=sa.text("archived = 0")),
        sa.Index("ix_starpulse_tasks_live_milestone", "milestone", sqlite_where=sa.text("archived = 0")),
        sa.Index("ix_starpulse_tasks_live_assignee", "assignee", sqlite_where=sa.text("archived = 0")),
        sa.Index("ix_starpulse_tasks_archived_updated", "updated_at", sqlite_where=sa.text("archived = 1")),
        sa.Index("ix_starpulse_tasks_archived_at", "archived_at", sqlite_where=sa.text("archived = 1")),
        sa.Index("ix_starpulse_tasks_live_set", "archived", "state", "updated_at", sqlite_where=sa.text("archived = 0")),
    )
    machine_tasks = sa.Table(
        "starpulse_machine_tasks",
        meta,
        sa.Column("machine", sa.String(), primary_key=True),
        sa.Column("task", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("agent", sa.JSON(), nullable=False),
        sa.Column("active_at", sa.Float(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("task_uuid", sa.String(), primary_key=True),
        sa.Index("ux_starpulse_machine_tasks_task", "machine", "task", unique=True),
        sa.Index("ix_starpulse_machine_tasks_machine_active", "machine", "active_at"),
        sa.Index("ix_starpulse_machine_tasks_seq", "seq"),
        sa.Index("ix_starpulse_machine_tasks_active", "active_at"),
        sa.Index("ix_starpulse_machine_tasks_task_uuid", "task_uuid"),
    )
    criteria = sa.Table(
        "starpulse_task_criteria",
        meta,
        sa.Column("task_uuid", sa.String(), sa.ForeignKey("starpulse_tasks.uuid", ondelete="CASCADE"), primary_key=True),
        sa.Column("kind", sa.String(), primary_key=True),
        sa.Column("n", sa.Integer(), primary_key=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("checked", sa.Boolean(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("task_id", sa.String(), nullable=False),
    )
    return tasks, machine_tasks, criteria


def upgrade() -> None:
    bind = op.get_bind()
    keys = [
        key
        for key in bind.exec_driver_sql("SELECT DISTINCT subject_id FROM starpulse_stream_events WHERE subject_kind = 'task'").scalars()
        if not _UUID.match(key)
    ]
    stamped = _stamped(bind)
    unstamped = [key for key in keys if not _UUID.match(stamped.get(key, ""))]
    if unstamped:
        raise RuntimeError(f"{len(unstamped)} task streams have no UUID stamp, first {sorted(unstamped)[:5]}: run revision 0074 first")
    bind.exec_driver_sql("CREATE TEMP TABLE task_uuid_map (key TEXT PRIMARY KEY, uuid TEXT NOT NULL)")
    if keys:
        bind.exec_driver_sql("INSERT INTO task_uuid_map (key, uuid) VALUES (?, ?)", [(key, stamped[key]) for key in keys])
    bind.exec_driver_sql(
        "UPDATE starpulse_stream_events SET subject_id = (SELECT uuid FROM task_uuid_map WHERE key = subject_id) "
        "WHERE subject_kind = 'task' AND subject_id IN (SELECT key FROM task_uuid_map)"
    )
    bind.exec_driver_sql(
        "INSERT INTO starpulse_stream_events (event_id, subject_kind, subject_id, version, type, schema_version, at, actor, writer, payload) "
        "SELECT lower(hex(randomblob(16))), 'task', m.uuid, "
        "(SELECT max(version) FROM starpulse_stream_events e WHERE e.subject_kind = 'task' AND e.subject_id = m.uuid) + 1, "
        "'TaskKeyed', 1, (SELECT max(at) FROM starpulse_stream_events e WHERE e.subject_kind = 'task' AND e.subject_id = m.uuid), "
        "'operator', 'native-board', json_object('key', m.key) FROM task_uuid_map m"
    )
    op.create_index(
        "ix_starpulse_stream_events_task_key",
        "starpulse_stream_events",
        [sa.text("json_extract(payload, '$.key')")],
        sqlite_where=sa.text("type = 'TaskKeyed'"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_starpulse_machine_events_unnamed", "starpulse_machine_events", ["task"], sqlite_where=sa.text("task_uuid IS NULL"), if_not_exists=True
    )
    if "uuid" not in {column["name"] for column in sa.inspect(bind).get_columns(_RETIRED)}:
        op.add_column(_RETIRED, sa.Column("uuid", sa.String(), nullable=False, server_default=""))
    bind.exec_driver_sql(
        f"UPDATE {_RETIRED} SET uuid = coalesce((SELECT uuid FROM task_uuid_map WHERE key = task), "
        "(SELECT subject_id FROM starpulse_stream_events WHERE type = 'TaskKeyed' AND json_extract(payload, '$.key') = task), '')"
    )
    missing = bind.exec_driver_sql(f"SELECT task FROM {_RETIRED} WHERE uuid = '' ORDER BY task LIMIT 5").scalars().all()
    if missing:
        raise RuntimeError(f"retired tasks {missing} have no task stream to take a UUID from")
    retired = sa.Table(
        _RETIRED,
        sa.MetaData(),
        sa.Column("uuid", sa.String(), primary_key=True),
        sa.Column("task", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("retired_at", sa.Float(), nullable=False),
        sa.Column("milestone", sa.String()),
        sa.Index("ux_starpulse_retired_tasks_task", "task", unique=True),
        sa.Index("ix_starpulse_retired_tasks_retired_at", "retired_at"),
        sa.Index("ix_starpulse_retired_tasks_milestone", "milestone", "task"),
    )
    with op.batch_alter_table(_RETIRED, copy_from=retired, recreate="always"):
        pass
    tables = _derived()
    for table in reversed(tables):
        bind.exec_driver_sql(f"DELETE FROM {table.name}")
    for table in tables:
        with op.batch_alter_table(table.name, copy_from=table, recreate="always"):
            pass
    bind.exec_driver_sql("DROP TABLE task_uuid_map")


def downgrade() -> None:
    raise NotImplementedError("a rewritten stream is restored from the pre-revision backup")
