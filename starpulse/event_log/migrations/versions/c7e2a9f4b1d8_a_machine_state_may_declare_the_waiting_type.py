"""A machine state's `role` column holds `waiting`, the type of the state a task waits in.

`machine_states` is made again with `ck_machine_states_role` allowing `waiting`, every row and index kept. A downgrade
leaves a waiting state with no type, as it was before.

Revision ID: c7e2a9f4b1d8
Revises: e8a3c6f1d9b7
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7e2a9f4b1d8"
down_revision: str | tuple[str, ...] | None = "e8a3c6f1d9b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "machine_states"
_ROLES = "'initial', 'final', 'ready', 'working', 'review', 'attention', 'done'"
_CHECK = "CHECK (role IN ({}))"


def _rebuild(old: str, new: str) -> None:
    """Replace `machine_states` with the same table whose role check lists `new` for `old`, its rows and indexes kept."""
    bind = op.get_bind()
    ddl = bind.execute(sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"), {"t": _TABLE})
    declared = ddl.scalar_one()
    assert declared.count(_CHECK.format(old)) == 1, f"{_TABLE} is not declared as this revision expects"
    kept = bind.execute(
        sa.text(
            "SELECT sql FROM sqlite_master WHERE tbl_name = :t AND type IN ('index', 'trigger') AND sql IS NOT NULL"
        ),
        {"t": _TABLE},
    ).scalars()
    kept = list(kept)
    made = declared.replace(_CHECK.format(old), _CHECK.format(new))
    op.execute(sa.text(re.sub(rf'^CREATE TABLE "?{_TABLE}"?', f'CREATE TABLE "{_TABLE}__rebuilt"', made, count=1)))
    op.execute(sa.text(f'INSERT INTO "{_TABLE}__rebuilt" SELECT * FROM {_TABLE}'))
    op.execute(sa.text(f"DROP TABLE {_TABLE}"))
    op.execute(sa.text(f'ALTER TABLE "{_TABLE}__rebuilt" RENAME TO {_TABLE}'))
    for sql in kept:
        op.execute(sa.text(sql))


def upgrade() -> None:
    _rebuild(_ROLES, f"{_ROLES}, 'waiting'")


def downgrade() -> None:
    op.execute(sa.text(f"UPDATE {_TABLE} SET role = NULL WHERE role = 'waiting'"))
    _rebuild(f"{_ROLES}, 'waiting'", _ROLES)
