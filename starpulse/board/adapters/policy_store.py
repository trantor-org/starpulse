"""The policy tables of StarPulse's store, and the loader that reads them.

Policy is stored like machines: `starpulse_policy_versions` keeps every policy ever activated by the hash of its document, and
`starpulse_policy_active` names the one that governs. A store whose active row is absent holds no policy and is governed by
today's files: `load` then answers the policy `files` builds. `write` adds a version and activates it; the operator's chain
and a later API route are its writers.
"""

import json
import time
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from sqlalchemy import (
    JSON,
    Column,
    Connection,
    Engine,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    delete,
    inspect,
    insert,
    select,
)
from sqlalchemy.engine import make_url

from starpulse.board.model.policy import Policy, guards_of
from starpulse.board.model.policy_diff import Rows, policy_of, rows
from starpulse.board.model.rules import load as load_rules
from starpulse.event_log.tables import metadata, uuid_id

__all__ = [
    "active",
    "create_missing",
    "current",
    "held",
    "load",
    "stored",
    "stored_rows",
    "version",
    "versions",
    "write",
]

#: Every policy ever activated, kept by the hash of its document (the table rows `rows` gives). Nothing prunes or rewrites it.
versions = Table(
    "starpulse_policy_versions",
    metadata,
    uuid_id(),
    Column("hash", String, nullable=False, unique=True),
    Column("document", JSON, nullable=False),
    Column("created_at", Float, nullable=False),
)
#: The version that governs: one row, `slot` 1.
active = Table(
    "starpulse_policy_active",
    metadata,
    uuid_id(),
    Column("slot", Integer, nullable=False, unique=True),
    Column("policy_version_id", String, ForeignKey("starpulse_policy_versions.id"), nullable=False),
    Column("activated_at", Float, nullable=False),
)
#: The same two tables before revision 8b26433ee2d7. The operator's chain may write a store `starpulse migrate` has not reached,
#: and the revisions before 8b26433ee2d7 read these columns, so a missing table is created this way.
_before_uuid_id = MetaData()
_old_versions = Table(
    versions.name,
    _before_uuid_id,
    Column("hash", String, primary_key=True),
    Column("document", JSON, nullable=False),
    Column("created_at", Float, nullable=False),
)
_old_active = Table(
    active.name,
    _before_uuid_id,
    Column("id", Integer, primary_key=True, autoincrement=False),
    Column("hash", String, ForeignKey(f"{versions.name}.hash"), nullable=False),
    Column("activated_at", Float, nullable=False),
)

_V, _A = f'"{versions.name}"', f'"{active.name}"'
_SELECT = f'SELECT {_V}."document" FROM {_V} JOIN {_A} ON'
_STORED = f'{_SELECT} {_A}."policy_version_id" = {_V}."id"'
_STORED_BY_HASH = f'{_SELECT} {_A}."hash" = {_V}."hash"'


def stored(db: Connection, query: str = _STORED) -> Policy:
    """The policy the active version holds; empty when none is active."""
    document = stored_rows(db, query)
    return policy_of(document) if document else Policy()


def stored_rows(db: Connection, query: str = _STORED) -> Rows:
    """The table rows of the active version, as `write` stored them; empty when none is active."""
    document = db.exec_driver_sql(query).scalar()  # fixed SQL: a cold worker compiles no statement (`fixed_sql`)
    return json.loads(document) if document is not None else {}


def _by_hash(db: Connection) -> bool:
    return any(column["name"] == "hash" for column in inspect(db).get_columns(active.name))


def current(db: Connection) -> Policy:
    """`stored` of a store at any revision, `starpulse migrate` run or not."""
    return stored(db, _STORED_BY_HASH if _by_hash(db) else _STORED)


def create_missing(db: Connection) -> None:
    """Create each version table the store lacks, as the revisions `starpulse migrate` has yet to run expect it."""
    _before_uuid_id.create_all(db)


def version(db: Connection) -> str | None:
    """The hash of the active version, None when none is active."""
    return db.execute(select(versions.c.hash).join_from(active, versions)).scalar()


def write(db: Connection, policy: Policy) -> str:
    """Add `policy` as a version unless the store has it, make it the active one, and return its hash.

    A policy whose rules this wheel's board cannot read is a ValueError and writes nothing: the wheel that writes is the one that
    serves, so a store it cannot read never reaches a start."""
    load_rules(guards_of(policy))
    document = rows(policy)
    digest = sha256(json.dumps(document, sort_keys=True).encode()).hexdigest()
    now = time.time()
    old = _by_hash(db)
    kept, pointer = (_old_versions, _old_active) if old else (versions, active)
    key = kept.c.hash if old else kept.c.id
    found = db.execute(select(key).where(kept.c.hash == digest)).scalar()
    if found is None:
        added = insert(kept).values(hash=digest, document=document, created_at=now).returning(key)
        found = db.execute(added).scalar_one()
    named = {"id": 1, "hash": found} if old else {"slot": 1, "policy_version_id": found}
    db.execute(delete(pointer))
    db.execute(insert(pointer).values(**named, activated_at=now))
    return digest


def load(engine: Engine, files: Callable[[], Policy]) -> tuple[str, Policy]:
    """The policy that governs: `("database", policy)` when the store holds any, else `("files", files())`."""
    with engine.connect() as db:
        held = stored(db)
    return ("database", held) if held != Policy() else ("files", files())


def held(url: str) -> Policy | None:
    """The policy the store at `url` holds; None when it holds none (absent, not yet migrated, or no active version), which leaves the board
    with no guard, profile cell or watch until the policy chain fills it. A SQLite file that does not exist is not created;
    any other database error propagates, so a board never starts unguarded on a fault."""
    target = make_url(url)
    if (
        target.get_backend_name() == "sqlite"
        and target.database not in (None, ":memory:")
        and not Path(target.database).exists()
    ):
        return None
    engine = create_engine(url)
    try:
        with engine.connect() as db:
            inspector = inspect(db)
            tables = inspector.has_table(versions.name) and inspector.has_table(active.name)
            found = current(db) if tables else Policy()
    finally:
        engine.dispose()
    return found if found != Policy() else None
