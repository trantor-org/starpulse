"""Have rules decide the sessions the task actor restarts, on each governing policy of a board that restarted any.

A board holding a rule on `lost_session` or a `wake` rule: each `lost_session` rule becomes a `wake` rule on
`session_due` `lost`, narrowed to its lane, a `wake` rule with no words takes the ones the code added, and the shipped
rule of each restart cause still without one is added. A board holding neither is left as it is. A downgrade takes
back each version this wrote that still governs.

Revision ID: f1c8a3d6b9e2
Revises: c4a9e2f7b1d6
"""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import uuid7

import sqlalchemy as sa
from alembic import op

revision: str = "f1c8a3d6b9e2"
down_revision: str | tuple[str, ...] | None = "c4a9e2f7b1d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_WAKE = {"kind": "wake", "text": "Resume {task}"}
_LANES = {  # lane-rule: stored rule data, the lanes the shipped lost rule of a new board's policy file names
    "subject": "task",
    "field": "status",
    "op": "in",
    "value": ["in_progress", "review"],
}
#: The shipped rule of each restart cause: its name, and the condition it holds under.
_SHIPPED = {
    "lost": ("resume-a-lost-session", {"condition": {"all": [_LANES]}}),
    "start_unheard": ("restart-an-unheard-start", {}),
    "usage_limit": ("resume-after-a-usage-limit", {}),
    "events": ("resume-a-session-with-new-events", {}),
}
_POLICIES = sa.table("policies", sa.column("id", sa.String), sa.column("hash", sa.String))
_VERSIONS = sa.table(
    "policy_versions",
    sa.column("id", sa.String),
    sa.column("policy_id", sa.String),
    sa.column("hash", sa.String),
    sa.column("document", sa.JSON),
    sa.column("created_on", sa.DateTime),
)


def _due(cause: str) -> dict[str, str]:
    return {"point": "task_change", "field": "session_due", "value": cause}


def _without_loss(block: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """`block` with its test of `lost_session` taken as met, which the cause says; None when nothing is left to test."""
    if "subject" in block:
        return None if block["field"] == "lost_session" and block["op"] == "set" else block
    [(joined, parts)] = block.items()
    if not isinstance(parts, list):
        return block
    kept = [left for part in parts if (left := _without_loss(part)) is not None]
    if not kept or (joined == "any" and len(kept) < len(parts)):
        return None
    return {joined: kept}


def _resumes_the_lost(binding: Mapping[str, Any]) -> bool:
    return (
        binding["hook"]["point"] == "condition"
        and binding.get("action", {}).get("event") == "SESSION_RESUMED"
        and '"lost_session"' in json.dumps(binding.get("condition", {}))
    )


def _rewritten(binding: Mapping[str, Any]) -> Mapping[str, Any]:
    if _resumes_the_lost(binding):
        lane = {"subject": "task", "field": "status", "op": "is", "value": binding["hook"]["lane"]}
        rest = _without_loss(binding["condition"])
        tests = [lane] if rest is None else [lane, *rest.get("all", [rest])]
        return {**binding, "hook": _due("lost"), "condition": {"all": tests}, "action": _WAKE}
    action = binding.get("action", {})
    if action.get("kind") == "wake" and not action.get("text"):
        return {**binding, "action": _WAKE}
    return binding


def _restarts(document: Mapping[str, Any]) -> bool:
    return any(
        _resumes_the_lost(binding) or binding.get("action", {}).get("kind") == "wake"
        for binding in document["bindings"]
    )


def _shipped(cause: str) -> dict[str, Any]:
    name, condition = _SHIPPED[cause]
    return {"name": name, "hook": _due(cause), **condition, "action": _WAKE}


def upgrade() -> None:
    db = op.get_bind()
    held: dict[str, dict[str, Any]] = {}
    for policy, governing in db.execute(sa.select(_POLICIES.c.id, _POLICIES.c.hash)).all():
        query = sa.select(_VERSIONS.c.document).where(_VERSIONS.c.policy_id == policy, _VERSIONS.c.hash == governing)
        if document := db.execute(query.order_by(_VERSIONS.c.id.desc()).limit(1)).scalar():
            held[policy] = document
    restarting = [policy for policy, document in held.items() if _restarts(document)]
    if not restarting:
        return
    home = min(restarting, key=lambda policy: (not held[policy].get("on"), held[policy]["name"]))
    rewritten = {policy: [_rewritten(each) for each in document["bindings"]] for policy, document in held.items()}
    covered = {
        binding["hook"].get("value")
        for bindings in rewritten.values()
        for binding in bindings
        if binding["hook"].get("field") == "session_due"
    }
    added = [_shipped(cause) for cause in _SHIPPED if cause not in covered]
    for policy, document in held.items():
        spelled = {**document, "bindings": rewritten[policy] + (added if policy == home else [])}
        if spelled == document:
            continue
        # the hash a write of this document takes, so the owner's next apply of the same one changes nothing
        digest = sha256(json.dumps(spelled, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        written = datetime.now(UTC).replace(tzinfo=None)
        row = {"id": str(uuid7()), "policy_id": policy, "hash": digest, "document": spelled, "created_on": written}
        db.execute(_VERSIONS.insert().values(row))
        db.execute(_POLICIES.update().where(_POLICIES.c.id == policy).values(hash=digest))


def _wrote(new: Mapping[str, Any], old: Mapping[str, Any]) -> bool:
    """Whether `new` is what `upgrade` spells from `old`."""
    kept = [_rewritten(each) for each in old["bindings"]]
    added = new["bindings"][len(kept) :]
    shipped = [_shipped(cause) for cause in _SHIPPED]
    return new != old and new == {**old, "bindings": kept + added} and all(each in shipped for each in added)


def downgrade() -> None:
    db = op.get_bind()
    for policy, governing in db.execute(sa.select(_POLICIES.c.id, _POLICIES.c.hash)).all():
        query = sa.select(_VERSIONS.c.id, _VERSIONS.c.hash, _VERSIONS.c.document).where(_VERSIONS.c.policy_id == policy)
        last = db.execute(query.order_by(_VERSIONS.c.id.desc()).limit(2)).all()
        if len(last) == 2 and last[0].hash == governing and _wrote(last[0].document, last[1].document):
            db.execute(_VERSIONS.delete().where(_VERSIONS.c.id == last[0].id))
            db.execute(_POLICIES.update().where(_POLICIES.c.id == policy).values(hash=last[1].hash))
