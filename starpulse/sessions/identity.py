"""Whether a session holds a task, by the id the board stored as its holder; the harness adapter says what runs."""

import os
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from typing import Any

from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.tasks.incident_scope import token
from starpulse.sessions.harness import ADAPTERS, configured
from starpulse.sessions.ports.harness import RunningSession, SessionHarness
from starpulse.sessions.ports.identity import SessionIdentity

__all__ = ["conversation", "halted", "held_tasks", "holds", "running_id", "running_session"]

_identity: SessionIdentity | None = None


class _EveryHarness:
    """A session judged by every adapter this install ships: live while any one of them confirms it, so a Claude id is
    confirmed by Claude's own listing with no env to say in advance which harness a given session runs under (the fleet
    mixes several against one server). A harness that lists none confirms none: its account's adapter says."""

    def __init__(self, identities: tuple[SessionIdentity, ...]) -> None:
        self._identities = identities

    def live(self, session: str) -> bool:
        return any(identity.live(session) for identity in self._identities)

    def running(self) -> set[str]:
        return set().union(*(identity.running() for identity in self._identities))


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


def live_through(opened: Callable[[str], bool | None]) -> Callable[[str], bool]:
    """Whether a session runs: as `opened` says, the answer of the account's adapter for a session of a harness that
    lists no running sessions; where that answers None, as its harness confirms."""

    def live(session: str) -> bool:
        says = opened(session)
        return current().live(session) if says is None else says

    return live


def running_through(
    opened: Callable[[str], bool | None], sessions: Callable[[], Collection[str]]
) -> Callable[[], set[str]]:
    """Every id the running sessions go by: those the harnesses list, and those of `sessions` that `opened` says run."""
    return lambda: current().running() | {session for session in sessions() if opened(session)}


def harness_of(session: str, default: str) -> str:
    """The shipped harness that confirms `session` running, `default` when none does."""
    return next((name for name in ADAPTERS if configured(name, os.environ).identity().live(session)), default)


def conversation(holder: str | None, continuation: str) -> tuple[str, ...]:
    """The ids the conversation holding a task goes by, so it is live while one runs and gone once none does: the stored
    `holder` and the `continuation` a branch or resume gave it. None without a holder."""
    return tuple(each for each in (holder, continuation) if each) if holder else ()


def running_session(harness: SessionHarness, holder: str | None, continuation: str) -> RunningSession | None:
    """The running process of the conversation holding a task, the stored `holder`'s first; None when none runs."""
    return next(filter(None, map(harness.running_session, conversation(holder, continuation))), None)


def running_id(harness: SessionHarness, holder: str | None, continuation: str) -> str | None:
    """The id of the conversation holding a task that `harness` lists as running, the stored `holder`'s first: the one to
    read its transcript and background work under. None when none runs."""
    return next(filter(harness.runs, conversation(holder, continuation)), None)


def holds(holder: str | None, session: str, continuation: str) -> bool:
    """Whether `session`, named by a caller that has only a harness id, is the conversation the stored `holder` names:
    the holder itself, or the task's `continuation` while no process runs under the holder's own id, as after a branch. A
    write guard matches the stored holder exactly instead."""
    if not holder or not session:
        return False
    return session == holder or (session == continuation and not current().live(holder))


def held_tasks(feed: Any, session: str) -> list[dict[str, Any]]:
    """The open tasks of `feed` that `session` `holds`, reading its links once."""
    continued = session_tasks.continued_by(feed.engine, session)
    return [
        row
        for row in feed.open_tasks({"assignee"})
        if holds(row.get("assignee"), session, session if row["id"] in continued else "")
    ]


def halted(feed: Any, sessions: Collection[str]) -> set[str]:
    """Those of `sessions`, each a session id or the `token` its consumer is named by, that hold a frozen task of `feed`,
    whose freeze halts them: one read of the open tasks, and no other while none is frozen."""
    frozen = [row for row in feed.open_tasks({"assignee", "frozen"}) if row["frozen"]]
    if not frozen:
        return set()
    continued = {session: session_tasks.continued_by(feed.engine, session) for session in sessions}
    return {
        session
        for session, tasks in continued.items()
        for row in frozen
        if session == token(row["assignee"] or "")
        or holds(row["assignee"], session, session if row["id"] in tasks else "")
    }
