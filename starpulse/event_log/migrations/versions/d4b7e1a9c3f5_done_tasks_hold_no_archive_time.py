"""The tasks in the Board's done state hold no archive time.

A task once was archived as it landed in Done. The done state is the first the active Board version names in `rests`,
else marks final, that does not play the `final` role. A downgrade restores no time; each is still in the History.
The title index gains the columns a search of the unarchived tasks matches, so their count reads no row.

Revision ID: d4b7e1a9c3f5
Revises: a9d4c1f7b3e2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4b7e1a9c3f5"
down_revision: str | tuple[str, ...] | None = "a9d4c1f7b3e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTIVE = (
    "FROM machines AS m JOIN machine_active AS a ON a.machine_id = m.id"
    " JOIN machine_versions AS v ON v.id = a.machine_version_id,"
)
_STATE = 'JOIN machine_states AS s ON s.machine_id = m.id AND s."key"'
_BOARD = "WHERE m.name = 'board' AND s.role IS NOT 'final'"
_DONE = (
    f"SELECT s.id, 0 AS marked, r.key AS place {_ACTIVE} json_each(v.document, '$.rests') AS r {_STATE} = r.value"
    f" {_BOARD} UNION ALL SELECT s.id, 1, j.id {_ACTIVE} json_each(v.document, '$.states') AS j {_STATE} = j.key"
    f" {_BOARD} AND json_extract(j.value, '$.final') ORDER BY marked, place LIMIT 1"
)


def _index_titles(*columns: str) -> None:
    op.drop_index("ix_tasks_live_title", table_name="tasks")
    op.create_index("ix_tasks_live_title", "tasks", list(columns), sqlite_where=sa.text("archived_on IS NULL"))


def upgrade() -> None:
    op.execute(
        f"UPDATE tasks SET archived_on = NULL WHERE archived_on IS NOT NULL AND state_id = (SELECT id FROM ({_DONE}))"
    )
    _index_titles("title", "id", "key", "labels", "archived_on")


def downgrade() -> None:
    _index_titles("title", "id")
