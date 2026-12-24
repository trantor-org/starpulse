"""Move every wait of a task into `task_waits`: each `task_dependencies` row with its criterion links, and each `event`
and `milestone` entry of `tasks.start_criteria`, kept at the position it was written in.

The release before reads waits from the old places alone, so the move is marked: a switch holds the old workers while
it runs, and a rollback runs `downgrade`, which writes the waits as they stand back where that release reads them. The
old tables stay, read and written by nothing.

Revision ID: b9d3f6a1c8e4
Revises: a4f7c2e9b6d1
"""

import json
import uuid
from collections.abc import Sequence
from itertools import groupby

import sqlalchemy as sa
from alembic import op

revision: str = "b9d3f6a1c8e4"
down_revision: str | tuple[str, ...] | None = "a4f7c2e9b6d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_WAITS = ("event", "milestone")
_ENTRY = sa.text(
    "INSERT INTO task_waits (id, task_id, kind, n, met, entry) VALUES (:id, :task, :kind, :n, :met, :entry)"
)
_SET = sa.text("UPDATE tasks SET start_criteria = :entries WHERE id = :task")


def _task(name: str, nullable: bool) -> sa.Column:
    target = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    return sa.Column(name, sa.String(), target, nullable=nullable)


def _listed(stored: str | None) -> list:
    entries = json.loads(stored or "[]")
    return entries if isinstance(entries, list) else []


def _is_wait(entry: object) -> bool:
    return isinstance(entry, dict) and entry.get("kind") in _WAITS


def upgrade() -> None:
    op.create_table(
        "task_waits",
        sa.Column("id", sa.String(), primary_key=True),
        _task("task_id", nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("met", sa.Boolean(), nullable=False, server_default=sa.false()),
        _task("depends_on_task_id", nullable=True),
        sa.Column("dependency_kind", sa.String(), nullable=False, server_default="task"),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("entry", sa.JSON(), nullable=True),
        sa.UniqueConstraint("task_id", "depends_on_task_id"),
        sa.CheckConstraint("(kind = 'task') = (depends_on_task_id IS NOT NULL)", name="ck_task_waits_target"),
    )
    op.create_index("ix_task_waits_depends_on", "task_waits", ["depends_on_task_id"])
    op.create_table(
        "task_wait_criteria",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("task_wait_id", sa.String(), sa.ForeignKey("task_waits.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "task_criterion_id", sa.String(), sa.ForeignKey("task_criteria.id", ondelete="CASCADE"), nullable=False
        ),
        sa.UniqueConstraint("task_wait_id", "task_criterion_id"),
    )
    op.create_index("ix_task_wait_criteria_criterion", "task_wait_criteria", ["task_criterion_id"])
    op.execute(
        "INSERT INTO task_waits (id, task_id, kind, n, met, depends_on_task_id, dependency_kind, source)"
        " SELECT id, task_id, 'task', n, done, depends_on_task_id, kind, source FROM task_dependencies"
    )
    op.execute(
        "INSERT INTO task_wait_criteria (id, task_wait_id, task_criterion_id)"
        " SELECT id, task_dependency_id, task_criterion_id FROM task_criterion_waits"
    )
    db = op.get_bind()
    for task, stored in db.execute(sa.text("SELECT id, start_criteria FROM tasks")).all():
        entries = _listed(stored)
        waits = [
            {
                "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"task_waits:{task}:{n}")),
                "task": task,
                "kind": entry["kind"],
                "n": n,
                "met": bool(entry.get("met")),
                "entry": json.dumps(entry),
            }
            for n, entry in enumerate(entries)
            if _is_wait(entry)
        ]
        if waits:
            db.execute(_ENTRY, waits)
            db.execute(_SET, {"task": task, "entries": json.dumps([each for each in entries if not _is_wait(each)])})


def downgrade() -> None:
    op.execute("DELETE FROM task_criterion_waits")
    op.execute("DELETE FROM task_dependencies")
    op.execute(
        "INSERT INTO task_dependencies (id, task_id, depends_on_task_id, n, done, kind, source)"
        " SELECT id, task_id, depends_on_task_id, n, met, dependency_kind, source FROM task_waits"
        " WHERE depends_on_task_id IS NOT NULL"
    )
    op.execute(
        "INSERT INTO task_criterion_waits (id, task_dependency_id, task_criterion_id)"
        " SELECT id, task_wait_id, task_criterion_id FROM task_wait_criteria"
    )
    db = op.get_bind()
    found = db.execute(
        sa.text(
            "SELECT w.task_id, w.n, w.entry, t.start_criteria FROM task_waits AS w JOIN tasks AS t ON t.id = w.task_id"
            " WHERE w.depends_on_task_id IS NULL ORDER BY w.task_id, w.n"
        )
    ).all()
    for task, rows in groupby(found, key=lambda row: row.task_id):
        held = list(rows)
        entries = [each for each in _listed(held[0].start_criteria) if not _is_wait(each)]
        for row in held:  # ascending, so each lands back at the position it was written in
            entries.insert(row.n, json.loads(row.entry))
        db.execute(_SET, {"task": task, "entries": json.dumps(entries)})
    op.drop_table("task_wait_criteria")
    op.drop_table("task_waits")
