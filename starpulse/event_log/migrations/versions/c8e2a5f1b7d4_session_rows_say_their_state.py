"""Give each session row its state, when it settled and ended, its account, its terminal and the harness's own ids, and
allow one live session per task.

The row an open task's assignee names is live: settled, stopped (its session ended and the task kept it) or working, by
the task's newest recorded session event. Every other row is ended, with no `ended_on` where no end was recorded. A
holder link with no session row is logged and no row is made for it. A row written without a state is ended, so the
release before, which writes none, never trips the rule.

Revision ID: c8e2a5f1b7d4
Revises: e5a2c8f4b1d9
"""

import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

from starpulse.event_log.migrations import kept  # noqa: F401 - skips a column a rollback left in place

revision: str = "c8e2a5f1b7d4"
down_revision: str | tuple[str, ...] | None = "e5a2c8f4b1d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

_ENDS = ("SESSION_ENDED", "SESSION_REPLACED")
_ROWS = """
SELECT s.id, s.session, t.assignee, t.completed_on, t.archived_on, t.actor_memory
FROM session_tasks s JOIN tasks t ON t.id = s.task_id
"""
_UNMATCHED = """
SELECT t.key, l.ref FROM task_links l JOIN tasks t ON t.id = l.task_id
WHERE l.role = 'holds' AND NOT EXISTS (
  SELECT 1 FROM session_tasks s
  WHERE s.task_id = l.task_id AND l.ref = 'session:' || s.harness || ':' || s.session
)
ORDER BY t.key, l.ref
"""


def _fill(db: sa.Connection) -> None:
    filled = []
    for row in db.exec_driver_sql(_ROWS):
        seen = json.loads(row.actor_memory or "{}").get("session_event") or ["", "", 0.0]
        event, session, at = seen[:3]
        when = (
            datetime.fromtimestamp(float(at), UTC).strftime("%Y-%m-%d %H:%M:%S.%f") if session == row.session else None
        )
        settled = when if event == "SESSION_SETTLED" else None
        ended = when if event in _ENDS else None
        if row.session == row.assignee and not (row.completed_on or row.archived_on):
            # an open task keeps a holder whose session ended: a hibernated session sleeps and is resumed
            state, ended = ("stopped" if ended else "settled" if settled else "working"), None
        else:
            state = "ended"
        filled.append((state, settled, ended, row.id))
    if filled:
        db.exec_driver_sql("UPDATE session_tasks SET state = ?, settled_on = ?, ended_on = ? WHERE id = ?", filled)


def upgrade() -> None:
    held = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("session_tasks")}
    if "state" not in held:  # a rollback keeps it. Its CHECK is the column's own: a table's would rebuild the table
        op.execute(
            "ALTER TABLE session_tasks ADD COLUMN state VARCHAR NOT NULL DEFAULT 'ended' "
            "CONSTRAINT ck_session_tasks_state CHECK (state IN ('working', 'settled', 'stopped', 'ended'))"
        )
    for column in (
        sa.Column("settled_on", sa.DateTime()),
        sa.Column("ended_on", sa.DateTime()),
        sa.Column("account", sa.String()),
        sa.Column("terminal", sa.String()),
        sa.Column("harness_ids", sa.JSON()),
    ):
        op.add_column("session_tasks", column)
    db = op.get_bind()
    _fill(db)
    op.create_index(
        "uq_session_tasks_live_task",
        "session_tasks",
        ["task_id"],
        unique=True,
        sqlite_where=sa.text("state <> 'ended'"),
    )
    op.create_index(
        "ix_session_tasks_harness_ids",
        "session_tasks",
        ["harness"],
        sqlite_where=sa.text("harness_ids IS NOT NULL"),
    )
    unmatched = db.exec_driver_sql(_UNMATCHED).all()
    for key, ref in unmatched:
        logger.warning("holder link with no session row: %s %s", key, ref)
    logger.warning("%d holder links have no session row", len(unmatched))


def downgrade() -> None:
    """Drop the indexes and keep the columns, which the release before ignores."""
    op.drop_index("uq_session_tasks_live_task", table_name="session_tasks")
    op.drop_index("ix_session_tasks_harness_ids", table_name="session_tasks")
