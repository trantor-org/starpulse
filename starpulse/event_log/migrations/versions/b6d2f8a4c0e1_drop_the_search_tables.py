"""Drop the search tables: memory-search indexes the board's tasks now.

`task_search`, `task_vectors`, `task_vector_values`, `task_pending` and `task_facets` held the task search index, which a
worker filled and a task search read. A search service outside StarPulse keeps that index in its own store, from the
task events. Downgrade creates nothing: no release since reads or fills these tables, and a search service reindexes from
the board.

Revision ID: b6d2f8a4c0e1
Revises: 6b2e9f41c7d3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6d2f8a4c0e1"
down_revision: str | tuple[str, ...] | None = "6b2e9f41c7d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Each table before the one it references.
_TABLES = ("task_vector_values", "task_vectors", "task_search", "task_pending", "task_facets")


def upgrade() -> None:
    held = sa.inspect(op.get_bind()).get_table_names()
    for table in _TABLES:
        if table in held:
            op.drop_table(table)


def downgrade() -> None:
    """The index is derived, and the search service that owns it now rebuilds it."""
