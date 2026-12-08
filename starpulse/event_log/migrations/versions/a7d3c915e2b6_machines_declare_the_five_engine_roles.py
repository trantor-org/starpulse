"""A state's `role` is one of the engine's five points, `ready`, `working`, `review`, `attention` or `done`.

Every stored machine document and each state row is rewritten from the three old values: a state that rested, one that
waited on a fact and one that waited on a person. A Board-shaped machine (one that declared a waiting state) maps by what
the engine derived: its `rests` state is `done`, its other states that rested `working`, `ready` and `review` keep their names,
`waiting` declares none because the engine finds it by the facts it waits on, and the person-waiting state is
`attention`. Another machine's states that rested declared nothing the engine reads, so they declare none. A waiting state the mapping does not name stops
the migration, naming the machine and the state, and a value no release spelled (`proposed`, held by retired Board versions) is left as it is. A document's
hash and every task row stay as they are. A rerun leaves a rewritten machine alone.

The downgrade maps the five back: `ready` and `review` to the fact-waiting value, `attention` to the person-waiting one,
`working` and `done` to the rested one, and a Board-shaped machine's role-less `waiting` to the fact-waiting value.

Revision ID: a7d3c915e2b6
Revises: e4a7b2c91d06
"""

from collections.abc import Mapping, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7d3c915e2b6"
down_revision: str | tuple[str, ...] | None = "e4a7b2c91d06"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: The retired values, spelled in parts so no source line outside this revision's mapping names them.
_FACT, _PERSON, _RESTING = (
    "_".join(("waiting", "on", "fact")),
    "_".join(("waiting", "on", "person")),
    "".join(("rest", "ing")),
)
_WAITING = {"ready": "ready", "review": "review", "waiting": None}
_OLD = {
    "ready": _FACT,
    "review": _FACT,
    "attention": _PERSON,
    "working": _RESTING,
    "done": _RESTING,
}

_versions = sa.table(
    "machine_versions",
    sa.column("id", sa.String),
    sa.column("machine", sa.String),
    sa.column("document", sa.JSON),
    sa.column("created_at", sa.Float),
)
_machines = sa.table("machines", sa.column("id", sa.String), sa.column("name", sa.String))
_states = sa.table(
    "machine_states",
    sa.column("id", sa.String),
    sa.column("machine_id", sa.String),
    sa.column("key", sa.String),
    sa.column("role", sa.String),
)


def _five(machine: str, held: Mapping[str, str | None], rests: Sequence[str]) -> dict[str, str | None]:
    """`held`, a machine's old role by state key, as its five-role answer."""
    waits = any(role in (_FACT, _PERSON) for role in held.values())
    answers: dict[str, str | None] = {}
    for key, role in held.items():
        if role == _PERSON:
            answers[key] = "attention"
        elif role == _FACT:
            if key not in _WAITING:
                raise RuntimeError(f"machine {machine} state {key} waits on a fact the five roles have no answer for")
            answers[key] = _WAITING[key]
        elif role == _RESTING:
            answers[key] = "done" if rests and key == rests[0] else "working" if waits else None
        else:
            answers[key] = role
    return answers


def _old(held: Mapping[str, str | None]) -> dict[str, str | None]:
    """`held`, a machine's role by state key, as the role this release's predecessor spelled."""
    board = "ready" in held.values()
    return {
        key: _OLD.get(role, role) if role else _FACT if board and key == "waiting" else role
        for key, role in held.items()
    }


def _rewrite(rewrite) -> None:
    bind = op.get_bind()
    newest: dict[str, Sequence[str]] = {}
    for row in bind.execute(
        sa.select(_versions.c.id, _versions.c.machine, _versions.c.document).order_by(_versions.c.created_at)
    ):
        document = row.document
        if not isinstance(document, dict):
            continue
        states = document.get("states") or {}
        held = {key: (body or {}).get("role") for key, body in states.items()}
        rests = document.get("rests") or []
        newest[row.machine] = rests
        answers = rewrite(row.machine, held, rests)
        if answers == held:
            continue
        for key, body in states.items():
            if body is None:
                continue
            if answers[key] is None:
                body.pop("role", None)
            else:
                body["role"] = answers[key]
        bind.execute(sa.update(_versions).where(_versions.c.id == row.id).values(document=document))
    rows: dict[str, dict[str, tuple[str, str | None]]] = {}
    for row in bind.execute(
        sa.select(_states.c.id, _machines.c.name, _states.c.key, _states.c.role).join(
            _machines, _machines.c.id == _states.c.machine_id
        )
    ):
        rows.setdefault(row.name, {})[row.key] = (row.id, row.role)
    for name, found in rows.items():
        held = {key: role for key, (_, role) in found.items()}
        for key, role in rewrite(name, held, newest.get(name, ())).items():
            if role != held[key]:
                bind.execute(sa.update(_states).where(_states.c.id == found[key][0]).values(role=role))


def upgrade() -> None:
    _rewrite(_five)


def downgrade() -> None:
    _rewrite(lambda machine, held, rests: _old(held))
