"""A document can be a `reference` to one target: a file path, a URL or a document's UUID.

`documents` gains a column for each and is made again with `ck_documents_target`, which gives a reference exactly one
and every other type none, and with a type check that takes no `guide` or `readme`; a row of either reads as `other`.
A downgrade reads a reference as `other` and drops its target.

Revision ID: 9ee1a39d0925
Revises: c9f3a7d1e5b8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9ee1a39d0925"
down_revision: str | tuple[str, ...] | None = "c9f3a7d1e5b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TARGETS = ("target_path", "target_url", "target_document_id")
_TYPES = "type IN ('specification', 'reference', 'postmortem', 'other')"
_TYPES_BEFORE = "type IN ('specification', 'guide', 'readme', 'postmortem', 'other')"
_ONE_TARGET = (
    "(target_path IS NOT NULL) + (target_url IS NOT NULL) + (target_document_id IS NOT NULL) = (type = 'reference')"
    " AND trim(coalesce(target_path, target_url, target_document_id)) IS NOT ''"
)


def upgrade() -> None:
    op.execute(sa.text("UPDATE documents SET type = 'other' WHERE type IN ('guide', 'readme')"))
    with op.batch_alter_table("documents") as batch:
        for name in _TARGETS:
            batch.add_column(sa.Column(name, sa.String(), nullable=True))
        batch.drop_constraint("ck_documents_type", type_="check")
        batch.create_check_constraint("ck_documents_type", _TYPES)
        batch.create_check_constraint("ck_documents_target", _ONE_TARGET)


def downgrade() -> None:
    # the check goes in its own rebuild first: the update below would break it
    with op.batch_alter_table("documents") as batch:
        batch.drop_constraint("ck_documents_target", type_="check")
    op.execute(sa.text("UPDATE documents SET type = 'other' WHERE type = 'reference'"))
    with op.batch_alter_table("documents") as batch:
        for name in _TARGETS:
            batch.drop_column(name)
        batch.drop_constraint("ck_documents_type", type_="check")
        batch.create_check_constraint("ck_documents_type", _TYPES_BEFORE)
