"""Hold `tasks.type`, `tasks.priority`, `tasks.impact`, `tasks.urgency` and `tasks.tier` to the sets the Task model allows.

A retired type becomes the one that replaced it (feature and enhancement story; task, docs, refactor, perf, execute and
the empty type chore; fix and Bug bug; validation check), any other type outside the enum chore, and an empty or
unknown priority, impact, urgency or tier none: `priority` takes NULL now. The History keeps each Event as written; the
fold reads the same way. Downgrade drops the constraints and keeps the remapped values; an unset priority reads as ''.

Revision ID: a3f7c1e9b5d2
Revises: d4a9c2e7b153
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3f7c1e9b5d2"
down_revision: str | tuple[str, ...] | None = "d4a9c2e7b153"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TYPES = ("spike", "story", "bug", "chore", "incident", "check", "retro")
_RETIRED = {
    "feature": "story",
    "enhancement": "story",
    "task": "chore",
    "docs": "chore",
    "refactor": "chore",
    "perf": "chore",
    "execute": "chore",
    "fix": "bug",
    "validation": "check",
}
_SETS = {
    "type": _TYPES,
    "priority": ("urgent", "high", "medium", "low"),
    "impact": ("high", "medium", "low"),
    "urgency": ("high", "medium", "low"),
    "tier": ("regression", "bug", "leverage", "standard", "decide"),
}


def _quoted(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _remap() -> None:
    """Rewrite each row's five fields to a member of its set: by the lower-cased, trimmed spelling it holds."""
    retired = " ".join(f"WHEN '{old}' THEN '{new}'" for old, new in _RETIRED.items())
    op.execute(
        sa.text(
            f"UPDATE tasks SET type = CASE WHEN lower(trim(type)) IN ({_quoted(_TYPES)}) THEN lower(trim(type)) "
            f"ELSE CASE lower(trim(type)) {retired} ELSE 'chore' END END"
        )
    )
    for field in ("priority", "impact", "urgency", "tier"):
        op.execute(
            sa.text(
                f"UPDATE tasks SET {field} = CASE WHEN lower(trim({field})) IN ({_quoted(_SETS[field])}) "
                f"THEN lower(trim({field})) END WHERE {field} IS NOT NULL"
            )
        )


def _rebuild(*, nullable: bool, checks: str | None) -> None:
    """Rebuild `tasks` with `priority` nullable or not and the five checks added, dropped or left, which SQLite lets only
    a rebuild change; its indexes are made again after."""
    kept = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'tasks' AND sql IS NOT NULL"
            )
        )
        .all()
    )
    for name, _ in kept:
        op.drop_index(name)
    with op.batch_alter_table("tasks", recreate="always") as batch:
        batch.alter_column("priority", existing_type=sa.String(), nullable=nullable)
        for field, values in _SETS.items():
            if checks == "add":
                batch.create_check_constraint(f"ck_tasks_{field}", sa.text(f"{field} IN ({_quoted(values)})"))
            elif checks == "drop":
                batch.drop_constraint(f"ck_tasks_{field}", type_="check")
    for _, ddl in kept:
        op.execute(ddl)


def upgrade() -> None:
    _rebuild(nullable=True, checks=None)  # the remap sets an unset priority NULL, which the column must then take
    _remap()
    _rebuild(nullable=True, checks="add")


def downgrade() -> None:
    _rebuild(nullable=True, checks="drop")
    op.execute(sa.text("UPDATE tasks SET priority = '' WHERE priority IS NULL"))
    _rebuild(nullable=False, checks=None)
