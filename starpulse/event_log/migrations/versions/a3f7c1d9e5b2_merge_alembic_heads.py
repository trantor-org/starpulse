"""merge alembic heads

Revision ID: a3f7c1d9e5b2
Revises: b8e2f4a6c1d9, e8b4f1c6a2d9
Create Date: 2026-12-26 10:20:00.000000

"""

from collections.abc import Sequence

revision: str = "a3f7c1d9e5b2"
down_revision: str | tuple[str, ...] | None = (
    "b8e2f4a6c1d9",
    "e8b4f1c6a2d9",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass  # a merge revision changes nothing
