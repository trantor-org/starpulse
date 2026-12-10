"""Write every rule and watch of the active board policy document as a binding of a named policy, then drop the document.

The rules become the bindings of `board-rules`, each refusing on a write hook point, and the watches those of `board-watches`, each
posting its event on a fact hook point, both in the document's order. The document's tables, `policy_versions` and `policy_active`,
are dropped and `policy_writes`, the named policies' version history, takes the name `policy_versions`. The document's lanes,
routes and exits are the Board machine's, its vocabularies the task type enum and its profile cells `[board] default_profiles`,
so the board reads none of them from the store.

The rows of the dropped tables are kept in one `settings` row, which `downgrade` restores them from, and deletes. A rollback to the
release before this one also carries the rules and watches written since: when either policy changed, the restored active document is
a new version holding them.

Revision ID: 6b2e9f41c7d3
Revises: a7d3f10c8e24
"""

import json
import time
import uuid
from collections.abc import Sequence
from hashlib import sha256
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "6b2e9f41c7d3"
down_revision: str | tuple[str, ...] | None = "a7d3f10c8e24"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_RULES, _WATCHES = "board-rules", "board-watches"
_KEPT = "migrations.6b2e9f41c7d3.policy_document"
_DOCUMENT = ("lanes", "routes", "exits", "watches", "rules", "vocabularies", "profiles", "tools")


def _digest(document: dict[str, Any]) -> str:
    return sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _rule(rule: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": "-".join("".join(c if c.isalnum() else " " for c in rule["reason"].lower()).split())[:64] or "rule",
        "hook": {"point": "write", **rule["on"]},
        "condition": {"none_of": [rule["require"]]},
        "refuse": {"reason": rule["reason"], "skill": rule["skill"] or "", "unless_actor": list(rule["unless_actor"])},
    }


def _watch(watch: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": f"{watch['lane']}-{watch['fact']}",
        "hook": {"point": "fact", "lane": watch["lane"], "fact": watch["fact"]},
        "action": {"kind": "post_event", "machine": "board", "event": watch["event"]},
    }


