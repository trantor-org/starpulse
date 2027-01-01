"""Hold each state a binding names at an end of its hooks: one with several triggers names several.

`policy_states` was unique by policy, binding and end. A rollback keeps the wider key, which the release before writes
under unchanged.

Revision ID: d5b8e1a4c7f2
Revises: f1c8a3d6b9e2
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d5b8e1a4c7f2"
down_revision: str | tuple[str, ...] | None = "f1c8a3d6b9e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("policy_states") as batch:
        batch.drop_constraint("uq_policy_states_end", type_="unique")
        batch.create_unique_constraint("uq_policy_states_end", ["policy_id", "binding", "end", "machine_state_id"])


def downgrade() -> None:
    """Leave the wider key: the release before writes one row per end, which it allows."""
