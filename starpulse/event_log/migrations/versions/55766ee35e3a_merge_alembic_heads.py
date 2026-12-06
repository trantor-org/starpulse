"""merge alembic heads

Revision ID: 55766ee35e3a
Revises: 5c1e8a7d2b94, d5e8a3b71f04
Create Date: 2026-12-05 22:11:00.000000

"""

from collections.abc import Sequence

revision: str = "55766ee35e3a"
down_revision: str | tuple[str, ...] | None = (
    "5c1e8a7d2b94",
    "d5e8a3b71f04",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass  # a merge revision changes nothing
