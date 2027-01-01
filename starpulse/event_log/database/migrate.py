"""Versions a store's schema by the Alembic chain in `migrations/`, which starts at one baseline.

A migration touches durable tables only and either adds or drops, never both, so the previous release still reads the
store it leaves: a running release opens a store a newer release migrated past its head, and only `migrate` refuses one.
A revision that must rename or drop declares `renames_or_drops = True` and a `downgrade` restoring the earlier schema and
rows, and a rollback past it runs `downgrade` before the older release starts.

The baseline keeps the id of the head the last squash replaced, `PRE_SQUASH_HEAD`: a store at that head is at the
baseline with no stamp and no DDL, and the release before the squash still opens it. A store at a revision the squash
deleted (`migrations/squashed.py`) is refused, naming `BRIDGE_RELEASE`, the release that carries it to that head.

A SQLite store is opened by many owners (the log, the history, the pulls readers, each in its own thread
or process), so the chain runs under SQLite's write lock: the first opener builds the schema and the rest find it done.
"""

import re
import threading
from collections.abc import Generator, Sequence
from contextlib import contextmanager, nullcontext
from functools import cache
from pathlib import Path

from sqlalchemy import Connection, Engine, inspect, text
lazy from alembic import command
lazy from alembic.config import Config as AlembicConfig

from starpulse.event_log.database import lock_holders
from starpulse.event_log.migrations.squashed import SQUASHED
from starpulse.event_log.schema.tables import VERSION_TABLE

__all__ = [
    "BRIDGE_RELEASE",
    "PRE_SQUASH_HEAD",
    "StoreNotMigrated",
    "alembic_config",
    "chain",
    "downgrade",
    "marked",
    "pending_marked",
    "migrate",
    "migrate_chain",
    "require_migrated",
    "revision",
    "settled",
]

#: Resolved at import: a release switch moving `current` under a running worker never changes the chain it checks.
_MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
#: The head the last squash replaced, which the baseline keeps as its id, and the release that carries a store there.
PRE_SQUASH_HEAD = "d7a2f4c9b6e1"
BRIDGE_RELEASE = "v0.5.0-5972f42"
#: Alembic's environment is process-global, so two threads of one process cannot run the chain at once.
_RUNNING = threading.Lock()
#: A revision id a chain writes: numbered before generated ids, Alembic's twelve hex digits since.
_REVISION_ID = re.compile(r"\d+|[0-9a-f]{12}")
#: A revision script's two assignments, read as text so the check of a store never imports Alembic.
_REVISION_LINE = re.compile(r"^revision\b[^=\n]*=\s*[\"'](\w+)[\"']", re.MULTILINE)
#: A parenthesized value runs to its closing mark, over as many lines as a formatter wraps it.
_DOWN_VALUE = re.compile(r"^down_revision\b[^=\n]*=[ \t]*(\([^)]*\)|.*)", re.MULTILINE)
_MARK_LINE = re.compile(r"^renames_or_drops\b[^=\n]*=\s*True\b", re.MULTILINE)


class StoreNotMigrated(RuntimeError):
    """The store is not at the schema revision the chain declares; `starpulse migrate` brings it there."""


def alembic_config(
    db: Connection, migrations: Path = _MIGRATIONS, source_rules: Sequence[tuple[str, str, str]] = ()
) -> AlembicConfig:
    """The configuration of the chain in `migrations` (the event log's by default); its environment runs on `db`.
    `source_rules` is `[store] source_rules`, each `(match, producer, key)`, which the revision that gives a task source
    its form reads."""
    config = AlembicConfig()
    config.set_main_option("script_location", str(migrations))
    config.attributes["connection"] = db
    config.attributes["source_rules"] = source_rules
    return config


@cache
def _graph(migrations: Path) -> dict[str, list[str]]:
    """Each revision of the chain in `migrations` mapped to the revisions it revises."""
    graph: dict[str, list[str]] = {}
    for script in sorted((migrations / "versions").glob("*.py")):
        source = script.read_text()
        if found := _REVISION_LINE.search(source):
            down = _DOWN_VALUE.search(source)
            graph[found.group(1)] = re.findall(r"[\"'](\w+)[\"']", down.group(1)) if down else []
    return graph


def _heads(migrations: Path = _MIGRATIONS) -> list[str]:
    graph = _graph(migrations)
    return sorted(set(graph) - {parent for parents in graph.values() for parent in parents})


def _head(migrations: Path = _MIGRATIONS) -> str | None:
    heads = _heads(migrations)
    if len(heads) > 1:
        raise RuntimeError(f"{migrations} holds several heads: {', '.join(heads)}")
    return heads[0] if heads else None


def _revisions(migrations: Path = _MIGRATIONS) -> frozenset[str]:
    return frozenset(_graph(migrations))


def chain() -> tuple[str | None, dict[str, list[str]]]:
    """The chain this release ships: its one head (None for an empty or forked chain) and each revision's parents."""
    heads = _heads(_MIGRATIONS)
    return (heads[0] if len(heads) == 1 else None), dict(_graph(_MIGRATIONS))


def marked() -> frozenset[str]:
    """The revisions of this release's chain that declare they rename or drop."""
    sources = (script.read_text() for script in (_MIGRATIONS / "versions").glob("*.py"))
    return frozenset(
        found.group(1) for source in sources if _MARK_LINE.search(source) and (found := _REVISION_LINE.search(source))
    )


