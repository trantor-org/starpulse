"""Milestones archived for finishing read closed.

A milestone once was archived when its last task finished, so an archived one that holds a task and none still open is
closed, at the time its last task ended, and no longer archived. One with no task stays archived, as does each spec.
Nothing tells these from a milestone archived by hand after its tasks ended, and a downgrade restores none.

Revision ID: c4f7a92e1d3b
Revises: b3e8d5a1c9f2
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c4f7a92e1d3b"
down_revision: str | tuple[str, ...] | None = "b3e8d5a1c9f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_HELD = "FROM tasks WHERE milestone_id = milestones.id"
#: A task that ended holds the time it finished or, stopped before that, the time it was archived.
_ENDED_AT = "coalesce(completed_on, archived_on)"


def upgrade() -> None:
    op.execute(
        "UPDATE milestones SET archived = 0, archived_on = NULL, version = version + 1,"
        f" closed_on = (SELECT max({_ENDED_AT}) {_HELD})"
        f" WHERE archived AND EXISTS (SELECT 1 {_HELD})"
        f" AND NOT EXISTS (SELECT 1 {_HELD} AND {_ENDED_AT} IS NULL)"
    )


def downgrade() -> None:
    """Keep the closed milestones: a release before this revision reads them."""
