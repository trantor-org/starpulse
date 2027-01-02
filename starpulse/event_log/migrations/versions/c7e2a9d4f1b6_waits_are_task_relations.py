"""Move each wait of `task_waits` into `task_relations`, typed by what it waits on and holding when it stopped holding
its Task back, and drop `task_waits`.

A link stays as it is, with no release time. A wait on a Task that is met was released when that Task finished, one on an
event when its own Task last changed, and one on a milestone when the milestone closed, met or not; no other wait is
released. A wait on a milestone an earlier prune deleted is first marked met, as that milestone had closed and no save
could read when. Triggers then release a dependency on a milestone as the milestone closes, and hold its Task again when the
milestone reopens. The release before this one reads `task_waits`, so the drop is marked: a rollback runs `downgrade`,
which fills the table again from the rows.

Revision ID: c7e2a9d4f1b6
Revises: b5d8f2a7c1e4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7e2a9d4f1b6"
down_revision: str | tuple[str, ...] | None = "b5d8f2a7c1e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_HOLDING = "('DEPENDS_ON_TASK', 'DEPENDS_ON_EVENT', 'DEPENDS_ON_MILESTONE')"
#: The release time of a met wait whose Task rows give none, so it never reads as blocking.
_EPOCH = "1970-01-01 00:00:00.000000"
#: A pruned key is no stored milestone's and no higher than the highest a prune deleted.
_PRUNED = """UPDATE task_waits SET met = 1, entry = json_set(entry, '$.met', json('true'))
    WHERE kind = 'milestone' AND NOT met AND lower(entry ->> 'subject') GLOB 'm-[0-9]*'
    AND CAST(substr(entry ->> 'subject', 3) AS INTEGER) <= (SELECT last_number FROM task_counters WHERE prefix = 'm')
    AND NOT EXISTS (SELECT 1 FROM milestones m WHERE lower(m."key") = lower(task_waits.entry ->> 'subject'))"""
_WAITS = f"""INSERT INTO _merged_relations
    (id, task_id, related_task_id, type, n, released_on, dependency_kind, source, entry)
    SELECT w.id, w.task_id, w.depends_on_task_id, 'DEPENDS_ON_' || upper(w.kind), w.n,
    CASE w.kind
        WHEN 'task' THEN CASE WHEN w.met THEN coalesce(d.completed_on, d.archived_on, d.updated_on, '{_EPOCH}') END
        WHEN 'event' THEN CASE WHEN w.met THEN coalesce(t.updated_on, '{_EPOCH}') END
        ELSE coalesce(m.closed_on, CASE WHEN w.met THEN coalesce(t.updated_on, '{_EPOCH}') END)
    END,
    w.dependency_kind, w.source, w.entry
    FROM task_waits w LEFT JOIN tasks t ON t.id = w.task_id LEFT JOIN tasks d ON d.id = w.depends_on_task_id
    LEFT JOIN milestones m ON w.kind = 'milestone' AND lower(m."key") = lower(w.entry ->> 'subject')"""
_RELEASES = "tg_milestone_close_releases"
_RELEASED_AS_WRITTEN = "tg_relation_of_a_closed_milestone_released"
_TRIGGERS = {
    _RELEASES: (
        "AFTER UPDATE OF closed_on ON milestones WHEN (old.closed_on IS NULL) != (new.closed_on IS NULL) BEGIN "
        "UPDATE task_relations SET released_on = new.closed_on WHERE type = 'DEPENDS_ON_MILESTONE' "
        "AND lower(entry ->> 'subject') = lower(new.\"key\") "
        "AND (released_on IS NULL) = (new.closed_on IS NOT NULL) "
        # an entry marked met stays released, whatever its milestone does after
        "AND (new.closed_on IS NOT NULL OR NOT coalesce(entry ->> 'met', 0)); END"
    ),
    _RELEASED_AS_WRITTEN: (
        "AFTER INSERT ON task_relations WHEN new.type = 'DEPENDS_ON_MILESTONE' AND new.released_on IS NULL BEGIN "
        "UPDATE task_relations SET released_on = "
        "(SELECT closed_on FROM milestones WHERE lower(\"key\") = lower(new.entry ->> 'subject')) "
        "WHERE id = new.id; END"
    ),
}


def _end(name: str, nullable: bool) -> sa.Column:
    end = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    return sa.Column(name, sa.String(), end, nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "_merged_relations",
        sa.Column("id", sa.String(), primary_key=True),
        _end("task_id", False),
        _end("related_task_id", True),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=True),
        sa.Column("released_on", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dependency_kind", sa.String(), nullable=False, server_default="task"),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("entry", sa.JSON(), nullable=True),
        sa.UniqueConstraint("task_id", "related_task_id", "type"),
        sa.CheckConstraint("(related_task_id IS NULL) != (entry IS NULL)", name="ck_task_relations_target"),
        sa.CheckConstraint("task_id != related_task_id", name="ck_task_relations_self"),
    )
    op.execute(
        "INSERT INTO _merged_relations (id, task_id, related_task_id, type) "
        "SELECT id, task_id, related_task_id, type FROM task_relations"
    )
    op.execute(_PRUNED)
    op.execute(_WAITS)
    _replace("task_waits", "task_relations", "_merged_relations")
    _link_indexes()
    op.create_index("ix_task_relations_related", "task_relations", ["related_task_id"])
    op.create_index(
        "ix_task_relations_milestone",
        "task_relations",
        [sa.text("lower(entry ->> 'subject')")],
        sqlite_where=sa.text("type = 'DEPENDS_ON_MILESTONE'"),
    )
    db = op.get_bind()
    for name, body in _TRIGGERS.items():
        db.exec_driver_sql(f"CREATE TRIGGER {name} {body}")


def downgrade() -> None:
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.create_table(
        "_old_waits",
        sa.Column("id", sa.String(), primary_key=True),
        _end("task_id", False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("met", sa.Boolean(create_constraint=False), nullable=False, server_default=sa.false()),
        _end("depends_on_task_id", True),
        sa.Column("dependency_kind", sa.String(), nullable=False, server_default="task"),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("entry", sa.JSON(), nullable=True),
        sa.UniqueConstraint("task_id", "depends_on_task_id"),
        sa.CheckConstraint("(kind = 'task') = (depends_on_task_id IS NOT NULL)", name="ck_task_waits_target"),
    )
    # a wait on an entry was met as its entry said, whatever its milestone did
    op.execute(
        "INSERT INTO _old_waits SELECT id, task_id, lower(substr(type, 12)), n, "
        "CASE WHEN entry IS NULL THEN released_on IS NOT NULL ELSE coalesce(entry ->> 'met', 0) END, "
        f"related_task_id, dependency_kind, source, entry FROM task_relations WHERE type IN {_HOLDING}"
    )
    op.create_table(
        "_old_relations",
        sa.Column("id", sa.String(), primary_key=True),
        _end("task_id", False),
        _end("related_task_id", False),
        sa.Column("type", sa.String(), nullable=False),
        sa.UniqueConstraint("task_id", "related_task_id", "type"),
        sa.CheckConstraint("type IN ('FOLLOWS', 'CAUSED_BY')", name="ck_task_relations_type"),
        sa.CheckConstraint("task_id != related_task_id", name="ck_task_relations_self"),
    )
    op.execute(
        "INSERT INTO _old_relations SELECT id, task_id, related_task_id, type FROM task_relations "
        "WHERE type IN ('FOLLOWS', 'CAUSED_BY')"
    )
    _replace("task_relations", "task_waits", "_old_waits")
    op.create_index("ix_task_waits_depends_on", "task_waits", ["depends_on_task_id"])
    op.rename_table("_old_relations", "task_relations")
    _link_indexes()
    op.create_index("ix_task_relations_related", "task_relations", ["related_task_id"])


def _replace(referenced: str, name: str, built: str) -> None:
    """Put the table `built` under `name` and drop `referenced`, the table `task_wait_criteria` refers to. The rename
    comes first: SQLite then points those rows at `name`, whatever table holds that name after."""
    op.execute(f"DROP TABLE IF EXISTS {name}")
    op.rename_table(referenced, name)
    op.drop_table(name)
    op.rename_table(built, name)


def _link_indexes() -> None:
    for kind in ("FOLLOWS", "CAUSED_BY"):
        op.create_index(
            f"ux_task_relations_{kind.lower()}",
            "task_relations",
            ["task_id"],
            unique=True,
            sqlite_where=sa.text(f"type = '{kind}'"),
        )