def pending_marked(engine: Engine) -> list[str]:
    """The marked revisions a `migrate` of the store `engine` opens would run, none for a store never migrated."""
    recorded = revision(engine)
    if not recorded:
        return []
    graph, applied, below = _graph(_MIGRATIONS), set(), [recorded]
    while below:
        step = below.pop()
        if step not in applied:
            applied.add(step)
            below.extend(graph.get(step, ()))
    return sorted(marked() - applied)


def _ahead(recorded: str | None) -> bool:
    return recorded is not None and recorded not in _revisions(_MIGRATIONS) and recorded not in SQUASHED


def _newer(recorded: str | None) -> bool:
    """Whether the store records a revision a newer release's chain migrated it to: one neither this chain nor a squash
    before it holds, numbered or generated."""
    return _ahead(recorded) and _REVISION_ID.fullmatch(recorded or "") is not None


def _settled(db: Connection) -> bool:
    """Whether `migrate` has nothing to do: the store is at the head."""
    return _recorded(db) == _head(_MIGRATIONS)


def settled(engine: Engine) -> bool:
    """Whether `migrate` would change nothing on the store `engine` opens, which it reads without writing."""
    with engine.connect() as db:
        return _settled(db)


def _refusal(engine: Engine, recorded: str | None) -> StoreNotMigrated:
    url = engine.url.render_as_string(hide_password=True)
    if recorded in SQUASHED:
        return StoreNotMigrated(
            f"{url} is at revision {recorded}, below the squash: run release {BRIDGE_RELEASE} on it first, "
            f"which carries it to {PRE_SQUASH_HEAD}, then this one"
        )
    if not _ahead(recorded):
        return StoreNotMigrated(f"{url} is not migrated: run `starpulse migrate`")
    return StoreNotMigrated(f"{url} is at revision {recorded}, which this release lacks")


def _recorded(db: Connection, version_table: str = VERSION_TABLE) -> str | None:
    # a store below revision 4aec4004eced records it under the prefixed name: read so it is refused, never built over
    tables = (version_table, "starpulse_" + version_table) if version_table == VERSION_TABLE else (version_table,)
    for table in tables:
        if inspect(db).has_table(table):
            return db.execute(text(f"SELECT version_num FROM {table}")).scalar()
    return None


def revision(engine: Engine) -> str:
    """The revision the store `engine` opens records, empty for a store never migrated."""
    with engine.connect() as db:
        return _recorded(db) or ""


def migrate(engine: Engine, *, through: str = "head", source_rules: Sequence[tuple[str, str, str]] = ()) -> None:
    """Bring the SQLite store `engine` opens to the chain's head, building it, or to revision `through` when one is
    named; `source_rules` is as for `alembic_config`."""
    with _RUNNING, engine.connect() as db:
        if through == "head" and _settled(db):
            return
        with _rewriting(db):
            recorded = _recorded(db)
            if _ahead(recorded) or recorded in SQUASHED:
                raise _refusal(engine, recorded)
            command.upgrade(alembic_config(db, _MIGRATIONS, source_rules), through)


def downgrade(engine: Engine, to: str) -> None:
    """Take the store `engine` opens back to revision `to`, in one transaction: a revision that cannot go back raises and
    leaves the store as it was."""
    with _RUNNING, engine.connect() as db, _rewriting(db):
        command.downgrade(alembic_config(db, _MIGRATIONS), to)


@contextmanager
def _rewriting(db: Connection) -> Generator[None]:
    """The one transaction a chain rewrites the store in, committed unless the body raises."""
    # A revision that rebuilds a table drops the old one, which with foreign keys on cascades into its children.
    # SQLite ignores the pragma inside a transaction, so it goes first.
    database = db.engine.url.database
    announced = lock_holders.migrating(database) if database and database != ":memory:" else nullcontext()
    db.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        db.exec_driver_sql("BEGIN IMMEDIATE")  # the chain's DDL runs inside it, and a second opener waits here
        with announced:  # only the holder of the write lock: a second opener keeps SQLite's busy timeout
            yield
            db.commit()
    finally:
        db.rollback()  # a no-op after the commit; the pragma below needs no open transaction
        db.exec_driver_sql("PRAGMA foreign_keys=ON")  # the connection returns to the pool


def migrate_chain(engine: Engine, migrations: Path, version_table: str) -> None:
    """Bring the store `engine` opens to the head of another chain, `migrations` versioned in `version_table`.

    It runs under the lock every chain in the process shares, as Alembic's environment is process-global."""
    head = _head(migrations)
    with _RUNNING, engine.connect() as db:
        if _recorded(db, version_table) == head:
            return
        if engine.dialect.name == "sqlite":
            db.exec_driver_sql("BEGIN IMMEDIATE")
        command.upgrade(alembic_config(db, migrations), "head")
        db.commit()


def require_migrated(engine: Engine) -> None:
    """Raise `StoreNotMigrated` unless the store `engine` opens is at the chain's head or past it, at a revision a newer
    release migrated (one this release reads, since a migration the release before cannot read never ships); it changes
    nothing."""
    with engine.connect() as db:
        recorded = _recorded(db)
        if recorded != _head(_MIGRATIONS) and not _newer(recorded):
            raise _refusal(engine, recorded)
