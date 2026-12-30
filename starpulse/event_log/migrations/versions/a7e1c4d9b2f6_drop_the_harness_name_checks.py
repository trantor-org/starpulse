"""No table holds a list of harness names: the write that binds a session refuses a harness with no adapter.

`session_tasks`, `harness_config` and `scheduler_settings` are each made again from their own declaration less the
harness CHECK, every row and index kept. The rest of the text stays as written, since older revisions' downgrades edit
it. A rollback leaves the checks off, which the release before ignores: it writes its own two harnesses only.

Revision ID: a7e1c4d9b2f6
Revises: c4f7a1d9e2b6
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7e1c4d9b2f6"
down_revision: str | tuple[str, ...] | None = "c4f7a1d9e2b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    for table in ("session_tasks", "harness_config", "scheduler_settings"):
        declared = bind.execute(
            sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"), {"t": table}
        ).scalar_one()
        if f"ck_{table}_harness" not in declared:
            continue  # a rollback past this revision left it off
        kept = [
            sql
            for (sql,) in bind.execute(
                sa.text(
                    "SELECT sql FROM sqlite_master WHERE tbl_name = :t AND type IN ('index', 'trigger') AND sql IS NOT NULL"
                ),
                {"t": table},
            )
        ]
        ddl, cut = re.subn(rf",\s*CONSTRAINT ck_{table}_harness CHECK \(harness IN \([^)]*\)\)", "", declared)
        assert cut == 1, f"{table} is not declared as this revision expects"
        ddl, named = re.subn(rf'^CREATE TABLE "?{table}"?', f'CREATE TABLE "{table}__rebuilt"', ddl, count=1)
        assert named == 1, f"{table} has no CREATE TABLE of its own name"
        op.execute(sa.text(ddl))
        op.execute(sa.text(f'INSERT INTO "{table}__rebuilt" SELECT * FROM "{table}"'))  # noqa: S608
        op.execute(sa.text(f'DROP TABLE "{table}"'))
        op.execute(sa.text(f'ALTER TABLE "{table}__rebuilt" RENAME TO "{table}"'))
        for sql in kept:
            op.execute(sa.text(sql))


def downgrade() -> None:
    """Leave them off: putting one back would fail on a row a newer harness wrote."""
