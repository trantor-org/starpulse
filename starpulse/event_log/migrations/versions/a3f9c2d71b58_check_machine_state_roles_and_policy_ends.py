"""Hold `machine_states.role` and `policy_states.end` to the values their row models' `Literal`s allow, by CHECK constraints.

A state's role is a `MachineStateRole` and a policy state's end a `PolicyEnd`, both in `starpulse.contracts.store_rows`;
the tables now refuse a value outside them, as the models do. A stored row already holds only those values (a role
may be NULL), so no row changes. Downgrade drops the constraints.

Revision ID: a3f9c2d71b58
Revises: f2c8d4a6b913
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3f9c2d71b58"
down_revision: str | tuple[str, ...] | None = "f2c8d4a6b913"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECKS = {
    "machine_states": (
        "ck_machine_states_role",
        "role IN ('initial', 'final', 'ready', 'working', 'review', 'attention', 'done')",
    ),
    "policy_states": ("ck_policy_states_end", "end IN ('from', 'to')"),
}


def _rebuild(change: str) -> None:
    """Rebuild each table around a constraint change, which SQLite lets only a rebuild make; its indexes are made again after."""
    for table, (name, check) in _CHECKS.items():
        kept = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :table AND sql IS NOT NULL"
                ),
                {"table": table},
            )
            .all()
        )
        for index, _ in kept:
            op.drop_index(index)
        with op.batch_alter_table(table, recreate="always") as batch:
            if change == "add":
                batch.create_check_constraint(name, sa.text(check))
            else:
                batch.drop_constraint(name, type_="check")
        for _, ddl in kept:
            op.execute(ddl)


def upgrade() -> None:
    _rebuild("add")


def downgrade() -> None:
    _rebuild("drop")
