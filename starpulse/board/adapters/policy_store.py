"""The board's rules and watches as the governing named policies hold them.

A rule is a binding of a policy on a write hook point that refuses, a watch one on a condition hook point that posts an event
(`starpulse.board.model.bindings`); `held` reads the bindings of every policy that is on, which a board starts with, and `current`
reads them again once a policy was written.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.engine import make_url

from starpulse.board.model.bindings import Policy, policy_of
from starpulse.contracts.policies.triggers import triggers_of
from starpulse.event_log.log.event_log import EventLog, store_engine
from starpulse.event_log.store.machine_registry import TASK_MACHINE, active_documents, holds_machine_rows
from starpulse.event_log.store.policy_registry import PolicyRegistry, kept
from starpulse.event_log.store.task_lists import TaskLists

__all__ = ["active_board", "current", "held", "listed_kinds"]

logger = logging.getLogger(__name__)


def listed_kinds(url: str) -> list[str]:
    """The keys of the owner's kind list in the store at `url`; none while the store or its table does not exist yet.
    It only reads: a store that is not there is not created."""
    if _absent(url):
        return []
    engine = store_engine(url)
    try:
        with engine.connect() as db:
            if not inspect(db).has_table("task_kinds"):
                return []
        return TaskLists(engine).keys("kind")
    finally:
        engine.dispose()


def _absent(url: str) -> bool:
    target = make_url(url)
    return (
        target.get_backend_name() == "sqlite"
        and target.database not in (None, ":memory:")
        and not Path(target.database).exists()
    )


def active_board(url: str) -> Mapping[str, Any] | None:
    """The Board machine's active version in the store at `url`; None when the store holds none (absent, or not yet
    migrated to machine rows)."""
    if _absent(url):
        return None
    engine = store_engine(url)
    try:
        with engine.connect() as db:
            if not holds_machine_rows(db):
                return None  # a store behind that migration: `starpulse migrate` assembles the board before migrating
            found = active_documents(db, [TASK_MACHINE])
    finally:
        engine.dispose()
    return found[TASK_MACHINE][1] if TASK_MACHINE in found else None


def held(url: str) -> Policy | None:
    """The rules and watches the policies that are on bind, by policy name then binding order; None when the store at `url`
    holds no policy (absent, not yet migrated, or none governing), which leaves the board with no guard or watch.

    A SQLite file that does not exist is not created; any other database error propagates, so a board never starts unguarded
    on a fault."""
    if _absent(url):
        return None
    engine = store_engine(url)
    try:
        with engine.connect() as db:
            seen = inspect(db)
            if not all(seen.has_table(name) for name in ("policies", "policy_versions")):
                return None
            if "policy_id" not in {column["name"] for column in seen.get_columns("policy_versions")}:
                return None  # a store behind the migration that added the column: `starpulse migrate` reads it before migrating
        return _bound(PolicyRegistry(engine))
    finally:
        engine.dispose()


def current[T](log: EventLog, started: T, load: Callable[[Policy | None], T]) -> Callable[[], T]:
    """A reader of what `load` makes of the policies that govern `log`'s store now, loaded again only after a policy
    write by any process; `started` while the store holds no write. A written rule `load` refuses keeps the last ones."""
    # The revision and what was loaded at it, set as one, so a slower reader never leaves older rules under a newer
    # revision. A store holding no policy reads `()`.
    held_now: tuple[tuple[object, ...], T] = ((), started)
    revision = kept(log)

    def read() -> T:
        nonlocal held_now
        seen, rules = held_now
        if (version := revision()) != seen:
            try:
                rules = load(_bound(PolicyRegistry(log.engine)))
            except ValueError:  # only another write can change the answer, so this version is not loaded again
                logger.exception("policy: the written rules do not load; the board keeps the rules it had")
                rules = held_now[1]  # another reader may have loaded newer ones meanwhile
            held_now = (version, rules)
        return rules

    return read


def _bound(registry: PolicyRegistry) -> Policy | None:
    running = [each.document for each in registry.running_policies()]
    for document in running:
        if any(hook["point"] == "fact" for binding in document["bindings"] for hook in triggers_of(binding)):
            logger.warning(
                "policy %s: the `fact` hook point is named `condition`; its old watches are not loaded",
                document["name"],
            )
    found = policy_of([binding for document in running for binding in document["bindings"]])
    found = replace(
        found, roles={meaning: key for document in running for meaning, key in (document.get("roles") or {}).items()}
    )
    return found if found != Policy() else None
