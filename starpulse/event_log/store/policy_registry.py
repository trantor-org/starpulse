"""The named policies the store holds: each written whole, every write of one kept and read by its version's hash. A
write governs as soon as it commits; an archive only leaves the policy with no governing version."""

import json
import threading
import weakref
from collections.abc import Callable, Mapping, Sequence
from hashlib import sha256
from typing import TYPE_CHECKING, Any, NamedTuple

import _starpulse_board
from sqlalchemy import Connection, Engine, or_, select

from starpulse.contracts.requests.writer import writer
from starpulse.contracts.values.store_values import PolicyEnd
from starpulse.event_log.database.pinned import writing
from starpulse.event_log.machines.held import drop, forget
from starpulse.event_log.machines.held import held as held_read
from starpulse.event_log.schema.tables import adapter_config
from starpulse.event_log.store.tables import policies, policy_versions
from starpulse.event_log.store.task_lists import TaskLists

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.log.event_log import EventLog
    from starpulse.event_log.wakes.wake import StopEvent

#: What every write and archive moves, in its own transaction: each policy's governing version, which a running board
#: follows, the versions ever written, and the adapters enabled, which a policy's `requires` reads. The commit watch reads
#: it after every commit, so the versions are counted once, not once per policy: a count per policy scans them all each time.
REVISION = (
    f'SELECT "id", "hash", (SELECT count(*) FROM "{policy_versions.name}"),'
    f' (SELECT group_concat("name") FROM (SELECT "name" FROM "{adapter_config.name}" WHERE "enabled" ORDER BY "name"))'
    f' FROM "{policies.name}" ORDER BY "id"'
)


#: How many policy writes this process made on each engine: `kept` reads again after one before the commit watch sees it.
_WRITES: weakref.WeakKeyDictionary[Engine, int] = weakref.WeakKeyDictionary()
_WRITES_LOCK = threading.Lock()


class StateRef(NamedTuple):
    """The state one end (`from`, `to`) of a binding's Transition hook named."""

    binding: str
    end: PolicyEnd
    machine_state_id: str


class PolicyVersion(NamedTuple):
    id: str
    version: str
    document: Mapping[str, Any]
    #: Why the policy was archived; None for a governing one and an archive that gave no reason.
    archive_reason: str | None = None


#: One row of each policy's version, which every write of it adds: each holds the same document.
_WRITTEN = policy_versions.alias()
GOVERNING = select(policies.c.id, policies.c.name, policies.c.hash, policy_versions.c.document).join_from(
    policies,
    policy_versions,
    policy_versions.c.id
    == select(_WRITTEN.c.id)
    .where(_WRITTEN.c.hash == policies.c.hash, _WRITTEN.c.policy_id == policies.c.id)
    .limit(1)
    .correlate(policies)
    .scalar_subquery(),
)


