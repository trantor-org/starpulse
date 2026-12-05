"""Give every stored machine and each of its states a row with an id.

Each machine is indexed from its active version, which can be stored under another machine of its shape,
a retired one from the newest stored under its name. A rerun leaves a machine it has indexed alone.

Revision ID: 0df6061643d3
Revises: 782dc198010a
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0df6061643d3"
down_revision: str | tuple[str, ...] | None = "782dc198010a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _derived(token: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, token))


def _role(state: dict) -> str | None:
    return "initial" if state.get("initial") else "final" if state.get("final") else state.get("role")


def upgrade() -> None:
    machines = op.create_table(
        "machines",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String, nullable=False, unique=True),
        if_not_exists=True,
    )
    states = op.create_table(
        "machine_states",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("machine_id", sa.String(36), sa.ForeignKey("machines.id"), nullable=False),
        sa.Column("key", sa.String, nullable=False),
        sa.Column("role", sa.String),
        sa.UniqueConstraint("machine_id", "key", name="uq_machine_states_key"),
        if_not_exists=True,
    )
    versions = sa.table(
        "starpulse_machine_versions",
        sa.column("id"),
        sa.column("machine"),
        sa.column("document", sa.JSON),
        sa.column("created_at"),
    )
    active = sa.table("starpulse_machine_active", sa.column("machine"), sa.column("machine_version_id"))
    newest_last = sa.select(versions.c.machine, versions.c.document).order_by(versions.c.created_at)
    running = sa.select(active.c.machine, versions.c.document).join(
        versions, versions.c.id == active.c.machine_version_id
    )
    bind = op.get_bind()
    indexed = set(bind.execute(sa.select(machines.c.name)).scalars())
    stored = dict(bind.execute(newest_last).all()) | dict(bind.execute(running).all())
    for name, document in stored.items():
        if name in indexed or not document.get("states"):
            continue
        machine = _derived(f"machines:{name}")
        bind.execute(sa.insert(machines).values(id=machine, name=name))
        rows = [
            {
                "id": _derived(f"machine_states:{name}:{key}"),
                "machine_id": machine,
                "key": key,
                "role": _role(body or {}),
            }
            for key, body in document["states"].items()
        ]
        bind.execute(sa.insert(states), rows)


def downgrade() -> None:
    """The tables are additive, so a downgrade keeps them."""
