"""merge alembic heads

Revision ID: 9058d09444b0
Revises: 8283542e3c92, b3e9c1a47d52
Create Date: 2026-12-05 21:33:15.005657

"""

from collections.abc import Sequence

revision: str = "9058d09444b0"
down_revision: str | tuple[str, ...] | None = (
    "8283542e3c92",
    "b3e9c1a47d52",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass  # a merge revision changes nothing
