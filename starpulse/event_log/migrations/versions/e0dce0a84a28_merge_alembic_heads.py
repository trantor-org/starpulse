"""merge alembic heads

Revision ID: e0dce0a84a28
Revises: 0df6061643d3, c3b20a2478a5
Create Date: 2026-12-05 07:04:47.154480

"""

from collections.abc import Sequence

revision: str = "e0dce0a84a28"
down_revision: str | tuple[str, ...] | None = (
    "0df6061643d3",
    "c3b20a2478a5",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass  # a merge revision changes nothing
