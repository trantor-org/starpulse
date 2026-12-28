"""The Board's end lanes are stored rows, so no write parses the board machine document to find them.

The triggers on `tasks` parsed the active document on each write. `board_ends` holds the ids they read, filled here from
the active version and rewritten by each activation. A rollback downgrades: the release before rewrites no row.

Revision ID: e5b9c3a7d1f4
Revises: a3e7c1f9d5b2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5b9c3a7d1f4"
down_revision: str | tuple[str, ...] | None = "a3e7c1f9d5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_ACTIVE = (
    "FROM machines AS m JOIN machine_active AS a ON a.machine_id = m.id"
    " JOIN machine_versions AS v ON v.id = a.machine_version_id,"
)
_STATE = 'JOIN machine_states AS s ON s.machine_id = m.id AND s."key"'
#: The text the triggers hold: the ids as they were read from the document.
_PARSED = (
    f"SELECT s.id {_ACTIVE} json_each(v.document, '$.rests') AS r {_STATE} = r.value WHERE m.name = 'board'"
    f" UNION ALL SELECT s.id {_ACTIVE} json_each(v.document, '$.states') AS j {_STATE} = j.key"
    " WHERE m.name = 'board' AND json_extract(j.value, '$.final')"
)
_STORED = "SELECT id FROM board_ends"
#: A state both resting and final is kept at its first place, the resting one.
_FILL = (
    "INSERT OR IGNORE INTO board_ends (id, rests, position)"
    f" SELECT s.id, 1, r.key {_ACTIVE} json_each(v.document, '$.rests') AS r CROSS {_STATE} = r.value"
    f" WHERE m.name = 'board' UNION ALL SELECT s.id, 0, j.id {_ACTIVE} json_each(v.document, '$.states') AS j"
    f" CROSS {_STATE} = j.key WHERE m.name = 'board' AND json_extract(j.value, '$.final') ORDER BY 2 DESC, 3"
)


def _point_triggers(held: str, read: str) -> None:
    """Recreate each trigger on `tasks` that holds the text `held`, with `read` in its place."""
    found = op.get_bind().exec_driver_sql("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").all()
    for name, sql in found:
        if held in sql:
            op.execute(f"DROP TRIGGER {name}")
            op.get_bind().exec_driver_sql(sql.replace(held, read))


def upgrade() -> None:
    op.create_table(
        "board_ends",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("rests", sa.Boolean(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.execute(_FILL)
    _point_triggers(_PARSED, _STORED)


def downgrade() -> None:
    _point_triggers(_STORED, _PARSED)
    op.drop_table("board_ends")
