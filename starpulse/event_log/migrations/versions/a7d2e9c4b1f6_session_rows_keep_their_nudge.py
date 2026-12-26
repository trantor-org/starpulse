"""Give each session row the time it was nudged, and bring each live row to its newest recorded session event.

No event set a live row's state before this release, so one that settled or ended since its row was filled still reads
`working`: it takes the state of the settle or end the task actor holds for it, and an end on a closed or freed task is
`ended`.

Revision ID: a7d2e9c4b1f6
Revises: f3a9c1d7e5b8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from starpulse.event_log.migrations import kept  # noqa: F401 - skips a column a rollback left in place

revision: str = "a7d2e9c4b1f6"
down_revision: str | tuple[str, ...] | None = "f3a9c1d7e5b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_HEARD = "json_extract(t.actor_memory, '$.session_event[{}]')"
_AT = f"strftime('%Y-%m-%d %H:%M:%f', {_HEARD.format(2)}, 'unixepoch') || '000'"
_REFRESH = f"""
UPDATE session_tasks SET
  state = CASE
    WHEN {_HEARD.format(0)} = 'SESSION_SETTLED' THEN 'settled'
    WHEN t.completed_on IS NOT NULL OR t.archived_on IS NOT NULL OR coalesce(t.assignee, '') = '' THEN 'ended'
    ELSE 'stopped' END,
  settled_on = CASE {_HEARD.format(0)} WHEN 'SESSION_SETTLED' THEN {_AT} ELSE settled_on END,
  ended_on = CASE {_HEARD.format(0)} WHEN 'SESSION_ENDED' THEN {_AT} END
FROM tasks AS t
WHERE t.id = session_tasks.task_id AND session_tasks.state = 'working'
  AND {_HEARD.format(1)} = session_tasks.session AND {_HEARD.format(0)} IN ('SESSION_SETTLED', 'SESSION_ENDED')
"""


def upgrade() -> None:
    op.add_column("session_tasks", sa.Column("nudged_on", sa.DateTime()))
    op.execute(_REFRESH)


def downgrade() -> None:
    """Keep the column, which the release before ignores."""
