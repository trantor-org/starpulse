"""The Star Map is stored as `star-map`, not `constellation`: `ui_preferences.opens_on` takes the new name.

`ui_preferences` is made again with the new default and `ck_ui_preferences_opens_on`, the one row kept and a stored
`constellation` copied as `star-map`. A downgrade copies it back.

Revision ID: b8e3d5a1c7f2
Revises: f2c7a9d4e1b8
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Connection

revision: str = "b8e3d5a1c7f2"
down_revision: str | tuple[str, ...] | None = "f2c7a9d4e1b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def _rebuild(bind: Connection, old: str, new: str) -> None:
    ddl = bind.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'ui_preferences'")
    ).scalar_one()
    assert ddl.count(f"'{old}'") == 2, "ui_preferences is not declared as this revision expects"
    columns = [row[1] for row in bind.execute(sa.text("PRAGMA table_info(ui_preferences)"))]
    picked = ", ".join(
        f"CASE WHEN opens_on = '{old}' THEN '{new}' ELSE opens_on END" if c == "opens_on" else c for c in columns
    )
    op.execute(
        sa.text(
            re.sub(
                r'^CREATE TABLE "?ui_preferences"?',
                "CREATE TABLE ui_preferences__rebuilt",
                ddl.replace(f"'{old}'", f"'{new}'"),
                count=1,
            )
        )
    )
    op.execute(
        sa.text(f"INSERT INTO ui_preferences__rebuilt ({', '.join(columns)}) SELECT {picked} FROM ui_preferences")
    )
    op.execute(sa.text("DROP TABLE ui_preferences"))
    op.execute(sa.text("ALTER TABLE ui_preferences__rebuilt RENAME TO ui_preferences"))


def upgrade() -> None:
    _rebuild(op.get_bind(), "constellation", "star-map")


def downgrade() -> None:
    _rebuild(op.get_bind(), "star-map", "constellation")
