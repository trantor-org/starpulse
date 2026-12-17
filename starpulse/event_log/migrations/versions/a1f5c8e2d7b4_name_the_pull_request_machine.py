"""The pull request machine is named `pull-request`, not `github-pull-request`.

`machines` is renamed in place, so every event and state of its history, which name it by id, carry the new name. A store
that already holds a `pull-request` row (the events a session wrote before the machine had a file) has its events moved
onto the renamed row, and the row goes. A downgrade names the machine `github-pull-request` again, which leaves any
event of that earlier row under it.

Revision ID: a1f5c8e2d7b4
Revises: c5e1a8d3f7b2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1f5c8e2d7b4"
down_revision: str | tuple[str, ...] | None = "c5e1a8d3f7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_OLD, _NEW = "github-pull-request", "pull-request"


def _id(name: str) -> str | None:
    return op.get_bind().execute(sa.text("SELECT id FROM machines WHERE name = :name"), {"name": name}).scalar()


def upgrade() -> None:
    if (moved := _id(_OLD)) is None:
        return
    if (held := _id(_NEW)) is not None:
        op.execute(
            sa.text("UPDATE machine_events SET machine_id = :moved WHERE machine_id = :held").bindparams(
                moved=moved, held=held
            )
        )
        op.execute(sa.text("DELETE FROM machines WHERE id = :held").bindparams(held=held))
    op.execute(sa.text("UPDATE machines SET name = :new WHERE id = :moved").bindparams(new=_NEW, moved=moved))


def downgrade() -> None:
    op.execute(sa.text("UPDATE machines SET name = :old WHERE name = :new").bindparams(old=_OLD, new=_NEW))
