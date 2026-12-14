"""The named policies the store holds: each written whole, every write of one kept and read by its version's hash. A
write governs as soon as it commits; an archive only leaves the policy with no governing version."""

import json
import time
from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Any, NamedTuple

from sqlalchemy import Connection, Engine, delete, insert, select, update
from sqlalchemy.dialects import sqlite

from starpulse.contracts.store_values import PolicyEnd
from starpulse.event_log import changes
from starpulse.event_log.store.tables import policies, policy_states, policy_versions
from starpulse.event_log.tables import worker_state

#: The state whose version every write and archive raises, in its own transaction: what a running board follows.
REVISION = "policy:revision"


class StateRef(NamedTuple):
    """The state one end (`from`, `to`) of a binding's Transition hook named."""

    binding: str
    end: PolicyEnd
    machine_state_id: str


class PolicyVersion(NamedTuple):
    id: str
    version: str
    document: Mapping[str, Any]


_GOVERNING = select(policies.c.id, policies.c.name, policies.c.hash, policy_versions.c.document).join(
    policy_versions, (policy_versions.c.policy_id == policies.c.id) & (policy_versions.c.hash == policies.c.hash)
)


class PolicyRegistry:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def put(self, document: Mapping[str, Any], states: Sequence[StateRef]) -> PolicyVersion:
        """Make `document` the version of the policy it names, its Transition hooks resolved to `states`."""
        digest = sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        upsert = sqlite.insert(policies).values(name=document["name"], hash=digest)
        upsert = upsert.on_conflict_do_update(index_elements=[policies.c.name], set_={"hash": digest})
        with self._engine.begin() as db:
            # one statement, and the first: it takes the write lock, so two first writes of a name cannot both create it
            held = db.execute(upsert.returning(policies.c.id)).scalar_one()
            write = {"policy_id": held, "hash": digest, "document": dict(document), "created_at": time.time()}
            db.execute(insert(policy_versions).values(write))
            db.execute(delete(policy_states).where(policy_states.c.policy_id == held))
            if states:
                db.execute(insert(policy_states), [ref._asdict() | {"policy_id": held} for ref in states])
            _revised(db)
        return PolicyVersion(held, digest, document)

    @staticmethod
    def running(db: Connection) -> bool:
        """Whether a governing policy is on, read in the open transaction `db`."""
        return any(
            document.get("on") for (document,) in db.execute(_GOVERNING.with_only_columns(policy_versions.c.document))
        )

    def governing(self, name: str | None = None) -> list[PolicyVersion]:
        """The governing version of every policy not archived, by name; only `name`'s when one is given."""
        query = _GOVERNING.order_by(policies.c.name)
        if name is not None:
            query = query.where(policies.c.name == name)
        with self._engine.connect() as db:
            # a version written twice joins twice; both rows hold the same document
            found = {row.name: PolicyVersion(row.id, row.hash, row.document) for row in db.execute(query)}
        return list(found.values())

    def document(self, version: str) -> Mapping[str, Any] | None:
        """The document of the version `version` hashes, governing or not."""
        query = select(policy_versions.c.document).where(policy_versions.c.hash == version).limit(1)
        with self._engine.connect() as db:
            return db.execute(query).scalar()

    def retire(self, name: str) -> bool:
        """Leave the policy `name` with no governing version, keeping every write; False when it had none."""
        archived = update(policies).where(policies.c.name == name, policies.c.hash.is_not(None)).values(hash=None)
        with self._engine.begin() as db:
            held = db.execute(archived.returning(policies.c.id)).scalar()
            if held is None:
                return False
            db.execute(delete(policy_states).where(policy_states.c.policy_id == held))
            _revised(db)
        return True


def _revised(db: Connection) -> None:
    now = time.time()
    first = sqlite.insert(worker_state).values(name=REVISION, state={}, version=1, updated_at=now)
    raised = {"version": worker_state.c.version + 1, "updated_at": now}
    db.execute(first.on_conflict_do_update(index_elements=[worker_state.c.name], set_=raised))
    changes.raise_change(db, changes.POLICY, {})
