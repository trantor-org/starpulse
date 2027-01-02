"""Have rules decide the messages the task actor sends, on a board that restarts by rule.

A board holding a rule on `session_due` `lost` or a `wake` rule: the shipped rule of each message cause still without one
is added to one of its policies. A board holding neither is left as it is. A downgrade takes back each version this wrote
that still governs.

Revision ID: a3e7c1f9b5d2
Revises: a1f7c3e9d5b2
"""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import uuid7

import sqlalchemy as sa
from alembic import op

revision: str = "a3e7c1f9b5d2"
down_revision: str | tuple[str, ...] | None = "a1f7c3e9d5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The shipped rule of each message cause: its name and the kind of its action, which says the cause's own words.
_SHIPPED = {
    "answer": ("deliver-an-answer", "wake"),
    "question": ("ask-the-session-an-open-question", "send_message"),
    "blocker_done": ("re-check-a-done-blocker", "send_message"),
    "criteria_owed": ("say-the-criteria-still-owed", "wake"),
    "review_refused": ("say-why-review-was-refused", "send_message"),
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


def _shipped(cause: str) -> dict[str, Any]:
    name, kind = _SHIPPED[cause]
    hook = {"point": "task_change", "field": "session_due", "value": cause}
    return {"name": name, "hook": hook, "action": {"kind": kind, "text": "{reason}"}}


def _causes(binding: Mapping[str, Any]) -> set[str]:
    hooks = [binding["hook"], *binding.get("also", ())]
    return {hook["value"] for hook in hooks if hook.get("field") == "session_due"}


def _restarts(document: Mapping[str, Any]) -> bool:
    return any(
        "lost" in _causes(binding) or binding.get("action", {}).get("kind") == "wake"
        for binding in document["bindings"]
    )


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
    covered = {cause for document in held.values() for binding in document["bindings"] for cause in _causes(binding)}
    if not (added := [_shipped(cause) for cause in _SHIPPED if cause not in covered]):
        return

    def preference(policy: str) -> tuple[bool, bool, str]:  # a policy that is on and holds the restart rules first
        document = held[policy]
        holds = any(binding["hook"].get("field") == "session_due" for binding in document["bindings"])
        return (not document.get("on"), not holds, document["name"])

    home = min(restarting, key=preference)
    spelled = {**held[home], "bindings": [*held[home]["bindings"], *added]}
    # the hash a write of this document takes, so the owner's next apply of the same one changes nothing
    digest = sha256(json.dumps(spelled, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    written = datetime.now(UTC).replace(tzinfo=None)
    row = {"id": str(uuid7()), "policy_id": home, "hash": digest, "document": spelled, "created_on": written}
    db.execute(_VERSIONS.insert().values(row))
    db.execute(_POLICIES.update().where(_POLICIES.c.id == home).values(hash=digest))


def _wrote(new: Mapping[str, Any], old: Mapping[str, Any]) -> bool:
    """Whether `new` is what this upgrade writes over `old`."""
    shipped = [_shipped(cause) for cause in _SHIPPED]
    kept, added = new["bindings"][: len(old["bindings"])], new["bindings"][len(old["bindings"]) :]
    return bool(added) and new == {**old, "bindings": kept + added} and all(each in shipped for each in added)


def downgrade() -> None:
    db = op.get_bind()
    for policy, governing in db.execute(sa.select(_POLICIES.c.id, _POLICIES.c.hash)).all():
        query = sa.select(_VERSIONS.c.id, _VERSIONS.c.hash, _VERSIONS.c.document).where(_VERSIONS.c.policy_id == policy)
        last = db.execute(query.order_by(_VERSIONS.c.id.desc()).limit(2)).all()
        if len(last) == 2 and last[0].hash == governing and _wrote(last[0].document, last[1].document):
            db.execute(_VERSIONS.delete().where(_VERSIONS.c.id == last[0].id))
            db.execute(_POLICIES.update().where(_POLICIES.c.id == policy).values(hash=last[1].hash))
