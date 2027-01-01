"""Rewrite the stored run statuses, step statuses and action outcomes in uppercase, with their column checks.

A run's history is left as written: a fold reads a status in either case. Each value has one lowercase spelling, so the
downgrade restores every row as it was.

Revision ID: a3e7c9f1b5d2
Revises: b7e3c9a1f5d2
"""

import re
from collections.abc import Callable, Mapping, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3e7c9f1b5d2"
down_revision: str | tuple[str, ...] | None = "b7e3c9a1f5d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_STATUSES = ("not_started", "queued", "running", "succeeded", "failed", "aborted", "skipped")
_OUTCOMES = ("waiting", "done", "failed")


def _steps(was: Callable[[str], str], now: Callable[[str], str]) -> str:
    """`runs.steps` with each step's status respelled in its text, so the rest of the JSON keeps its bytes. A value
    inside a string has its quotes escaped, so only a `status` key matches."""
    said = "steps"
    for status in _STATUSES:
        for gap in (" ", ""):
            said = f"""replace({said}, '"status":{gap}"{was(status)}"', '"status":{gap}"{now(status)}"')"""
    return said


def _respell(
    table: str, values: Sequence[str], was: Callable[[str], str], now: Callable[[str], str], source: Mapping[str, str]
) -> None:
    """Rebuild `table` with each of `values` respelled from `was` to `now` in its checks and index conditions, and each
    column of `source` read through its expression."""
    literal = re.compile("'(" + "|".join(was(value) for value in values) + ")'")

    def respelled(sql: str) -> str:
        return literal.sub(lambda found: f"'{now(found[1])}'", sql)

    db = op.get_bind()
    stored = sa.text("SELECT type, sql FROM sqlite_master WHERE tbl_name = :t AND sql IS NOT NULL")
    found = db.execute(stored, {"t": table}).all()
    [ddl] = [sql for kind, sql in found if kind == "table"]
    ddl, named = re.subn(rf'^CREATE TABLE "?{table}"?', f'CREATE TABLE "{table}__rebuilt"', respelled(ddl))
    assert named == 1, f"{table} has no CREATE TABLE of its own name"
    db.exec_driver_sql(ddl)
    columns = [row[1] for row in db.execute(sa.text(f'PRAGMA table_info("{table}__rebuilt")'))]
    into = ", ".join(f'"{name}"' for name in columns)
    picked = ", ".join(source.get(name, f'"{name}"') for name in columns)
    db.exec_driver_sql(f'INSERT INTO "{table}__rebuilt" (rowid, {into}) SELECT rowid, {picked} FROM "{table}"')  # noqa: S608
    db.exec_driver_sql(f'DROP TABLE "{table}"')
    db.exec_driver_sql(f'ALTER TABLE "{table}__rebuilt" RENAME TO "{table}"')
    for kind, sql in found:
        if kind != "table":
            db.exec_driver_sql(respelled(sql))


def _rewrite(was: Callable[[str], str], now: Callable[[str], str], function: str) -> None:
    """Respell both tables; `function` is the SQL function that does to a column what `now` does to a value."""
    _respell("runs", _STATUSES, was, now, {"status": f"{function}(status)", "steps": _steps(was, now)})
    _respell("actor_history", _OUTCOMES, was, now, {"outcome": f"{function}(outcome)"})


def upgrade() -> None:
    _rewrite(str.lower, str.upper, "upper")


def downgrade() -> None:
    _rewrite(str.upper, str.lower, "lower")
