"""The sessions whose harness has no inbox (Cursor Agent). While a turn runs, its hooks' answers carry its messages
(`runtime.sessions.mail`); between turns it is told by reopening its chat, and only one an account's adapter opened can
be.

A consumer whose session is mid-turn, or runs a background helper that reopening it would end, waits, and so does one
just woken whose transcript is not written yet. One with no transcript to read here is sent nothing, so its consumer is
left behind. One whose
events the task actor was handed keeps them until its start sends them, so a start that cannot be made leaves the
consumer behind; a parked task's wait for its answer or release is the actor's to hold. With no task actor, a reopened
chat's events stay on its consumer until the session reports the start, and are sent again if it ended first.
"""

import logging
import math
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from starpulse.event_log.asks import prompted, start_requests
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions import helpers
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.store.workspaces import WorkspaceRecords
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes
from starpulse.sessions.adapters.outbound.cursor_agent.notify import RESUME_GRACE_S
from starpulse.sessions.ports.harness import NO_MACHINE, Reach, SessionHarness, written_or_none
from starpulse.sessions.ports.multiplexer import SessionReach, project_on
from starpulse.sessions.ports.notify import Ended, Line, Notifier, Registration

if TYPE_CHECKING:  # annotation only
    from pathlib import Path

    from sqlalchemy import Engine

logger = logging.getLogger(__name__)


def task_folder(engine: Engine, uuid: str | None, task: str, session: str, routes: AccountRoutes, project: Path) -> str:
    """The folder `session`, a chat of `task` with UUID `uuid`, is reopened in: the task's workspace, else the project
    folder on the machine of the session's account, `project` where that names none."""
    made = WorkspaceRecords(engine).read(uuid) if uuid else None
    # a harness's own worktree is made from the project, so its record names no folder to open in
    if made and made["removedOn"] is None and made["kind"] == "commands":
        return made["folder"]
    rows = session_tasks.listed(engine, task)
    row = next((each for each in rows if session in (each.session, each.runs)), None)
    route = routes.adapters.get((row.harness, row.account or "")) if row else None
    return str(project_on(route, project) if route else project)


def unsent(state: Bucket, session: str, keeps_lines: Callable[[str], bool]) -> bool:
    """Whether the task actor holds lines for `session` that it has not sent, for a task whose lines it does not keep.
    Those in a prompt whose start is not yet reported are sent."""
    return any(
        row["session"] == session
        and not keeps_lines(task)
        and not prompted.carries(prompted.of(state, task), row["lines"])
        for task, row in start_requests.handed(state).items()
    )


@dataclass
class AwaitingReport:
    """The `Notifier` of a chat reopened with no task actor: True only once the session reported the start its prompt
    made, so its events stay on its consumer until then and one whose terminal ended first is sent them again."""

    inner: Notifier
    state: Bucket
    running: Callable[[str], bool | None]
    #: Told of each session sent a prompt, which `notify` answers False for.
    woke: Callable[[str], None]

    def notify(self, registration: Registration, lines: Sequence[Line], ended: Ended | None = None) -> bool:
        session = registration.session
        newest = {line.subject: line for line in lines}
        prompt = prompted.of(self.state, session)
        done = prompt.get("done", {}) if prompt else {}
        rest = {subject: line for subject, line in newest.items() if done.get(subject) != line.text}
        if not rest:
            prompted.keep(self.state, session, None)
            return True
        texts = {subject: line.text for subject, line in rest.items()}
        waits = prompt is not None and prompted.carries(prompt, texts) and session not in prompt.get("ended", {})
        if waits and self.running(session):
            return False
        sending = {subject: (line.text, line.payload, line.asked) for subject, line in rest.items()}
        lanes = {line.text: line.lane for line in rest.values() if line.lane}
        prompted.sent(self.state, session, sending, time.time(), done, lanes)
        try:
            woken = self.inner.notify(registration, list(rest.values()), ended)
        except Exception:
            prompted.keep(self.state, session, prompt)
            raise
        if woken:
            self.woke(session)
        else:
            prompted.keep(self.state, session, prompt)
        return False


@dataclass
class Inboxless:
    engine: Engine
    harness: SessionHarness
    routes: SessionReach
    state: Bucket | None
    notifier: Notifier
    #: The open task a session holds: one that holds none is woken by nothing, its chat's work being over.
    held: Callable[[str], str | None]
    #: The folder a task's session is reopened in, by the task and the session.
    folder: Callable[[str, str], str]
    keeps_lines: Callable[[str], bool] = lambda _task: False
    clock: Callable[[], float] = time.time
    #: What finds the machine a chat's transcript is read on.
    reach: Reach = NO_MACHINE
    _woken: dict[str, float] = field(default_factory=dict)

    def _opened(self, session: str) -> bool:
        row = session_tasks.opened_by(self.engine, session)
        return row is not None and row[0] == self.harness.name

    def awaiting_reports(self, state: Bucket) -> Inboxless:
        """Have each reopened chat's events wait on its consumer until it reports the start (`AwaitingReport`)."""
        self.notifier = AwaitingReport(self.notifier, state, self.routes.running, self.woke)
        return self

    def registration(self, session: str) -> Registration | None:
        if not (self._opened(session) and (task := self.held(session))):
            return None
        return Registration(session, "", "", self.folder(task, session))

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
        written = self._written(session, woken)
        return written is None or written < woken

    def _written(self, session: str, since: float = -math.inf) -> float | None:
        """When `session`'s transcript was last written, a transcript not seen yet or not since `since` read anew."""
        return written_or_none(self.harness, session, self.reach, since)

    def unreadable(self, session: str) -> bool:
        """Whether `session` has no transcript on its machine to say its turn ended, or it cannot be read, and none is
        awaited from a wake."""
        return self._written(session) is None and not self._starting(session)

    def _helping(self, session: str) -> bool:
        if self.state is None:
            return False
        return helpers.Helpers(self.state, {self.harness.name: self.harness}, self.reach).running(session)

    def _mid_turn(self, session: str) -> bool:
        return (  # the write first: its failed read is kept, so a machine that is down is not waited on again
            self._written(session) is not None
            and (self.harness.turn_over(session, self.reach) is False or self._helping(session))
            and bool(self.routes.running(session))
        )

    def busy(self, names: Collection[str]) -> set[str]:
        """Those of `names` that take nothing now."""
        return {name for name in names if self._opened(name) and (self._starting(name) or self._mid_turn(name))}

    def unsent(self, session: str) -> bool:
        return self.state is not None and unsent(self.state, session, self.keeps_lines)
