"""merge alembic heads

Revision ID: 8283542e3c92
Revises: 55766ee35e3a, 5d1f0c7a9b42
Create Date: 2026-12-05 20:47:52.394447

"""

from collections.abc import Sequence

revision: str = "8283542e3c92"
down_revision: str | tuple[str, ...] | None = (
    "55766ee35e3a",
    "5d1f0c7a9b42",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass  # a merge revision changes nothing
