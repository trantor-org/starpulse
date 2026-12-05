"""The policy tables of StarPulse's store, and the loader that reads them.

Policy is stored like machines: `policy_versions` keeps every policy ever activated by the hash of its document, and
`policy_active` names the one that governs. A store whose active row is absent holds no policy and is governed by
today's files: `load` then answers the policy `files` builds. `write` adds a version and activates it; the operator's chain
and a later API route are its writers.
"""

import json
import time
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from sqlalchemy import (
    Connection,
    Engine,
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
from starpulse.event_log.tables import policy_active as active, policy_versions as versions

__all__ = [
    "active",
    "held",
    "load",
    "stored",
    "stored_rows",
    "version",
    "versions",
    "write",
]

#: What the tables were named before revision 4aec4004eced; `held` reads a store `starpulse migrate` has not reached.
_PREFIX = "starpulse_"


def _query(prefix: str = "", by_hash: bool = False) -> str:
    """The active version's document; `by_hash` joins as before revision 8b26433ee2d7."""
    found, pointer = f'"{prefix}{versions.name}"', f'"{prefix}{active.name}"'
    on = f'{pointer}."hash" = {found}."hash"' if by_hash else f'{pointer}."policy_version_id" = {found}."id"'
    return f'SELECT {found}."document" FROM {found} JOIN {pointer} ON {on}'


_STORED = _query()


def stored(db: Connection, query: str = _STORED) -> Policy:
    """The policy the active version holds; empty when none is active."""
    document = stored_rows(db, query)
    return policy_of(document) if document else Policy()


def stored_rows(db: Connection, query: str = _STORED) -> Rows:
    """The table rows of the active version, as `write` stored them; empty when none is active."""
    document = db.exec_driver_sql(query).scalar()  # fixed SQL: a cold worker compiles no statement (`fixed_sql`)
    return json.loads(document) if document is not None else {}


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
    found = db.execute(select(versions.c.id).where(versions.c.hash == digest)).scalar()
    if found is None:
        added = insert(versions).values(hash=digest, document=document, created_at=now).returning(versions.c.id)
        found = db.execute(added).scalar_one()
    db.execute(delete(active))
    db.execute(insert(active).values(slot=1, policy_version_id=found, activated_at=now))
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
            found = Policy()
            for prefix in ("", _PREFIX):
                if inspector.has_table(prefix + versions.name) and inspector.has_table(prefix + active.name):
                    columns = {column["name"] for column in inspector.get_columns(prefix + active.name)}
                    found = stored(db, _query(prefix, "hash" in columns))
                    break
    finally:
        engine.dispose()
    return found if found != Policy() else None
