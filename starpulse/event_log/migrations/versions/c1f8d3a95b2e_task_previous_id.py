"""Point each Task's previous lane at its state's row by id, and index the live tasks by state id.

`previous_id` is filled from the Board machine's active version as `state_id` was: a label resolves to the state it
names by key, label or alias, in any case. A lane the machine lacks keeps NULL. The live-task indexes lead with the
state's id, which is what the readers filter by now.

Revision ID: c1f8d3a95b2e
Revises: c7a41e90d3b8
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c1f8d3a95b2e"
down_revision: str | tuple[str, ...] | None = "c7a41e90d3b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BOARD = "Board"


def _resolver(bind: sa.Connection) -> dict[str, str]:
    """The id of the Board state each key, label and alias names, in any case."""
    ids = dict(
        bind.execute(
            sa.text(
                "SELECT s.key, s.id FROM machine_states s JOIN machines m ON m.id = s.machine_id WHERE m.name = :name"
            ),
            {"name": _BOARD},
        ).all()
    )
    document = bind.execute(
        sa.text(
            "SELECT v.document FROM machine_active a JOIN machine_versions v ON v.id = a.machine_version_id"
            " WHERE a.machine = :name"
        ),
        {"name": _BOARD},
    ).scalar()
    states = (json.loads(document) if isinstance(document, str) else document or {}).get("states", {})
    names = {key.casefold(): key for key in ids}
    for key, body in states.items():
        for spelled in (*(body or {}).get("aliases", ()), (body or {}).get("label", key)):
            names[spelled.casefold()] = key
    return {name: ids[key] for name, key in names.items() if key in ids}


def upgrade() -> None:
    bind = op.get_bind()
    if "previous_id" not in {column["name"] for column in sa.inspect(bind).get_columns("tasks")}:
        op.add_column("tasks", sa.Column("previous_id", sa.String(36), nullable=True))
    resolved = _resolver(bind)
    held = bind.execute(sa.text("SELECT DISTINCT previous FROM tasks WHERE previous != '' AND previous_id IS NULL"))
    for (spelled,) in held.all():
        if found := resolved.get(spelled.casefold()):
            bind.execute(
                sa.text("UPDATE tasks SET previous_id = :id WHERE previous = :label AND previous_id IS NULL"),
                {"id": found, "label": spelled},
            )
    op.execute("DROP INDEX IF EXISTS ix_tasks_live_state")
    op.execute("DROP INDEX IF EXISTS ix_tasks_live_set")
    op.execute("CREATE INDEX ix_tasks_live_state ON tasks (state_id, key) WHERE archived = 0")
    op.execute("CREATE INDEX ix_tasks_live_set ON tasks (archived, state_id, updated_at) WHERE archived = 0")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_tasks_live_state")
    op.execute("DROP INDEX IF EXISTS ix_tasks_live_set")
    op.execute("CREATE INDEX ix_tasks_live_state ON tasks (state, key) WHERE archived = 0")
    op.execute("CREATE INDEX ix_tasks_live_set ON tasks (archived, state, updated_at) WHERE archived = 0")
    op.drop_column("tasks", "previous_id")
