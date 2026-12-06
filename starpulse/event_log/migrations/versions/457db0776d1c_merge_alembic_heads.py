"""merge alembic heads

Revision ID: 457db0776d1c
Revises: 5f1649741b28, 9058d09444b0
Create Date: 2026-12-05 21:53:25.635793

"""

from collections.abc import Sequence

revision: str = "457db0776d1c"
down_revision: str | tuple[str, ...] | None = (
    "5f1649741b28",
    "9058d09444b0",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass  # a merge revision changes nothing
