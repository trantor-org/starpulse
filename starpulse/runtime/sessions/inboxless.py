"""The sessions whose harness has no inbox (Cursor Agent). While a turn runs, its hooks' answers carry its messages
(`runtime.sessions.mail`); between turns it is told by reopening its chat, and only one an account's adapter opened can
be.

A consumer whose session is mid-turn, or runs a background helper that reopening it would end, waits, and so does one
just woken whose transcript is not written yet. One with no transcript to read here is sent nothing, so its consumer is
left behind. One whose
events the task actor was handed keeps them until its start sends them, so a start that cannot be made leaves the
consumer behind; a parked task's wait for its answer or release is the actor's to hold.
"""

import logging
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from starpulse.event_log.asks import start_requests
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions import helpers
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.sessions.adapters.outbound.cursor_agent.notify import RESUME_GRACE_S
from starpulse.sessions.ports.harness import SessionHarness
from starpulse.sessions.ports.multiplexer import SessionReach
from starpulse.sessions.ports.notify import Notifier, Registration

if TYPE_CHECKING:  # annotation only
    from sqlalchemy import Engine

logger = logging.getLogger(__name__)


def unsent(state: Bucket, session: str, keeps_lines: Callable[[str], bool]) -> bool:
    """Whether the task actor holds lines for `session` that it has not sent, for a task whose lines it does not keep."""
    return any(
        row["session"] == session and not keeps_lines(task) for task, row in start_requests.handed(state).items()
    )


@dataclass
class Inboxless:
    engine: Engine
    harness: SessionHarness
    routes: SessionReach
    state: Bucket | None
    notifier: Notifier
    #: The open task a session holds: one that holds none is woken by nothing, its chat's work being over.
    held: Callable[[str], str | None]
    #: The folder a task's session opens in.
    folder: Callable[[str], str]
    keeps_lines: Callable[[str], bool] = lambda _task: False
    clock: Callable[[], float] = time.time
    _woken: dict[str, float] = field(default_factory=dict)

    def _opened(self, session: str) -> bool:
        row = session_tasks.opened_by(self.engine, session)
        return row is not None and row[0] == self.harness.name

    def registration(self, session: str) -> Registration | None:
        if not (self._opened(session) and (task := self.held(session))):
            return None
        return Registration(session, "", "", self.folder(task))

    def woke(self, session: str) -> None:
        """Note that `session` was just sent its lines. It starts anew or ran no helper, so any still kept of it are an
        ended process's."""
        self._woken[session] = self.clock()
        if self.state is None:
            return
        try:  # one killed with no end told leaves its helpers behind
            helpers.cleared(self.state, session)
        except Unavailable:
            logger.warning("the helpers of session %s were not forgotten", session, exc_info=True)

    def _starting(self, session: str) -> bool:
        woken = self._woken.get(session)
        if woken is None or self.clock() - woken >= RESUME_GRACE_S:
            return False
        written = self.harness.transcript_written(session)
        return written is None or written < woken

    def unreadable(self, session: str) -> bool:
        """Whether `session` has no transcript here to say its turn ended, and none is awaited from a wake."""
        return self.harness.transcript_written(session) is None and not self._starting(session)

    def _helping(self, session: str) -> bool:
        if self.state is None:
            return False
        return helpers.Helpers(self.state, {self.harness.name: self.harness}).running(session)

    def _mid_turn(self, session: str) -> bool:
        return (
            (self.harness.turn_over(session) is False or self._helping(session))
            and self.harness.transcript_written(session) is not None
            and bool(self.routes.running(session))
        )

    def busy(self, names: Collection[str]) -> set[str]:
        """Those of `names` that take nothing now."""
        return {name for name in names if self._opened(name) and (self._starting(name) or self._mid_turn(name))}

    def unsent(self, session: str) -> bool:
        return self.state is not None and unsent(self.state, session, self.keeps_lines)
