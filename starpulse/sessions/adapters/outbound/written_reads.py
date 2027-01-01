"""When each session's transcript was last written, as read on its account's machine, each read kept a while."""

import logging
import time
from collections.abc import Callable, Mapping

from starpulse.sessions.adapters.outbound.transcript_records import CommandFailed
from starpulse.sessions.ports.harness import Reach
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError

logger = logging.getLogger(__name__)

#: Seconds an answer, and a read that failed, is kept.
KEPT_S = 30.0


class WrittenReads:
    """`SessionHarness.transcript_written` of the harness whose `age_through` says how many seconds ago a transcript was
    written. A caller asks at each pass, so each answer is kept `KEPT_S`, and so is a failure: for every session of a
    machine that ran no command, which is then waited on once in that time."""

    def __init__(self, age_through: Callable[[Multiplexer, Mapping[str, str], str], int | None]) -> None:
        self._age_through = age_through
        #: Each write read, by account and session: when it was read, and the write.
        self._kept: dict[tuple[str, str], tuple[float, float | None]] = {}
        #: Each failed read, by account and session, the session empty for a machine that ran no command: when, and why.
        self._failed: dict[tuple[str, str], tuple[float, str]] = {}

    def __call__(self, session: str, reach: Reach, since: float | None = None) -> float | None:
        if not (machine := reach(session)):
            return None
        account, route = machine
        now = time.monotonic()
        for key in ((account.name, ""), (account.name, session)):
            if (failed := self._failed.get(key)) and now - failed[0] < KEPT_S:
                raise MultiplexerError(failed[1])
        kept = self._kept.get((account.name, session))
        if kept and now - kept[0] < KEPT_S and (since is None or (kept[1] is not None and kept[1] >= since)):
            return kept[1]
        asked = time.time()
        try:
            age = self._age_through(route, account.env, session)
        except MultiplexerError as error:
            key = (account.name, session if isinstance(error, CommandFailed) else "")
            self._failed[key] = (time.monotonic(), str(error))
            logger.warning("cannot tell when session %s last wrote: %s", session, error)
            raise
        # an age is whole seconds, up to one short, so with a second more, from before the call, the write is never late
        written = None if age is None else asked - age - 1
        # a machine with no transcript of it is kept too: a session with none anywhere is asked at every check
        self._kept[account.name, session] = (time.monotonic(), written)
        return written
