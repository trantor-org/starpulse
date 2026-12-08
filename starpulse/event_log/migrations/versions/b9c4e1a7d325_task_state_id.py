"""Point each Task and lane change at its state's row by id.

Both columns are added empty and filled from the Board machine's active version: a lane label resolves to the state it
spells by key, by an alias or by `lane_id`'s spelling of either. A lane the machine lacks, which an older version had,
keeps NULL. The label columns stay the stored truth, so a rerun fills only a row still empty.

Revision ID: b9c4e1a7d325
Revises: a7d3c915e2b6
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b9c4e1a7d325"
down_revision: str | tuple[str, ...] | None = "a7d3c915e2b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BOARD = "Board"
#: Each table, with the column that holds its lane label.
_LABELS = {"tasks": "state", "lane_changes": "new_status"}


def _lane_id(label: str) -> str:
    return label.lower().replace(" ", "_")


def _resolver(bind: sa.Connection) -> dict[str, str]:
    """The id of the Board state each label of its keys, aliases and their `lane_id` spellings names."""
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
    names = {key: key for key in ids}
    for key, body in states.items():
        for alias in (body or {}).get("aliases", ()):
            names |= {_lane_id(alias): key, alias: key}
    return {label: ids[key] for label, key in names.items() if key in ids}


def upgrade() -> None:
    bind = op.get_bind()
    for table in _LABELS:
        if "state_id" not in {column["name"] for column in sa.inspect(bind).get_columns(table)}:
            op.add_column(table, sa.Column("state_id", sa.String(36), nullable=True))
    resolved = _resolver(bind)
    for table, label in _LABELS.items():
        held = bind.execute(sa.text(f"SELECT DISTINCT {label} FROM {table} WHERE state_id IS NULL")).scalars().all()
        for spelled in held:
            if found := resolved.get(spelled) or resolved.get(_lane_id(spelled)):
                bind.execute(
                    sa.text(f"UPDATE {table} SET state_id = :id WHERE {label} = :label AND state_id IS NULL"),
                    {"id": found, "label": spelled},
                )


def downgrade() -> None:
    for table in _LABELS:
        op.drop_column(table, "state_id")
