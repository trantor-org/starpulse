"""Store each Task's kind, size and mode on its row.

The columns are added empty; the `kind-size-mode-fields` migration step appends the Events that give an open Task the
fields its labels name, and the fold fills the columns from them. The release before this one neither reads nor writes
them.

Revision ID: 0093
Revises: 0092
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0093"
down_revision: str | tuple[str, ...] | None = "0092"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (("kind", sa.String()), ("size", sa.Integer()), ("mode", sa.String()))


def upgrade() -> None:
    held = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_tasks")}
    for name, type_ in _COLUMNS:
        if name not in held:
            op.add_column("starpulse_tasks", sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("starpulse_tasks") as batch:
        for name, _ in _COLUMNS:
            batch.drop_column(name)
