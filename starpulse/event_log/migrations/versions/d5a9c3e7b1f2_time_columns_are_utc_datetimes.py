"""Every timestamp column holds a UTC datetime instead of epoch seconds, so a person reading the store sees a readable time.

Each table is rebuilt from its own DDL with the column's declared type `DATETIME`, the epoch second converted to the text
SQLAlchemy writes a `DateTime` as (`YYYY-MM-DD HH:MM:SS.ffffff`, UTC), and its indexes and triggers made
again as they were. A downgrade reads the text back as epoch seconds and declares `FLOAT`. A duration (`scheduler_runs.duration_s`)
keeps its type.

Revision ID: d5a9c3e7b1f2
Revises: d8f4b2a6c1e3
"""

import re
import sqlite3
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "d5a9c3e7b1f2"
down_revision: str | tuple[str, ...] | None = "d8f4b2a6c1e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_TIMES = {
    "adapter_config": ("updated_at",),
    "event_outbox": ("at",),
    "machine_active": ("activated_at",),
    "machine_events": ("occurred_at",),
    "machine_tasks": ("active_at",),
    "machine_versions": ("created_at",),
    "milestones": ("at",),
    "policy_versions": ("created_at",),
    "pull_requests": ("fetched_at",),
    "scheduler_settings": ("enabled_at",),
    "session_tasks": ("at", "dispatched_at"),
    "task_comments": ("at",),
    "task_links": ("at",),
    "tasks": ("created_at", "updated_at", "entered_at", "archived_at"),
    "worker_state": ("updated_at",),
}
_FORMAT = "%Y-%m-%d %H:%M:%S.%f"
#: What a task's `entered_at` is when a write names none: the epoch.
_NEVER = {"0": "1970-01-01 00:00:00.000000", "1970-01-01 00:00:00.000000": "0"}


_EARLIEST, _LATEST = datetime(1000, 1, 1, tzinfo=UTC), datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)


def _to_text(epoch: float | str | None) -> str | None:
    if epoch is None or isinstance(epoch, str):
        return epoch
    try:
        at = datetime.fromtimestamp(epoch, UTC)
    except OverflowError, OSError, ValueError:  # a sentinel such as infinity: the nearest time a column holds
        at = _LATEST if epoch > 0 else _EARLIEST
    return min(max(at, _EARLIEST), _LATEST).strftime(_FORMAT)


def _to_epoch(text: float | str | None) -> float | str | None:
    if text is None or not isinstance(text, str):
        return text
    try:
        return datetime.strptime(text, _FORMAT).replace(tzinfo=UTC).timestamp()
    except ValueError:  # a rollback never stops on a value that is not a time: it keeps it
        return text


def _lent(name: str, convert: Callable) -> None:
    raw = op.get_bind().connection.driver_connection
    assert isinstance(raw, sqlite3.Connection)
    raw.create_function(name, 1, convert, deterministic=True)


def _rebuild(table: str, columns: Sequence[str], was: str, now: str, convert: str) -> None:
    db = op.get_bind()
    ddl = db.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"), {"t": table}
    ).scalar_one()
    for column in columns:
        ddl, found = re.subn(
            rf"""(?<![\w"])("?){column}\1(\s+){was}\b(?:(\s+DEFAULT\s+')([^']*)('))?""",
            lambda m, column=column: (
                f"{m[1]}{column}{m[1]}{m[2]}{now}" + (f"{m[3]}{_NEVER[m[4]]}{m[5]}" if m[4] else "")
            ),
            ddl,
        )
        assert found == 1, f"{table}.{column} is not declared {was}"
    ddl, named = re.subn(rf'^CREATE TABLE "?{table}"?', f'CREATE TABLE "{table}__retyped"', ddl, count=1)
    assert named == 1, f"{table} has no CREATE TABLE of its own name"
    kept = [
        sql
        for (sql,) in db.execute(
            sa.text(
                "SELECT sql FROM sqlite_master WHERE tbl_name = :t AND type IN ('index', 'trigger') AND sql IS NOT NULL"
            ),
            {"t": table},
        )
    ]
    # sqlite_sequence exists only once some table counts its ids, which a store built from the schema may never have had
    counter = sa.text("SELECT seq FROM sqlite_sequence WHERE name = :t")
    sequence = db.execute(counter, {"t": table}).scalar() if "AUTOINCREMENT" in ddl else None
    held = [row[1] for row in db.execute(sa.text(f'PRAGMA table_info("{table}")'))]
    picked = ", ".join(f'{convert}("{name}")' if name in columns else f'"{name}"' for name in held)
    op.execute(sa.text(ddl))
    op.execute(sa.text(f'INSERT INTO "{table}__retyped" SELECT {picked} FROM "{table}"'))  # noqa: S608
    op.execute(sa.text(f'DROP TABLE "{table}"'))
    op.execute(sa.text(f'ALTER TABLE "{table}__retyped" RENAME TO "{table}"'))
    for sql in kept:
        op.execute(sa.text(sql))
    if sequence is not None:
        op.execute(sa.text("DELETE FROM sqlite_sequence WHERE name = :t").bindparams(t=table))
        op.execute(
            sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES (:t, :seq)").bindparams(t=table, seq=sequence)
        )


def upgrade() -> None:
    _lent("starpulse_epoch_to_utc", _to_text)
    for table, columns in _TIMES.items():
        _rebuild(table, columns, "FLOAT", "DATETIME", "starpulse_epoch_to_utc")


def downgrade() -> None:
    _lent("starpulse_utc_to_epoch", _to_epoch)
    for table, columns in _TIMES.items():
        _rebuild(table, columns, "DATETIME", "FLOAT", "starpulse_utc_to_epoch")