class PolicyRegistry:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        #: The owner's kinds and types, which a policy names by key.
        self.lists = TaskLists(engine)

    def put(self, document: Mapping[str, Any], states: Sequence[StateRef]) -> PolicyVersion:
        """Make `document` the version of the policy it names, its Transition hooks resolved to `states`."""
        digest = sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        from starpulse.event_log.writer.writes import PutPolicy  # noqa: PLC0415 -- loading a board loads no pydantic

        by, refs = writer(), [ref._asdict() for ref in states]
        write = PutPolicy(document=dict(document), digest=digest, states=refs, by=by)
        return PolicyVersion(self._saved(write, _starpulse_board.put_policy), digest, document)

    def write(
        self,
        act: Mapping[str, str | None],
        document: Mapping[str, Any] | None = None,
        *,
        declared: Mapping[str, Any] | None = None,
        report_overlaps: bool = False,
    ) -> Mapping[str, Any]:
        """What the store made of the policy write `act`: the writer judges it over the store and makes it, `document`
        being what `WritePolicy` takes for that act and `declared` what the caller alone knows."""
        from starpulse.event_log.writer.writes import WritePolicy  # noqa: PLC0415 -- loading a board loads no pydantic

        write = WritePolicy(
            act=dict(act),
            document=dict(document or {}),
            report_overlaps=report_overlaps,
            declared=dict(declared or {}),
            by=writer(),
        )
        return self._saved(write, _starpulse_board.write_policy)

    def _saved(self, write: Any, rules: Callable[[Connection, str], str]) -> Any:
        """What `write` answered, made by the store's writer, or here by its `rules` when none holds the store."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic

        try:
            if (answer := client.send(self._engine.url.database, write)) is not None:
                drop(self._engine)
                return answer
            # under the write lock from the rules' first read, so two cannot both create a name
            with writing(self._engine) as db:
                forget(db)
                return json.loads(rules(db, write.model_dump_json()))
        finally:  # after the commit, and after a failure too: a write of unknown outcome may have landed
            with _WRITES_LOCK:
                _WRITES[self._engine] = _WRITES.get(self._engine, 0) + 1

    @staticmethod
    def running(db: Connection) -> bool:
        """Whether a governing policy is on, held until a policy is written or archived."""
        return held_read(
            db,
            "policies.running",
            REVISION,
            lambda: any(
                document.get("on")
                for (document,) in db.execute(GOVERNING.with_only_columns(policy_versions.c.document))
            ),
        )

    def governing(self) -> list[PolicyVersion]:
        """The governing version of every policy not archived, by name."""
        with self._engine.connect() as db:
            return [
                PolicyVersion(row.id, row.hash, row.document) for row in db.execute(GOVERNING.order_by(policies.c.name))
            ]

    def retired(self) -> list[PolicyVersion]:
        """The last version written of every archived policy, by name."""
        query = (
            select(
                policies.c.id,
                policies.c.name,
                policies.c.archive_reason,
                policy_versions.c.hash,
                policy_versions.c.document,
            )
            .join(policy_versions, policy_versions.c.policy_id == policies.c.id)
            .where(policies.c.hash.is_(None))
            .order_by(policies.c.name, policy_versions.c.id)  # ids are UUIDv7s, so the last write comes last
        )
        with self._engine.connect() as db:
            found = {
                row.name: PolicyVersion(row.id, row.hash, row.document, row.archive_reason) for row in db.execute(query)
            }
        return list(found.values())

    def find(self, ref: str) -> tuple[PolicyVersion, bool] | None:
        """The policy `ref` names by name or id, its last version where it is archived, and whether it is."""
        named = GOVERNING.where(or_(policies.c.name == ref, policies.c.id == ref))
        with self._engine.connect() as db:
            if row := db.execute(named).first():
                return PolicyVersion(row.id, row.hash, row.document), False
        found = next((each for each in self.retired() if ref in (each.document["name"], each.id)), None)
        return None if found is None else (found, True)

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

    def retire(self, name: str, reason: str | None = None) -> bool:
        """Leave the policy `name` with no governing version, keeping every write and `reason`; False when it had none."""
        from starpulse.event_log.writer.writes import RetirePolicy  # noqa: PLC0415 -- loading a board loads no pydantic

        return self._saved(RetirePolicy(policy=name, by=writer(), reason=reason), _starpulse_board.retire_policy)


def revision(engine: Engine) -> tuple[Any, ...]:
    """What `REVISION` reads now: it differs after each write or archive of a policy."""
    with engine.connect() as db:
        return tuple(db.exec_driver_sql(REVISION).all())


def kept(log: EventLog) -> Callable[[], tuple[Any, ...]]:
    """`revision(log.engine)`, read again only after a commit moved it or a policy write in this process was answered: the
    commit watch reads `REVISION` once per commit for every reader of it, so a caller that asks for each task it judges pays
    no statement. A write in another process is seen once the watch wakes. A store in memory has no watch and reads each
    time."""
    if log.file is None:
        return lambda: revision(log.engine)
    lock, held = threading.Lock(), []

    def read() -> tuple[Any, ...]:
        with lock:
            # before the read, so a commit during it reads again next time
            moved = (log.signal_version(REVISION), _WRITES.get(log.engine, 0))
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
