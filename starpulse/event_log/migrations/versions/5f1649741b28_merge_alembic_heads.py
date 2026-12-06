"""merge alembic heads

Revision ID: 5f1649741b28
Revises: 8283542e3c92, fdf0d6f58982
Create Date: 2026-12-05 21:38:56.185259

"""

from collections.abc import Sequence

revision: str = "5f1649741b28"
down_revision: str | tuple[str, ...] | None = (
    "8283542e3c92",
    "fdf0d6f58982",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass  # a merge revision changes nothing
