"""The board's rules and watches as the governing named policies hold them.

A rule is a binding of a policy on a write hook point that refuses, a watch one on a fact hook point that posts an event
(`starpulse.board.model.bindings`); `held` reads the bindings of every policy that is on, which a board starts with and keeps for
its life.
"""

from pathlib import Path

from sqlalchemy import inspect
from sqlalchemy.engine import make_url

from starpulse.board.model.bindings import Policy, policy_of
from starpulse.event_log.event_log import store_engine
from starpulse.event_log.store.policy_registry import PolicyRegistry

__all__ = ["held"]


def held(url: str) -> Policy | None:
    """The rules and watches the policies that are on bind, by policy name then binding order; None when the store at `url`
    holds no policy (absent, not yet migrated, or none governing), which leaves the board with no guard or watch.

    A SQLite file that does not exist is not created; any other database error propagates, so a board never starts unguarded
    on a fault."""
    target = make_url(url)
    if (
        target.get_backend_name() == "sqlite"
        and target.database not in (None, ":memory:")
        and not Path(target.database).exists()
    ):
        return None
    engine = store_engine(url)
    try:
        with engine.connect() as db:
            seen = inspect(db)
            if not all(seen.has_table(name) for name in ("policies", "policy_versions")):
                return None
            if "policy_id" not in {column["name"] for column in seen.get_columns("policy_versions")}:
                return None  # a store behind the migration that added the column: `starpulse migrate` reads it before migrating
        governing = PolicyRegistry(engine).governing()
    finally:
        engine.dispose()
    found = policy_of(
        [binding for each in governing if each.document.get("on") for binding in each.document["bindings"]]
    )
    return found if found != Policy() else None