def _named(held: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`held` with a repeated binding name suffixed by its count, so a policy's bindings are named apart."""
    seen: dict[str, int] = {}
    for each in held:
        seen[each["name"]] = seen.get(each["name"], 0) + 1
        if seen[each["name"]] > 1:
            each["name"] = f"{each['name']}-{seen[each['name']]}"
    return held


def _put(db: sa.Connection, document: dict[str, Any], now: float) -> str:
    """Make `document` the governing version of the policy it names, unless it already is; the version's hash."""
    digest = _digest(document)
    found = db.execute(sa.text("SELECT id, hash FROM policies WHERE name = :name"), {"name": document["name"]}).first()
    if found is not None and found.hash == digest:
        return digest
    if found is None:
        policy = str(uuid.uuid7())
        db.execute(
            sa.text("INSERT INTO policies (id, name, hash) VALUES (:id, :name, :hash)"),
            {"id": policy, "name": document["name"], "hash": digest},
        )
    else:
        policy = found.id
        db.execute(sa.text("UPDATE policies SET hash = :hash WHERE id = :id"), {"id": policy, "hash": digest})
    db.execute(
        sa.text(
            "INSERT INTO policy_writes (id, policy_id, hash, document, created_at)"
            " VALUES (:id, :policy, :hash, :document, :now)"
        ),
        {"id": str(uuid.uuid7()), "policy": policy, "hash": digest, "document": json.dumps(document), "now": now},
    )
    return digest


def _keep(db: sa.Connection, wrote: dict[str, str]) -> None:
    """Keep the rows of the document tables, and the hash of each policy this revision wrote, in one settings row."""
    rows = {
        table: [dict(row._mapping) for row in db.execute(sa.text(f'SELECT * FROM "{table}"'))]  # noqa: S608
        for table in ("policy_versions", "policy_active")
    }
    if any(rows.values()):
        db.execute(
            sa.text('INSERT INTO settings (id, "key", value, updated_at) VALUES (:id, :key, :value, :now)'),
            {
                "id": str(uuid.uuid7()),
                "key": _KEPT,
                "value": json.dumps({"rows": rows, "wrote": wrote}),
                "now": time.time(),
            },
        )


def upgrade() -> None:
    db = op.get_bind()
    active = db.execute(
        sa.text("SELECT v.document FROM policy_versions v JOIN policy_active a ON a.policy_version_id = v.id")
    ).scalar()
    wrote: dict[str, str] = {}
    held = _json(active) if active is not None else None
    if isinstance(held, dict):
        now = time.time()
        rules = [_rule(r) for r in sorted(held.get("rules", ()), key=lambda r: r["position"])]
        watches = [_watch(w) for w in sorted(held.get("watches", ()), key=lambda w: (w["lane"], w["position"]))]
        for name, bindings in ((_RULES, rules), (_WATCHES, watches)):
            if bindings:
                wrote[name] = _put(db, {"name": name, "on": True, "bindings": _named(bindings)}, now)
    _keep(db, wrote)
    op.drop_table("policy_active")
    op.drop_table("policy_versions")
    op.drop_index("ix_policy_writes_hash", "policy_writes", if_exists=True)
    op.rename_table("policy_writes", "policy_versions")
    op.create_index("ix_policy_versions_hash", "policy_versions", ["hash"])


def _bound(db: sa.Connection, name: str) -> list[dict[str, Any]]:
    found = db.execute(
        sa.text(
            "SELECT v.document FROM policies p JOIN policy_versions v ON v.policy_id = p.id AND v.hash = p.hash"
            " WHERE p.name = :name LIMIT 1"
        ),
        {"name": name},
    ).scalar()
    return (_json(found) or {}).get("bindings", []) if found is not None else []


def _unbound(db: sa.Connection) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The rules and watches the two policies bind, as the document held them."""
    rules = [
        {
            "position": i,
            "on": {k: v for k, v in each["hook"].items() if k != "point"},
            "require": (each["condition"]["none_of"] or [{}])[0],
            "reason": each["refuse"]["reason"],
            "skill": each["refuse"].get("skill", ""),
            "unless_actor": each["refuse"].get("unless_actor", []),
        }
        for i, each in enumerate(_bound(db, _RULES))
    ]
    watches = [
        {"lane": each["hook"]["lane"], "fact": each["hook"]["fact"], "event": each["action"]["event"], "position": i}
        for i, each in enumerate(_bound(db, _WATCHES))
    ]
    return rules, watches


def _changed(db: sa.Connection, wrote: dict[str, str]) -> bool:
    """Whether a policy this revision wrote now holds another version, or one it never wrote exists."""
    now = {
        name: db.execute(sa.text("SELECT hash FROM policies WHERE name = :name"), {"name": name}).scalar()
        for name in (_RULES, _WATCHES)
    }
    return any(held != wrote.get(name) for name, held in now.items() if held is not None or name in wrote)


def downgrade() -> None:
    db = op.get_bind()
    rules, watches = _unbound(db)
    kept = db.execute(sa.text('SELECT value FROM settings WHERE "key" = :key'), {"key": _KEPT}).scalar()
    kept = _json(kept) if kept is not None else {"rows": {}, "wrote": {}}
    changed = _changed(db, kept["wrote"])
    op.drop_index("ix_policy_versions_hash", "policy_versions", if_exists=True)
    op.rename_table("policy_versions", "policy_writes")
    op.create_index("ix_policy_writes_hash", "policy_writes", ["hash"])
    op.create_table(
        "policy_versions",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("hash", sa.String(), nullable=False, unique=True),
        sa.Column("document", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
    )
    op.create_table(
        "policy_active",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("slot", sa.Integer(), nullable=False, unique=True),
        sa.Column("policy_version_id", sa.String(), sa.ForeignKey("policy_versions.id"), nullable=False),
        sa.Column("activated_at", sa.Float(), nullable=False),
    )
    for table, rows in kept["rows"].items():
        for row in rows:
            names = ", ".join(f'"{name}"' for name in row)
            db.execute(
                sa.text(f'INSERT INTO "{table}" ({names}) VALUES ({", ".join(f":{name}" for name in row)})'),  # noqa: S608
                row,
            )
    db.execute(sa.text('DELETE FROM settings WHERE "key" = :key'), {"key": _KEPT})
    if not (changed or (not kept["rows"] and (rules or watches))):
        return
    older = db.execute(
        sa.text("SELECT v.document FROM policy_versions v JOIN policy_active a ON a.policy_version_id = v.id")
    ).scalar()
    base = _json(older) if older is not None else {}
    document = (
        {key: [] for key in _DOCUMENT} | (base if isinstance(base, dict) else {}) | {"rules": rules, "watches": watches}
    )
    now = time.time()
    version = str(uuid.uuid7())
    db.execute(
        sa.text("INSERT INTO policy_versions (id, hash, document, created_at) VALUES (:id, :hash, :document, :now)"),
        {"id": version, "hash": _digest(document), "document": json.dumps(document), "now": now},
    )
    db.execute(sa.text("DELETE FROM policy_active"))
    db.execute(
        sa.text(
            "INSERT INTO policy_active (id, slot, policy_version_id, activated_at) VALUES (:id, 1, :version, :now)"
        ),
        {"id": str(uuid.uuid7()), "version": version, "now": now},
    )
