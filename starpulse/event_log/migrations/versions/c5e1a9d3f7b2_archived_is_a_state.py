"""A Task's state alone says it is archived: drop `tasks.archived` and the `retired_tasks` table.

Each archived Task outside Done enters the Board machine's final state, keeping its lane as `previous`; an archived Done
Task keeps Done, and `archived_at` stays on both. A Task archived with no `archived_at` takes its last change as the
archive time, so the live indexes can lead with "never archived". The retired tasks' text is dropped with their table:
every retired task is a row of `tasks`. Downgrade restores the flag from `archived_at` and the lane from `previous`, and
recreates `retired_tasks` empty.

Revision ID: c5e1a9d3f7b2
Revises: e4c1a9f7b260
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5e1a9d3f7b2"
down_revision: str | tuple[str, ...] | None = "e4c1a9f7b260"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_BOARD = "Board"
_DROPPED = (
    "ix_tasks_live_id",
    "ix_tasks_live_state",
    "ix_tasks_live_milestone",
    "ix_tasks_live_assignee",
    "ix_tasks_archived_at",
    "ix_tasks_live_set",
    "ix_tasks_archived_updated",
    "ix_tasks_archived_milestone",
)


def _indexes(live: str, archived: str, set_columns: str, tail: str = "") -> tuple[str, ...]:
    return (
        f'CREATE INDEX ix_tasks_live_id ON tasks ("key") WHERE {live}',
        f"CREATE INDEX ix_tasks_live_state ON tasks (state_id, key) WHERE {live}",
        f"CREATE INDEX ix_tasks_live_milestone ON tasks (milestone_id) WHERE {live}",
        f"CREATE INDEX ix_tasks_live_assignee ON tasks (assignee) WHERE {live}",
        f"CREATE INDEX ix_tasks_archived_at ON tasks (archived_at) WHERE {archived}",
        f"CREATE INDEX ix_tasks_live_set ON tasks ({set_columns}) WHERE {live}",
        f'CREATE INDEX ix_tasks_archived_updated ON tasks (updated_at DESC, "key", labels, title, state_id, entered_at{tail}) WHERE {archived}',
        f'CREATE INDEX ix_tasks_archived_milestone ON tasks (milestone_id, updated_at DESC, "key"{tail}) WHERE {archived}',
    )


def _final(bind: sa.Connection) -> tuple[str, str] | None:
    """The id and label of the state the Board machine declares final, its row taking the role `final` when it lacks it;
    None when the machine declares none."""
    document = bind.execute(
        sa.text(
            "SELECT v.document FROM machine_versions v JOIN machine_active a ON a.machine_version_id = v.id "
            "WHERE a.machine = :name"
        ),
        {"name": _BOARD},
    ).scalar()
    document = json.loads(document) if isinstance(document, str) else document
    declared = (document or {}).get("states", {})
    key = next((key for key, body in declared.items() if (body or {}).get("final")), None)
    found = bind.execute(
        sa.text(
            "SELECT s.id FROM machine_states s JOIN machines m ON m.id = s.machine_id WHERE m.name = :name AND s.key = :key"
        ),
        {"name": _BOARD, "key": key},
    ).scalar()
    if found is None:
        return None
    bind.execute(sa.text("UPDATE machine_states SET role = 'final' WHERE id = :id AND role IS NULL"), {"id": found})
    return found, (declared[key] or {}).get("label", key)


def upgrade() -> None:
    bind = op.get_bind()
    for name in _DROPPED:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    op.execute("UPDATE tasks SET archived_at = updated_at WHERE archived = 1 AND archived_at IS NULL")
    if (final := _final(bind)) is not None:
        bind.execute(
            sa.text(
                "UPDATE tasks SET previous = state, previous_id = state_id, state = :label, state_id = :id, "
                "entered_at = archived_at WHERE archived = 1 AND lower(state) NOT IN ('done', 'completed') "
                "AND coalesce(state_id, '') NOT IN (SELECT id FROM machine_states WHERE role IN ('done', 'final'))"
            ),
            {"id": final[0], "label": final[1]},
        )
    op.execute("ALTER TABLE tasks DROP COLUMN archived")
    for statement in _indexes(
        "archived_at IS NULL", "archived_at IS NOT NULL", "archived_at, state_id, updated_at", ", archived_at"
    ):
        op.execute(statement)
    op.drop_table("retired_tasks")


def _drop_default(bind: sa.Connection) -> None:
    """The column the downgrade adds held no default before: SQLite adds a NOT NULL column only with one, and takes
    it off by rewriting the table's stored SQL, which changes no row (the ALTER TABLE documentation's own way)."""
    if bind.dialect.name != "sqlite":
        op.execute("ALTER TABLE tasks ALTER COLUMN archived DROP DEFAULT")
        return
    version = bind.exec_driver_sql("PRAGMA schema_version").scalar_one()
    bind.exec_driver_sql("PRAGMA writable_schema = ON")
    bind.exec_driver_sql(
        "UPDATE sqlite_master SET sql = replace(sql, 'archived BOOLEAN NOT NULL DEFAULT 0', 'archived BOOLEAN NOT NULL') "
        "WHERE type = 'table' AND name = 'tasks'"
    )
    bind.exec_driver_sql(f"PRAGMA schema_version = {int(version) + 1}")
    bind.exec_driver_sql("PRAGMA writable_schema = OFF")


def downgrade() -> None:
    bind = op.get_bind()
    op.create_table(
        "retired_tasks",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("retired_at", sa.Float(), nullable=False),
        sa.Column("milestone_id", sa.String()),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ux_retired_tasks_task", "retired_tasks", ["key"], unique=True)
    op.create_index("ix_retired_tasks_retired_at", "retired_tasks", ["retired_at"])
    op.create_index("ix_retired_tasks_milestone", "retired_tasks", ["milestone_id", "key"])
    for name in _DROPPED:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    op.execute("ALTER TABLE tasks ADD COLUMN archived BOOLEAN NOT NULL DEFAULT 0")
    op.execute(
        "UPDATE tasks SET archived = (archived_at IS NOT NULL)"
    )  # every row holds its own value before the default goes
    _drop_default(bind)
    if (final := _final(bind)) is not None:
        bind.execute(
            sa.text(
                "UPDATE tasks SET state = previous, state_id = previous_id, previous = state, previous_id = state_id "
                "WHERE state_id = :id AND previous != ''"
            ),
            {"id": final[0]},
        )
    for statement in _indexes("archived = 0", "archived = 1", "archived, state_id, updated_at"):
        op.execute(statement)
