"""The named policies the store holds: each written whole, every write of one kept and read by its version's hash. A
write governs as soon as it commits; an archive only leaves the policy with no governing version."""

import json
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from hashlib import sha256
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import Connection, Engine, delete, insert, select, update
from sqlalchemy.dialects import sqlite

from starpulse.contracts.stamps import utc
from starpulse.contracts.store_values import PolicyEnd
from starpulse.contracts.writer import writer
from starpulse.event_log import changes
from starpulse.event_log.held import drop, forget
from starpulse.event_log.held import held as held_read
from starpulse.event_log.store.tables import policies, policy_states, policy_versions
from starpulse.event_log.tables import adapter_config

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.event_log import EventLog
    from starpulse.event_log.wake import StopEvent

#: What every write and archive moves, in its own transaction: each policy's governing version, which a running board
#: follows, and the adapters enabled, which a policy's `requires` reads.
REVISION = (
    f'SELECT "id", "hash", (SELECT count(*) FROM "{policy_versions.name}" WHERE "policy_id" = "{policies.name}"."id"),'
    f' (SELECT group_concat("name") FROM (SELECT "name" FROM "{adapter_config.name}" WHERE "enabled" ORDER BY "name"))'
    f' FROM "{policies.name}" ORDER BY "id"'
)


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
        from starpulse.event_log.writer.writes import PutPolicy  # noqa: PLC0415 -- loading a board loads no pydantic

        by, refs = writer(), [ref._asdict() for ref in states]
        if (held := self._sent(PutPolicy(document=dict(document), digest=digest, states=refs, by=by))) is not None:
            return PolicyVersion(held, digest, document)
        upsert = sqlite.insert(policies).values(name=document["name"], hash=digest, created_by=by, updated_by=by)
        upsert = upsert.on_conflict_do_update(index_elements=[policies.c.name], set_={"hash": digest, "updated_by": by})
        with self._engine.begin() as db:
            forget(db)
            # one statement, and the first: it takes the write lock, so two first writes of a name cannot both create it
            held = db.execute(upsert.returning(policies.c.id)).scalar_one()
            write = {"policy_id": held, "hash": digest, "document": dict(document), "created_on": utc(time.time())}
            db.execute(insert(policy_versions).values(write))
            db.execute(delete(policy_states).where(policy_states.c.policy_id == held))
            if states:
                db.execute(insert(policy_states), [ref._asdict() | {"policy_id": held} for ref in states])
            changes.raise_change(db, changes.POLICY, {})
        return PolicyVersion(held, digest, document)

    def _sent(self, write: Any) -> Any:
        """The store writer's answer to `write`, None when no writer holds the store."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic

        answer = client.send(self._engine.url.database, write)
        if answer is not None:
            drop(self._engine)
        return answer

    @staticmethod
    def running(db: Connection) -> bool:
        """Whether a governing policy is on, held until a policy is written or archived."""
        return held_read(
            db,
            "policies.running",
            REVISION,
            lambda: any(
                document.get("on")
                for (document,) in db.execute(_GOVERNING.with_only_columns(policy_versions.c.document))
            ),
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

    def retired(self) -> list[PolicyVersion]:
        """The last version written of every archived policy, by name."""
        query = (
            select(policies.c.id, policies.c.name, policy_versions.c.hash, policy_versions.c.document)
            .join(policy_versions, policy_versions.c.policy_id == policies.c.id)
            .where(policies.c.hash.is_(None))
            .order_by(policies.c.name, policy_versions.c.id)  # ids are UUIDv7s, so the last write comes last
        )
        with self._engine.connect() as db:
            found = {row.name: PolicyVersion(row.id, row.hash, row.document) for row in db.execute(query)}
        return list(found.values())

    def find(self, ref: str) -> tuple[PolicyVersion, bool] | None:
        """The policy `ref` names by name or id, its last version where it is archived, and whether it is."""
        for read, archived in ((self.governing, False), (self.retired, True)):
            if found := next((each for each in read() if ref in (each.document["name"], each.id)), None):
                return found, archived
        return None

    def running_policies(self) -> list[PolicyVersion]:
        """The governing policies that are on and miss no adapter they require."""
        enabled = self.enabled_adapters()
        return [
            each for each in self.governing() if each.document.get("on") and not self.missing(each.document, enabled)
        ]

    def enabled_adapters(self) -> set[str]:
        with self._engine.connect() as db:
            return set(db.execute(select(adapter_config.c.name).where(adapter_config.c.enabled)).scalars())

    def missing(self, document: Mapping[str, Any], enabled: set[str] | None = None) -> list[str]:
        """The adapters `document` requires that are not enabled, which leave the policy skipped."""
        required = document.get("requires") or []  # an explicit null names none
        held = self.enabled_adapters() if required and enabled is None else enabled
        return [name for name in required if name not in (held or set())]

    def shown(self, found: PolicyVersion, enabled: set[str] | None = None) -> dict[str, Any]:
        """`found`'s document with its id and version, and where it `requires` adapters the ones `enabled` lacks."""
        shown = {"missing": self.missing(found.document, enabled)} if "requires" in found.document else {}
        return {**found.document, **shown, "id": found.id, "version": found.version}

    def document(self, version: str) -> Mapping[str, Any] | None:
        """The document of the version `version` hashes, governing or not."""
        query = select(policy_versions.c.document).where(policy_versions.c.hash == version).limit(1)
        with self._engine.connect() as db:
            return db.execute(query).scalar()

    def retire(self, name: str) -> bool:
        """Leave the policy `name` with no governing version, keeping every write; False when it had none."""
        from starpulse.event_log.writer.writes import RetirePolicy  # noqa: PLC0415 -- loading a board loads no pydantic

        if (found := self._sent(RetirePolicy(policy=name, by=writer()))) is not None:
            return found
        governing = update(policies).where(policies.c.name == name, policies.c.hash.is_not(None))
        archived = governing.values(hash=None, updated_by=writer())
        with self._engine.begin() as db:
            forget(db)
            found = db.execute(archived.returning(policies.c.id)).scalar()
            if found is None:
                return False
            db.execute(delete(policy_states).where(policy_states.c.policy_id == found))
            changes.raise_change(db, changes.POLICY, {})
        return True


def revision(engine: Engine) -> tuple[Any, ...]:
    """What `REVISION` reads now: it differs after each write or archive of a policy."""
    with engine.connect() as db:
        return tuple(db.exec_driver_sql(REVISION).all())


def kept(log: EventLog) -> Callable[[], tuple[Any, ...]]:
    """`revision(log.engine)`, read again only after a commit moved it: the commit watch reads `REVISION` once per commit
    for every reader of it, so a caller that asks for each task it judges pays no statement. A store in memory has no watch
    and reads each time."""
    if log.file is None:
        return lambda: revision(log.engine)
    lock, held = threading.Lock(), []

    def read() -> tuple[Any, ...]:
        with lock:
            moved = log.signal_version(REVISION)  # before the read, so a commit during it reads again next time
            if not held or held[0] != moved:
                held[:] = [moved, revision(log.engine)]
            return held[1]

    return read


def follow_written(log: EventLog, written: Callable[[], None], stop: StopEvent) -> threading.Thread:
    """Call `written` once now and after each write or archive of a policy by any process, on a thread until `stop`."""
    thread = threading.Thread(
        target=log.run_on_wake,
        args=(stop, written, "policy: following the writes failed; retrying", REVISION),
        name="policy-follow",
        daemon=True,
    )
    thread.start()
    return thread
