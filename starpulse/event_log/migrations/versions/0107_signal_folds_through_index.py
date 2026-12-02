"""Index the signal folds by the revision that wrote them, so a follower reads only the folds past its cursor."""

from collections.abc import Sequence

from alembic import op

revision: str = "0107"
down_revision: str | tuple[str, ...] | None = "0106"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_starpulse_signal_folds_through", "starpulse_signal_folds", ["view", "folded_through"], if_not_exists=True
    )


def downgrade() -> None:
    op.drop_index("ix_starpulse_signal_folds_through", "starpulse_signal_folds", if_exists=True)
