"""The sessions no event can reach, and why, in the `state` bucket: delivery marks one as it drops what waited for it,
and each read of the sessions and its stream take the mark from there.

A mark is kept under the id of the conversation's row, whichever of its ids was refused. It goes as an event reaches the
session, or as the session registers saying another settings folder than the refused one."""

import logging
from collections.abc import Callable, Collection, Mapping
from typing import Any

from sqlalchemy import Engine

from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket, Changes
from starpulse.event_log.wakes.wake import StopEvent

__all__ = ["Unreached", "clear", "mark"]

logger = logging.getLogger(__name__)

_UNREACHED = "sessions.unreached"


def mark(state: Bucket, session: str, reason: str, config_dir: str | None) -> None:
    """Say that no event reaches `session`, refused for the settings folder `config_dir`. Raises `Unavailable`."""
    kept.keep_entry(state, _UNREACHED, session, {"reason": reason, "configDir": config_dir})


def clear(state: Bucket, session: str) -> None:
    """Drop the mark of `session`, if it has one. One the bucket does not take stays until the next event reaches it."""
    try:
        kept.keep_entry(state, _UNREACHED, session, None)
    except Unavailable:
        logger.warning("session %s: its unreachable mark was not cleared", session, exc_info=True)


class Unreached:
    """A copy of every mark, current while `follow` runs, so no read of the sessions asks the bucket."""

    def __init__(self, state: Bucket) -> None:
        self._state = state
        self._at: dict[str, Any] = {}
        try:
            self._load()
        except Unavailable:
            logger.warning("unreachable sessions: not read, so none shows until the bucket answers", exc_info=True)

    def reasons(self) -> Mapping[str, str]:
        """Each marked session's row id, to why no event reaches it."""
        return {session: held["reason"] for session, held in self._at.items()}

    def registered(self, engine: Engine, session: str, config_dir: str | None) -> None:
        """Drop the mark of `session` once it registers saying another settings folder than the one refused."""
        if not self._at:  # no session is marked, so the row is not looked up
            return
        marked = session_tasks.row_id(engine, session)
        if (held := self._at.get(marked)) and held["configDir"] != config_dir:
            clear(self._state, marked)

    def follow(self, stop: StopEvent, changed: Callable[[Collection[str]], None] = lambda _sessions: None) -> None:
        """Read the marks again now and at each change, until `stop`, then call `changed` with the sessions whose
        differ."""
        keys = f"{_UNREACHED}.>"

        def handle(_changes: Changes) -> None:
            before = self._at
            kept.retried(self._load, keys, stop)
            sessions = {each for each in before.keys() | self._at.keys() if before.get(each) != self._at.get(each)}
            kept.retried(lambda: changed(sessions), keys, stop)

        self._state.watch(handle, stop, keys)

    def _load(self) -> None:
        self._at = kept.load_map(self._state, _UNREACHED)
