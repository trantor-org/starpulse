"""merge alembic heads

Revision ID: 17708bd670af
Revises: d5e8a3b71f04, d5f2a9c1b7e3
Create Date: 2026-12-05 17:09:38.199865

"""

from collections.abc import Sequence

revision: str = "17708bd670af"
down_revision: str | tuple[str, ...] | None = (
    "d5e8a3b71f04",
    "d5f2a9c1b7e3",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass  # a merge revision changes nothing
