"""Store a Task's creation answers, dependency needs, actor memory, members and aliases as typed columns.

The columns are added blank and filled by the `identity-actor-fields` migration step, which appends an Event per Task
from the `meta` keys that still hold each value. The release before this one neither reads nor writes them.

Revision ID: 0099
Revises: 0098
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0099"
down_revision: str | tuple[str, ...] | None = "0098"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    ("adr_needed", sa.Text(), ""),
    ("duplicate_search", sa.Text(), ""),
    ("duplicate_resolution", sa.Text(), ""),
    ("dependency_needs", sa.JSON(), "[]"),
    ("actor_memory", sa.JSON(), "{}"),
    ("members", sa.JSON(), "{}"),
    ("aliases", sa.JSON(), "[]"),
)


def upgrade() -> None:
    held = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_tasks")}
    for name, kind, blank in _COLUMNS:
        if name not in held:
            op.add_column("starpulse_tasks", sa.Column(name, kind, nullable=False, server_default=blank))


def downgrade() -> None:
    raise NotImplementedError("the columns are additive, not dropped")
