"""merge alembic heads

Revision ID: 541306a68ee3
Revises: b7f2d4a9c6e3, f4b8c2d6a1e9
Create Date: 2026-12-18 09:41:46.880345

"""

from collections.abc import Sequence

revision: str = "541306a68ee3"
down_revision: str | tuple[str, ...] | None = (
    "b7f2d4a9c6e3",
    "f4b8c2d6a1e9",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass  # a merge revision changes nothing
