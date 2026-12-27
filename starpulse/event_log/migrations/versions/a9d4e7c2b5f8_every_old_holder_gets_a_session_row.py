"""Copy each holder held only as `tasks.assignee` text or a `holds` link into an ended session row, and default the column.

This release reads a holder from `session_tasks` alone and writes no `tasks.assignee`, so the column takes `''` until a
later release drops it. A session has one row: a holder whose session another task's row names is logged, not copied.
The holder the text records is marked on its row (`claimed_on`), which each claim and release keeps from here on.
The default is written into the stored schema, as SQLite documents for a default, since rebuilding `tasks` would drop
its triggers and partial indexes.

Revision ID: a9d4e7c2b5f8
Revises: c8e5a1d3f7b4
"""

import logging
import re
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9d4e7c2b5f8"
down_revision: str | tuple[str, ...] | None = "c8e5a1d3f7b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

_HARNESSES = ("claude-code", "cursor")
_LINKS = "SELECT task_id, ref, at FROM task_links WHERE role = 'holds'"
_TEXTS = "SELECT id, assignee FROM tasks WHERE assignee <> ''"
_ROWS = (
    "SELECT task_id, harness, session FROM session_tasks UNION ALL "
    "SELECT task_id, harness, value FROM session_tasks, json_each(coalesce(harness_ids, '[]'))"
)
_CLAIM = sa.text(
    "UPDATE session_tasks SET claimed_on = coalesce(at, (SELECT created_on FROM tasks WHERE id = task_id)) "
    "WHERE id IN (SELECT min(s.id) FROM session_tasks s JOIN tasks t ON t.id = s.task_id WHERE t.assignee <> '' "
    "AND (s.session = t.assignee OR EXISTS (SELECT 1 FROM json_each(coalesce(s.harness_ids, '[]')) "
    "WHERE value = t.assignee)) GROUP BY s.task_id)"
)
_INSERT = sa.text(
    "INSERT INTO session_tasks (id, harness, session, task_id, at, state) "
    "VALUES (:id, :harness, :session, :task, :at, 'ended')"
)


def _holders(bind: sa.Connection) -> dict[tuple[str, str], tuple[str, str | None]]:
    """`(task, session)` of each stored holder, with its harness and when its link was made (None for text alone)."""
    holders: dict[tuple[str, str], tuple[str, str | None]] = {}
    for task, ref, at in bind.execute(sa.text(_LINKS)):
        _, harness, session = ref.split(":", 2)
        holders[task, session] = (harness, at)
    for task, session in bind.execute(sa.text(_TEXTS)):
        holders.setdefault((task, session), ("claude-code", None))
    return holders


def _copy(bind: sa.Connection) -> None:
    holders = _holders(bind)
    rows = bind.execute(sa.text(_ROWS)).all()
    held = {(task, session) for task, _, session in rows}
    named = {(harness, session) for _, harness, session in rows}
    missing = sorted(set(holders) - held)
    refused: list[tuple[str, str]] = []
    for task, session in missing:
        harness, at = holders[task, session]
        if harness not in _HARNESSES or (harness, session) in named:
            refused.append((task, session))
            continue
        named.add((harness, session))
        row = {"id": str(uuid.uuid7()), "harness": harness, "session": session, "task": task, "at": at}
        bind.execute(_INSERT, row)
    for task, session in refused:
        key = bind.execute(sa.text("SELECT key FROM tasks WHERE id = :id"), {"id": task}).scalar_one()
        logger.warning("holder not copied: %s %s", key, session)
    logger.info(
        "holders in a session row: %d of %d before, %d after; copied %d holders into session rows, %d not copied",
        len(holders) - len(missing),
        len(holders),
        len(holders) - len(refused),
        len(missing) - len(refused),
        len(refused),
    )


def _default(bind: sa.Connection) -> None:
    declared = "SELECT dflt_value FROM pragma_table_info('tasks') WHERE name = 'assignee'"
    if bind.exec_driver_sql(declared).scalar_one() is not None:
        return  # a store taken back a release keeps the default, however a later rebuild spelled it
    stored = bind.exec_driver_sql("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'").scalar_one()
    defaulted, found = re.subn(r'(\bassignee"? VARCHAR) NOT NULL', r"\1 DEFAULT '' NOT NULL", stored)
    if found != 1:
        raise RuntimeError("tasks.assignee is not declared as this revision expects")
    version = bind.exec_driver_sql("PRAGMA schema_version").scalar_one()
    bind.exec_driver_sql("PRAGMA writable_schema=ON")
    bind.exec_driver_sql("UPDATE sqlite_master SET sql = ? WHERE type = 'table' AND name = 'tasks'", (defaulted,))
    bind.exec_driver_sql(f"PRAGMA schema_version={version + 1}")
    bind.exec_driver_sql("PRAGMA writable_schema=RESET")


def upgrade() -> None:
    bind = op.get_bind()
    if "claimed_on" not in {column["name"] for column in sa.inspect(bind).get_columns("session_tasks")}:
        op.add_column("session_tasks", sa.Column("claimed_on", sa.DateTime()))
    # marks a release taken back since left stale: the column it wrote says who holds what
    bind.execute(sa.text("UPDATE session_tasks SET claimed_on = NULL WHERE claimed_on IS NOT NULL"))
    _copy(bind)
    bind.execute(_CLAIM)
    op.create_index(
        "uq_session_tasks_claimed_task",
        "session_tasks",
        ["task_id"],
        unique=True,
        sqlite_where=sa.text("claimed_on IS NOT NULL"),
        if_not_exists=True,
    )
    _default(bind)


def downgrade() -> None:
    """Keep the rows, the claim marks and the default, which the release before ignores or reads as no holder."""
