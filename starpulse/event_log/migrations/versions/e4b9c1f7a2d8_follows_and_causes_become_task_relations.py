"""Move `tasks.follows` and `tasks.caused_by` to typed rows of `task_relations`, and drop both columns.

A value names a task by its key, an alias or its UUID; a cause may instead name a pull request, which is the task that
delivers it. A value that names no other task gets no row: each is logged with the task that held it, and a cause is also
added to its task's description. The release before this one declares the columns, so the drop is marked: a rollback runs
`downgrade`, which writes the related task's key, or the pull request a cause named, back.

Revision ID: e4b9c1f7a2d8
Revises: a3e7c9f1b5d2
"""

import json
import logging
import re
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4b9c1f7a2d8"
down_revision: str | tuple[str, ...] | None = "a3e7c9f1b5d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

logger = logging.getLogger("alembic.runtime.migration")

_PULL = re.compile(r"(?P<repo>[\w.-]+/[\w.-]+)#(?P<number>\d+)")
_DELIVERER = sa.text("SELECT task_id FROM task_links WHERE role = 'delivers' AND ref = :ref")
_INSERT = sa.text(
    "INSERT INTO task_relations (id, task_id, related_task_id, type) VALUES (:id, :task_id, :related_task_id, :type)"
)
_DESCRIBE = sa.text("UPDATE tasks SET description = :description WHERE id = :id")
_REF = re.compile(r"change:github:(?P<repo>[^:]+):(?P<number>\d+)")
_MOVED_CAUSES = sa.text(
    "SELECT r.id, r.task_id, l.ref FROM task_relations AS r "
    "JOIN task_links AS l ON l.task_id = r.related_task_id AND l.role = 'delivers' WHERE r.type = 'CAUSED_BY'"
)
_CAUSE = sa.text("UPDATE tasks SET caused_by = :value WHERE id = :id")


def _task_reference(name: str) -> sa.Column:
    key = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    return sa.Column(name, sa.String(), key, nullable=False)


def _table() -> None:
    op.create_table(
        "task_relations",
        sa.Column("id", sa.String(), primary_key=True),
        _task_reference("task_id"),
        _task_reference("related_task_id"),
        sa.Column("type", sa.String(), nullable=False),
        sa.UniqueConstraint("task_id", "related_task_id", "type"),
        sa.CheckConstraint("type IN ('FOLLOWS', 'CAUSED_BY')", name="ck_task_relations_type"),
        sa.CheckConstraint("task_id != related_task_id", name="ck_task_relations_self"),
    )
    for kind in ("FOLLOWS", "CAUSED_BY"):
        op.create_index(
            f"ux_task_relations_{kind.lower()}",
            "task_relations",
            ["task_id"],
            unique=True,
            sqlite_where=sa.text(f"type = '{kind}'"),
        )
    op.create_index("ix_task_relations_related", "task_relations", ["related_task_id"])


def _relation_id(task_id: str, kind: str, pull: str) -> str:
    """The id of a moved value. A pull request's text is part of it, so `downgrade` can tell it from a task's key."""
    name = ":".join(filter(None, ("task_relations", task_id, kind, pull)))
    return str(uuid.uuid5(uuid.NAMESPACE_URL, name))


def _restore_pulls() -> None:
    """Write back each cause that was moved from a pull request and still names the task that delivered it."""
    db = op.get_bind()
    for row in db.execute(_MOVED_CAUSES).all():
        if (ref := _REF.fullmatch(row.ref)) is None:
            continue
        value = f"{ref['repo']}#{ref['number']}"
        if row.id == _relation_id(row.task_id, "CAUSED_BY", value):
            db.execute(_CAUSE, {"id": row.task_id, "value": value})


def upgrade() -> None:
    db = op.get_bind()
    # a store stamped back for an older revision to run again keeps this one's schema
    if "follows" not in {column["name"] for column in sa.inspect(db).get_columns("tasks")}:
        return
    _table()
    stored = db.execute(
        sa.text("SELECT id, key, aliases, follows, caused_by, description FROM tasks ORDER BY key")
    ).all()
    named = {alias.lower(): row.id for row in stored for alias in json.loads(row.aliases or "[]")}
    named |= {row.key.lower(): row.id for row in stored} | {row.id.lower(): row.id for row in stored}
    rows, unresolved = [], 0
    for row in stored:
        for kind, value in (("FOLLOWS", row.follows), ("CAUSED_BY", row.caused_by)):
            if not value:
                continue
            pull = _PULL.fullmatch(value) if kind == "CAUSED_BY" else None
            if pull:
                related = db.execute(_DELIVERER, {"ref": f"change:github:{pull['repo']}:{pull['number']}"}).scalar()
            else:
                related = named.get(value.lower())
            if related and related != row.id:
                found = _relation_id(row.id, kind, value if pull else "")
                rows.append({"id": found, "task_id": row.id, "related_task_id": related, "type": kind})
                continue
            unresolved += 1
            logger.info("task relations: %s (%s) %s %s: no relation", row.key, row.id, kind.lower(), value)
            if kind == "CAUSED_BY":
                description = f"{row.description}\n\nCaused by: {value}".lstrip()
                db.execute(_DESCRIBE, {"id": row.id, "description": description})
    if rows:
        db.execute(_INSERT, rows)
    logger.info("task relations: %d stored, %d values name no other task", len(rows), unresolved)
    op.drop_index("ix_tasks_follows", table_name="tasks")
    op.drop_column("tasks", "follows")
    op.drop_column("tasks", "caused_by")


def downgrade() -> None:
    op.add_column("tasks", sa.Column("follows", sa.String(), nullable=True))
    op.add_column("tasks", sa.Column("caused_by", sa.String(), nullable=True))
    for column, kind in (("follows", "FOLLOWS"), ("caused_by", "CAUSED_BY")):
        op.execute(
            f"UPDATE tasks SET {column} = (SELECT related.key FROM task_relations AS r "
            f"JOIN tasks AS related ON related.id = r.related_task_id WHERE r.task_id = tasks.id AND r.type = '{kind}')"
        )
    _restore_pulls()
    op.create_index("ix_tasks_follows", "tasks", ["follows"], sqlite_where=sa.text("follows IS NOT NULL"))
    op.drop_table("task_relations")
