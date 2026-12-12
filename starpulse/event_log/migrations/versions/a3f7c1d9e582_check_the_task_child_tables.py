"""Hold the task child tables' closed-set columns to the values their models' `Literal`s allow, by CHECK constraints.

`task_links.role`, `task_criteria.kind`, `pull_requests.state`, `mergeable` and `checks`, `task_spend.effort` and
`session_tasks.harness` are closed sets in `starpulse.contracts.task_rows` and `starpulse.contracts.harness`; each table
now refuses a value outside its set, as the model does. A stored row outside a set stops the upgrade, which names the
column and its values and changes nothing. Downgrade drops the constraints.

Revision ID: a3f7c1d9e582
Revises: a7c3e9f5b2d1
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3f7c1d9e582"
down_revision: str | tuple[str, ...] | None = "a7c3e9f5b2d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Per table, each column and the values its CHECK allows.
_SETS = {
    "task_links": {"role": ("delivers", "cites", "holds")},
    "task_criteria": {"kind": ("ac", "dod")},
    "pull_requests": {
        "state": ("OPEN", "MERGED", "CLOSED"),
        "mergeable": ("MERGEABLE", "CONFLICTING", "UNKNOWN"),
        "checks": ("pass", "pending", "failing", "none"),
    },
    "task_spend": {"effort": ("", "low", "medium", "high", "xhigh", "max")},
    "session_tasks": {"harness": ("claude-code", "cursor")},
}


def _refuse_outside_the_sets() -> None:
    db = op.get_bind()
    outside = []
    for table, columns in _SETS.items():
        for column, allowed in columns.items():
            marks = ", ".join(f":v{n}" for n in range(len(allowed)))
            found = db.execute(
                sa.text(f'SELECT DISTINCT "{column}" FROM {table} WHERE "{column}" NOT IN ({marks})'),
                {f"v{n}": value for n, value in enumerate(allowed)},
            ).scalars()
            if values := list(found):
                outside.append(f"{table}.{column} holds {values!r}, not one of {allowed!r}")
    if outside:
        raise RuntimeError("a stored row is outside its closed set: " + "; ".join(outside))


def _rebuild(table: str, change: str) -> None:
    """Rebuild `table` with its CHECKs added to its stored definition, or taken out of it: SQLite changes a constraint
    only by a rebuild, and editing the definition's text keeps every other constraint in the order it has. The indexes go
    with the old table and are made again."""
    db = op.get_bind()
    ddl = db.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"), {"t": table}
    ).scalar_one()
    if change == "add":
        checks = [
            f"CONSTRAINT ck_{table}_{column} CHECK ({column} IN ({', '.join(map(repr, allowed))}))"
            for column, allowed in _SETS[table].items()
        ]
        ddl = ddl.rstrip().removesuffix(")").rstrip() + ",\n\t" + ",\n\t".join(checks) + "\n)"
    else:
        ddl = re.sub(rf",\s*CONSTRAINT ck_{table}_\w+ CHECK \([^\n]*\)", "", ddl)
    indexes = (
        db.execute(
            sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :t AND sql IS NOT NULL"),
            {"t": table},
        )
        .scalars()
        .all()
    )
    new = f"{table}_new"
    op.execute(re.sub(r'^CREATE TABLE "?\w+"?', f'CREATE TABLE "{new}"', ddl))
    op.execute(f'INSERT INTO "{new}" SELECT * FROM "{table}"')
    op.execute(f'DROP TABLE "{table}"')
    op.execute(f'ALTER TABLE "{new}" RENAME TO "{table}"')
    for index in indexes:
        op.execute(index)


def upgrade() -> None:
    _refuse_outside_the_sets()
    for table in _SETS:
        _rebuild(table, "add")


def downgrade() -> None:
    for table in _SETS:
        _rebuild(table, "drop")
