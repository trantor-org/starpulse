"""Whether a task's assignee and a session are one session, whatever id each names it by: the harness adapter answers."""

import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from starpulse.sessions.harness import ADAPTERS, configured
from starpulse.sessions.ports.identity import SessionIdentity

__all__ = ["same_session"]

_identity: SessionIdentity | None = None


class _EveryHarness:
    """A session judged by every adapter this install ships: live while any one of them confirms it, so a Cursor id
    is confirmed by its own transcript and a Claude id by its own registry, with no env to say in advance which
    harness a given session runs under (the fleet mixes both against one server)."""

    def __init__(self, identities: tuple[SessionIdentity, ...]) -> None:
        self._identities = identities

    def aliases(self, session: str) -> frozenset[str]:
        found: frozenset[str] = frozenset()
        for identity in self._identities:
            found |= identity.aliases(session)
        return found

    def own_ids(self, session: str) -> frozenset[str]:
        found: frozenset[str] = frozenset()
        for identity in self._identities:
            found |= identity.own_ids(session)
        return found

    def live(self, session: str) -> bool:
        return any(identity.live(session) for identity in self._identities)


def current() -> SessionIdentity:
    """Every shipped harness's identity, combined, until `using` names one to answer alone."""
    global _identity
    if _identity is None:
        _identity = _EveryHarness(tuple(configured(name, os.environ).identity() for name in ADAPTERS))
    return _identity


@contextmanager
def using(identity: SessionIdentity) -> Iterator[None]:
    global _identity
    previous, _identity = _identity, identity
    try:
        yield
    finally:
        _identity = previous


def harness_of(session: str, default: str) -> str:
    """The shipped harness that confirms `session` running, `default` when none does."""
    return next((name for name in ADAPTERS if configured(name, os.environ).identity().live(session)), default)


def same_session(held: str | None, wanted: str) -> bool:
    """Whether the assignee `held` and the session `wanted` name one session, in any of its ids. A name they share,
    as every session started for a task does, joins them only while the two are not both running."""
    if not held:
        return False
    if held == wanted:
        return True
    identity = current()
    if identity.aliases(held).isdisjoint(identity.aliases(wanted)):
        return False
    if not identity.own_ids(held).isdisjoint(identity.own_ids(wanted)):
        return True
    return not (identity.live(held) and identity.live(wanted))


def assignees_naming(held: Iterable[str], wanted: str) -> list[str]:
    """The assignees in `held` that `same_session` joins to `wanted`, reading `wanted`'s ids once for all of them: asking
    them per assignee takes seconds on a board with thousands."""
    identity = current()
    ids = identity.aliases(wanted)
    return [
        name
        for name in held
        if name == wanted or (not identity.aliases(name).isdisjoint(ids) and same_session(name, wanted))
    ]
