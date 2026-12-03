"""Index the archive by newest change then id, so the done page's tiebreak needs no sort and a short page needs no scan."""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0109"
down_revision: str | tuple[str, ...] | None = "0108"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_starpulse_tasks_archived_updated"
_TABLE = "starpulse_tasks"


def upgrade() -> None:
    op.drop_index(_INDEX, _TABLE, if_exists=True)
    op.create_index(_INDEX, _TABLE, [sa.text("updated_at DESC"), "id"], sqlite_where=sa.text("archived = 1"))


def downgrade() -> None:
    op.drop_index(_INDEX, _TABLE, if_exists=True)
    op.create_index(_INDEX, _TABLE, ["updated_at"], sqlite_where=sa.text("archived = 1"))
