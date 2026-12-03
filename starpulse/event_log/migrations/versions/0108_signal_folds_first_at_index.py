"""Index the signal folds by their first signal, so the oldest folded signal is one seek and not a scan of every fold."""

from collections.abc import Sequence

from alembic import op

revision: str = "0108"
down_revision: str | tuple[str, ...] | None = "0107"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_starpulse_signal_folds_first_at", "starpulse_signal_folds", ["first_at"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_starpulse_signal_folds_first_at", "starpulse_signal_folds", if_exists=True)
