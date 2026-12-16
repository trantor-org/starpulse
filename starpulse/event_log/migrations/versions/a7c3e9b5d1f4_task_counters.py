"""Count the numbers each task key prefix has issued, in `task_counters`, so a new task no longer scans every key.

Each prefix's counter starts at the highest number any task key or alias of the prefix holds, in any case. The revision
then reads the store again, by SQL, for a key or alias above its counter and stops when it finds one: a counter seeded
too low would issue a number again. A downgrade leaves the table.

Revision ID: a7c3e9b5d1f4
Revises: f6a3c9d1b7e2
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c3e9b5d1f4"
down_revision: str | tuple[str, ...] | None = "f6a3c9d1b7e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NUMBERED = re.compile(r"(.+)-(\d{1,15})")
_NAMES = (
    "SELECT key AS name FROM tasks UNION ALL "
    "SELECT alias.value FROM tasks, json_each(tasks.aliases) AS alias WHERE tasks.aliases != '[]'"
)
#: A name of a prefix whose number is more than its counter, by the same reading of a name as `_NUMBERED`.
_ABOVE = (
    f"SELECT n.name FROM ({_NAMES}) AS n, task_counters AS c WHERE lower(n.name) GLOB c.prefix || '-*' "
    "AND substr(n.name, length(c.prefix) + 2) GLOB '[0-9]*' AND substr(n.name, length(c.prefix) + 2) NOT GLOB '*[^0-9]*' "
    "AND length(n.name) - length(c.prefix) - 1 <= 15 "
    "AND CAST(substr(n.name, length(c.prefix) + 2) AS INTEGER) > c.last_number LIMIT 1"
)


def upgrade() -> None:
    bind = op.get_bind()
    op.create_table(
        "task_counters",
        sa.Column("prefix", sa.String(), primary_key=True),
        sa.Column("last_number", sa.Integer(), nullable=False),
    )
    highest: dict[str, int] = {}
    for (name,) in bind.execute(sa.text(_NAMES)):
        if numbered := _NUMBERED.fullmatch(name):
            prefix = numbered[1].lower()
            highest[prefix] = max(highest.get(prefix, 0), int(numbered[2]))
    if highest:
        bind.execute(
            sa.text("INSERT INTO task_counters (prefix, last_number) VALUES (:prefix, :last)"),
            [{"prefix": prefix, "last": number} for prefix, number in highest.items()],
        )
    if (above := bind.execute(sa.text(_ABOVE)).scalar()) is not None:
        raise RuntimeError(f"task_counters seeded below {above}: a number would be issued again")


def downgrade() -> None:
    """Leave the table: the release before ignores it, and dropping one needs the release that stopped using it."""
