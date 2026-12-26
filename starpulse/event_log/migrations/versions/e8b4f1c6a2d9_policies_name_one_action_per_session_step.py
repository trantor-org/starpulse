"""Rename the session actions in each stored policy, as a new version of it: `launch`, `freeze`, `thaw` and `stop`.

A policy's older versions keep the names they were written with, as its history. A waiting run of a start takes the new
name too, so the actor that sends the start again still ends it.

Revision ID: e8b4f1c6a2d9
Revises: d7c2a5f9e3b1
"""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import uuid7

import sqlalchemy as sa
from alembic import op

revision: str = "e8b4f1c6a2d9"
down_revision: str | tuple[str, ...] | None = "d7c2a5f9e3b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RENAMED = {"start_session": "launch", "pause_session": "freeze", "resume_session": "thaw", "stop_session": "stop"}
_POLICIES = sa.table("policies", sa.column("id", sa.String), sa.column("hash", sa.String))
_VERSIONS = sa.table(
    "policy_versions",
    sa.column("id", sa.String),
    sa.column("policy_id", sa.String),
    sa.column("hash", sa.String),
    sa.column("document", sa.JSON),
    sa.column("created_on", sa.DateTime),
)
_RUNS = sa.table("action_runs", sa.column("kind", sa.String), sa.column("outcome", sa.String))


def _binding(binding: Mapping[str, Any], names: Mapping[str, str]) -> dict[str, Any]:
    """`binding` with its action's kind, and a `failed_action` hook's value, spelled as `names` has them."""
    renamed = dict(binding)
    if action := renamed.get("action"):
        renamed["action"] = {**action, "kind": names.get(action["kind"], action["kind"])}
    hook = renamed["hook"]
    if hook.get("field") == "failed_action" and hook.get("value") in names:
        renamed["hook"] = {**hook, "value": names[hook["value"]]}
    return renamed


def _rename(names: Mapping[str, str]) -> None:
    """Write a new version of each policy whose governing version, or last one where archived, spells a name of `names`."""
    db = op.get_bind()
    for policy, governing in db.execute(sa.select(_POLICIES.c.id, _POLICIES.c.hash)).all():
        query = sa.select(_VERSIONS.c.document).where(_VERSIONS.c.policy_id == policy)
        if governing is not None:
            query = query.where(_VERSIONS.c.hash == governing)
        document = db.execute(query.order_by(_VERSIONS.c.id.desc()).limit(1)).scalar()
        if document is None:
            continue
        renamed = {**document, "bindings": [_binding(each, names) for each in document["bindings"]]}
        if renamed == document:
            continue
        # the hash a write of this document takes, so the owner's next apply of the same one changes nothing
        digest = sha256(json.dumps(renamed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        written = datetime.now(UTC).replace(tzinfo=None)
        row = {"id": str(uuid7()), "policy_id": policy, "hash": digest, "document": renamed, "created_on": written}
        db.execute(_VERSIONS.insert().values(row))
        if governing is not None:
            db.execute(_POLICIES.update().where(_POLICIES.c.id == policy).values(hash=digest))
    for old, new in names.items():
        db.execute(_RUNS.update().where(_RUNS.c.kind == old, _RUNS.c.outcome == "waiting").values(kind=new))


def upgrade() -> None:
    _rename(_RENAMED)


def downgrade() -> None:
    _rename({new: old for old, new in _RENAMED.items()})
