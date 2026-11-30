"""Store each Task's routing data on its row: profile, impact, urgency, tier, source, follows, creator and freeze.

The columns are added empty; the `routing-fields` migration step appends the Events that give an open Task the fields its
`meta` holds, and the fold fills the columns from them. The release before this one neither reads nor writes them.

Revision ID: 0098
Revises: 0097
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0098"
down_revision: str | tuple[str, ...] | None = "0097"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    *((name, sa.String()) for name in ("profile", "impact", "urgency", "tier", "source", "follows", "created_by")),
    ("frozen", sa.JSON()),
)


def upgrade() -> None:
    held = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_tasks")}
    for name, type_ in _COLUMNS:
        if name not in held:
            op.add_column("starpulse_tasks", sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("starpulse_tasks") as batch:
        for name, _ in _COLUMNS:
            batch.drop_column(name)
