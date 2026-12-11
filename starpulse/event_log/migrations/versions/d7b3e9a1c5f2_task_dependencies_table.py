"""A task's dependencies become rows of `task_dependencies`, and `tasks.dependencies` is dropped.

Each key in a task's list is resolved, in any case, to the id of the task with that key, or of the one listing it as an
alias; each pair is written once, numbered in the order the list gave. A key that names no task stops the migration,
naming it, since a dependency left out lets its task start before what it waits on. Downgrade writes each task's list
back from its rows.

Revision ID: d7b3e9a1c5f2
Revises: e7b3a9c1d584
"""

import json
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7b3e9a1c5f2"
down_revision: str | tuple[str, ...] | None = "e7b3a9c1d584"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_TABLE = "task_dependencies"
_SHOWN = 10


def _id(task: str, target: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{_TABLE}:{task}:{target}"))


def _names(bind: sa.Connection) -> dict[str, str]:
    """The id of each task by each name it answers to, lower-cased: an alias never replaces a key."""
    named: dict[str, str] = {}
    for task, aliases in bind.execute(sa.text("SELECT id, aliases FROM tasks WHERE aliases != '[]'")):
        named |= {alias.lower(): task for alias in json.loads(aliases)}
    named |= {key.lower(): task for task, key in bind.execute(sa.text("SELECT id, key FROM tasks"))}
    return named


def upgrade() -> None:
    bind = op.get_bind()
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("depends_on_task_id", sa.String(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        sa.ForeignKeyConstraint(
            ["depends_on_task_id"], ["tasks.id"], ondelete="CASCADE", deferrable=True, initially="DEFERRED"
        ),
        sa.UniqueConstraint("task_id", "depends_on_task_id"),
    )
    op.create_index("ix_task_dependencies_depends_on", _TABLE, ["depends_on_task_id"])
    names, rows, lost = _names(bind), [], []
    for task, key, listed in bind.execute(
        sa.text("SELECT id, key, dependencies FROM tasks WHERE dependencies != '[]'")
    ):
        targets: dict[str, None] = {}
        for name in json.loads(listed):
            if (target := names.get(name.lower())) is None:
                lost.append(f"{key} -> {name}")
            elif target != task:
                targets[target] = None
        rows += [
            {"id": _id(task, target), "task_id": task, "depends_on_task_id": target, "n": n}
            for n, target in enumerate(targets)
        ]
    if lost:
        shown = ", ".join(lost[:_SHOWN]) + (" ..." if len(lost) > _SHOWN else "")
        raise RuntimeError(f"{len(lost)} dependencies name no task, so none is copied: {shown}")
    if rows:
        bind.execute(
            sa.text(
                f"INSERT INTO {_TABLE} (id, task_id, depends_on_task_id, n) VALUES (:id, :task_id, :depends_on_task_id, :n)"
            ),
            rows,
        )
    op.drop_index("ix_tasks_dependents", table_name="tasks")
    op.execute("ALTER TABLE tasks DROP COLUMN dependencies")


def downgrade() -> None:
    op.add_column("tasks", sa.Column("dependencies", sa.JSON(), nullable=False, server_default="[]"))
    op.execute(
        "UPDATE tasks SET dependencies = coalesce((SELECT json_group_array(target.key ORDER BY d.n) "
        f"FROM {_TABLE} AS d JOIN tasks AS target ON target.id = d.depends_on_task_id WHERE d.task_id = tasks.id), '[]')"
    )
    op.drop_table(_TABLE)
    # the column came back with a default the earlier schema never had, which SQLite lets only a rebuild remove; its
    # indexes, partial ones among them, are made again after
    kept = op.get_bind().execute(
        sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'tasks' AND sql IS NOT NULL")
    )
    kept = kept.all()
    for name, _ in kept:
        op.drop_index(name)
    with op.batch_alter_table("tasks", recreate="always") as batch:
        batch.alter_column("dependencies", existing_type=sa.JSON(), existing_nullable=False, server_default=None)
    for _, ddl in kept:
        op.execute(ddl)
    op.create_index(
        "ix_tasks_dependents", "tasks", ["key", "dependencies"], sqlite_where=sa.text("dependencies != '[]'")
    )
