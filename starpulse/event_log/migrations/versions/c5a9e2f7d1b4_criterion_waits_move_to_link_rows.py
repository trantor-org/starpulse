"""Move each `TASK-N#K` in `tasks.dependency_needs` to a `task_criterion_waits` row naming the criterion, and drop the
column.

A dependency with a need naming no criterion gets no row, so it waits on the whole task; the count is logged. The release
before this one declares the column, so the drop is marked: a rollback runs `downgrade`, which writes the needs back.

Revision ID: c5a9e2f7d1b4
Revises: e8b3f5a1c9d4
"""

import logging
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5a9e2f7d1b4"
down_revision: str | tuple[str, ...] | None = "e8b3f5a1c9d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

logger = logging.getLogger("alembic.runtime.migration")

#: The dependency of the waiting task on the task a need names, by its key or an alias, and the criterion it numbers.
_FOUND = sa.text(
    "SELECT d.id, c.id FROM task_dependencies AS d JOIN tasks AS target ON target.id = d.depends_on_task_id"
    " LEFT JOIN task_criteria AS c ON c.task_id = target.id AND c.kind = 'ac' AND c.n = :n"
    " WHERE d.task_id = :task AND (lower(target.key) = lower(:key)"
    " OR EXISTS (SELECT 1 FROM json_each(target.aliases) AS alias WHERE lower(alias.value) = lower(:key)))"
)
_LINK = sa.text(
    "INSERT INTO task_criterion_waits (id, task_dependency_id, task_criterion_id) VALUES (:id, :dependency, :criterion)"
)


def upgrade() -> None:
    op.create_table(
        "task_criterion_waits",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "task_dependency_id", sa.String(), sa.ForeignKey("task_dependencies.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "task_criterion_id", sa.String(), sa.ForeignKey("task_criteria.id", ondelete="CASCADE"), nullable=False
        ),
        sa.UniqueConstraint("task_dependency_id", "task_criterion_id"),
    )
    op.create_index("ix_task_criterion_waits_criterion", "task_criterion_waits", ["task_criterion_id"])
    db = op.get_bind()
    links: set[tuple[str, str]] = set()
    whole: set[str] = set()
    unread = 0
    stored = db.execute(sa.text("SELECT t.id, need.value FROM tasks AS t, json_each(t.dependency_needs) AS need")).all()
    for task, need in stored:
        key, _, number = need.partition("#")
        found = db.execute(_FOUND, {"task": task, "key": key, "n": number}).first()
        if found is None:  # no dependency of the task is on it: the need held nothing back
            unread += 1
        elif found[1] is None:
            whole.add(found[0])
        else:
            links.add((found[0], found[1]))
    for dependency, criterion in sorted(links):
        if dependency not in whole:
            row = str(uuid.uuid5(uuid.NAMESPACE_URL, f"task_criterion_waits:{dependency}:{criterion}"))
            db.execute(_LINK, {"id": row, "dependency": dependency, "criterion": criterion})
    logger.info(
        "criterion waits: %d stored, %d dependencies name no criterion and wait on the whole task, %d name no dependency",
        len(stored),
        len(whole),
        unread,
    )
    op.drop_column("tasks", "dependency_needs")


def downgrade() -> None:
    op.add_column("tasks", sa.Column("dependency_needs", sa.JSON(), nullable=False, server_default="[]"))
    op.execute(
        "UPDATE tasks SET dependency_needs = (SELECT json_group_array(target.key || '#' || c.n ORDER BY d.n, c.n)"
        " FROM task_dependencies AS d JOIN tasks AS target ON target.id = d.depends_on_task_id"
        " JOIN task_criterion_waits AS w ON w.task_dependency_id = d.id"
        " JOIN task_criteria AS c ON c.id = w.task_criterion_id WHERE d.task_id = tasks.id)"
    )
    op.drop_table("task_criterion_waits")
