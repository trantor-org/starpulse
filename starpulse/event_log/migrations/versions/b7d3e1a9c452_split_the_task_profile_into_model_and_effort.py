"""Hold a task's agent assignment as `model` and `effort`, not one `@agent-<class>-<effort>` string.

The columns are added with their CHECK constraints, each row's `profile` is rewritten into them (`fast`, retired as a
class, reads as `standard` at the same effort; a profile with no effort keeps `effort` NULL; a value naming no class
leaves both NULL), and `profile` is dropped: the revision is marked `renames_or_drops`, so a rollback runs its downgrade.
The History keeps each Event as written; the fold reads a `profile` in one as the two fields. Downgrade rebuilds
`@agent-<model>-<effort>` (`@agent-<model>` with no effort) and drops the two columns: a task that ran on `fast` comes
back as `standard`.

Revision ID: b7d3e1a9c452
Revises: a3f7c1d9e582
"""

import re
from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op
from alembic.operations import BatchOperations

revision: str = "b7d3e1a9c452"
down_revision: str | tuple[str, ...] | None = "a3f7c1d9e582"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_SETS = {
    "model": ("standard", "deep"),
    "effort": ("low", "medium", "high", "xhigh", "max"),
}
_PROFILE = re.compile(rf"@agent-(fast|{'|'.join(_SETS['model'])})(?:-({'|'.join(_SETS['effort'])}))?")


def _quoted(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _rebuild(change: Callable[[BatchOperations], None]) -> None:
    """Rebuild `tasks` around `change`, which SQLite lets only a rebuild make in a constraint; its indexes are made again after."""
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
        change(batch)
    for _, ddl in kept:
        op.execute(ddl)


def upgrade() -> None:
    def expand(batch: BatchOperations) -> None:
        for field, values in _SETS.items():
            batch.add_column(sa.Column(field, sa.String(), nullable=True))
            batch.create_check_constraint(f"ck_tasks_{field}", sa.text(f"{field} IN ({_quoted(values)})"))

    _rebuild(expand)
    bind = op.get_bind()
    for key, profile in bind.execute(sa.text("SELECT id, profile FROM tasks WHERE profile IS NOT NULL")).all():
        if named := _PROFILE.fullmatch(str(profile).strip()):
            model = "standard" if named[1] == "fast" else named[1]
            bind.execute(
                sa.text("UPDATE tasks SET model = :model, effort = :effort WHERE id = :id"),
                {"model": model, "effort": named[2], "id": key},
            )
    _rebuild(lambda batch: batch.drop_column("profile"))


def downgrade() -> None:
    _rebuild(lambda batch: batch.add_column(sa.Column("profile", sa.String(), nullable=True)))
    op.execute(
        sa.text(
            "UPDATE tasks SET profile = '@agent-' || model || CASE WHEN effort IS NULL THEN '' ELSE '-' || effort END "
            "WHERE model IS NOT NULL"
        )
    )

    def contract(batch: BatchOperations) -> None:
        for field in _SETS:
            batch.drop_constraint(f"ck_tasks_{field}", type_="check")
            batch.drop_column(field)

    _rebuild(contract)
