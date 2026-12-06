"""merge alembic heads

Revision ID: fdf0d6f58982
Revises: 17708bd670af, 5d1f0c7a9b42
Create Date: 2026-12-05 20:59:58.671879

"""

from collections.abc import Sequence

revision: str = "fdf0d6f58982"
down_revision: str | tuple[str, ...] | None = (
    "17708bd670af",
    "5d1f0c7a9b42",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass  # a merge revision changes nothing
