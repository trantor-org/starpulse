"""Spell each stored watch on a named fact as a test of the stored field that holds it.

A policy that watches one gets a new version of it, and its older versions keep their spelling as history.

Revision ID: a9d4c1f7b3e2
Revises: c4a8e1f6b2d9
"""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import uuid7

import sqlalchemy as sa
from alembic import op

revision: str = "a9d4c1f7b3e2"
down_revision: str | tuple[str, ...] | None = "c4a8e1f6b2d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_POLICIES = sa.table("policies", sa.column("id", sa.String), sa.column("hash", sa.String))
_VERSIONS = sa.table(
    "policy_versions",
    sa.column("id", sa.String),
    sa.column("policy_id", sa.String),
    sa.column("hash", sa.String),
    sa.column("document", sa.JSON),
    sa.column("created_on", sa.DateTime),
)
#: Each fact a watch named, and the field a condition tests in its place.
_FIELDS = {
    "merged_finished": "finished_merge",
    "finished": "finished_unmerged",
    "pr_closed_unmerged": "closed_pulls",
    "pr_ready": "ready_pulls",
    "pr_failing": "failing_pulls",
    "pr_draft": "draft_pulls",
    "pr_conflicting": "conflicting_pulls",
    "phase_resumed": "resumed_phase",
    "owner_stale": "stale_owner",
    "session_ended": "ended_session",
    "session_dispatched": "dispatch_in",
    "session_pinned": "dispatch_held",
    "session_open": "open_session",
    "session_lost": "lost_session",
    "session_lost_spent": "lost_again",
    "session_silent": "silent_session",
    "settled_idle": "idle_settle",
    "start_failed": "failed_start",
    "start_failed_board": "board_start_failure",
}


def _binding(binding: Mapping[str, Any]) -> Mapping[str, Any]:
    hook = binding["hook"]
    if hook["point"] != "condition" or (field := _FIELDS.get(hook.get("fact"))) is None:
        return binding
    test = {"subject": "task", "field": field, "op": "set"}
    return {
        **binding,
        "hook": {key: value for key, value in hook.items() if key != "fact"},
        "condition": {"all": [test]},
    }


def upgrade() -> None:
    db = op.get_bind()
    for policy, governing in db.execute(sa.select(_POLICIES.c.id, _POLICIES.c.hash)).all():
        query = sa.select(_VERSIONS.c.document).where(_VERSIONS.c.policy_id == policy)
        if governing is not None:
            query = query.where(_VERSIONS.c.hash == governing)
        document = db.execute(query.order_by(_VERSIONS.c.id.desc()).limit(1)).scalar()
        if document is None:
            continue
        spelled = {**document, "bindings": [_binding(each) for each in document["bindings"]]}
        if spelled == document:
            continue
        # the hash a write of this document takes, so the owner's next apply of the same one changes nothing
        digest = sha256(json.dumps(spelled, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        written = datetime.now(UTC).replace(tzinfo=None)
        row = {"id": str(uuid7()), "policy_id": policy, "hash": digest, "document": spelled, "created_on": written}
        db.execute(_VERSIONS.insert().values(row))
        if governing is not None:
            db.execute(_POLICIES.update().where(_POLICIES.c.id == policy).values(hash=digest))


def downgrade() -> None:
    """Nothing to undo: the previous release applies its own policy files over these."""
