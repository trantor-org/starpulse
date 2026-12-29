"""Make each stored Definition of Done item an acceptance criterion, numbered after those its Task holds.

An item keeps its row, so its `id`, and whether it was met. An open item of a finished Task is struck instead, as every
criterion of a finished Task is met or struck.

Revision ID: c8d3a6f1b9e5
Revises: c6e1a8d3f5b2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8d3a6f1b9e5"
down_revision: str | tuple[str, ...] | None = "c6e1a8d3f5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ITEMS = """
SELECT c.id, c.text, c.checked, t.completed_on IS NOT NULL AS finished,
    row_number() OVER (PARTITION BY c.task_id ORDER BY c.n)
    + (SELECT coalesce(max(held.n), 0) FROM task_criteria held WHERE held.task_id = c.task_id AND held.kind = 'ac') AS n
FROM task_criteria c JOIN tasks t ON t.id = c.task_id
WHERE c.kind = 'dod'
"""
_MOVE = sa.text("UPDATE task_criteria SET kind = 'ac', n = :n, text = :text WHERE id = :id")


def _struck(text: str) -> str:
    if text.lstrip().startswith("~~"):  # struck before, with its own reason
        return text
    # a strike marks one span, so the marks the text holds go
    return f"~~{text.replace('~~', '').strip()}~~ open when the task finished"


def upgrade() -> None:
    bind = op.get_bind()
    items = bind.execute(sa.text(_ITEMS)).all()
    moved = [
        {"id": item.id, "n": item.n, "text": _struck(item.text) if item.finished and not item.checked else item.text}
        for item in items
    ]
    if moved:
        bind.execute(_MOVE, moved)


def downgrade() -> None:
    """Make each item the upgrade struck an open one again. Any other stays the criterion it is, which the release before
    reads too."""
    op.execute(
        f"""
        UPDATE task_criteria SET kind = 'dod', n = back.n, text = substr(task_criteria.text, 3, back.length)
        FROM (
            SELECT id, length(text) - {len(_struck(""))} AS length, row_number() OVER (PARTITION BY task_id ORDER BY n) AS n
            FROM task_criteria WHERE kind = 'ac' AND text LIKE '{_struck("%")}'
        ) AS back
        WHERE back.id = task_criteria.id
        """
    )
