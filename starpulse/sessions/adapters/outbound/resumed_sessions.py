"""What the adapters of a harness that keeps no process registry and opens no messaging socket share: Cursor Agent's and
Grok Build's.

Such a session counts as running while its harness still writes of it, is read on its account's machine where this one
holds nothing of it, and is sent events by resuming it with them as its next turn. Nothing here reads a process's
``/proc/<pid>/environ`` to guess at what the harness does not say.
"""

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from pathlib import Path, PurePosixPath
from typing import Any

from starpulse.contracts.tasks.operator_ask import automated
from starpulse.event_log.sessions import cursor_sessions
from starpulse.sessions.adapters.outbound.written_reads import WrittenReads
from starpulse.sessions.ports.harness import NO_MACHINE, Ability, Account, Reach, RunningSession, runs_on_machine
from starpulse.sessions.ports.identity import SessionIdentity
from starpulse.sessions.ports.multiplexer import NO_REACH, Multiplexer, MultiplexerError, SessionReach
from starpulse.sessions.ports.notify import Ended, Line, Registration
from starpulse.sessions.ports.session import SessionRefused

logger = logging.getLogger(__name__)

#: Seconds after a resume during which the session counts as starting and is not resumed again.
RESUME_GRACE_S = 120.0


def resume_through(
    routes: SessionReach,
    command: Callable[[str, str], list[str]],
    turn_over: Callable[[str, Reach], bool] = lambda session, reach: False,
) -> Callable[[Registration, str], bool]:
    """Resume a session with `command(session, prompt)` on its account's machine, as `routes` starts it. One still up is
    closed first once `turn_over`, reading on the machine `routes` finds, says its last turn ended, and is otherwise left
    alone, the resume False. `MultiplexerError` when no account's route reaches it or that route is down."""

    def resume(registration: Registration, prompt: str) -> bool:
        session = registration.session
        routes.of(session, registration.config_dir)
        up = routes.running(session)
        if (up and not turn_over(session, routes.machine)) or not routes.usable(session):  # refused before the close
            return False
        resumed = command(session, prompt)
        with routes.reopening(session) if up else nullcontext():
            if up:
                routes.close(session)
            return routes.start(session, resumed, PurePosixPath(registration.cwd))

    return resume


class ResumedNotifier:
    def __init__(
        self,
        *,
        resume: Callable[[Registration, str], bool],
        now: Callable[[], float],
        delivered: Callable[[str, Sequence[Line]], None] = lambda session, lines: None,
        runs: Callable[[str], bool] = lambda session: False,
    ) -> None:
        self._resume, self._now, self._delivered, self._runs = resume, now, delivered, runs
        self._resumed: dict[str, float] = {}

    def notify(self, registration: Registration, lines: Sequence[Line], ended: Ended | None = None) -> bool:
        """Whether the events reached the session via a resume, or `ended` took those of one that does not run; only the
        newest event of each subject is sent."""
        lines = list({line.subject: line for line in lines}.values())
        if ended and not self._runs(registration.session) and (taken := ended(lines)) is not None:
            return taken
        now = self._now()
        last = self._resumed.get(registration.session)
        if last is not None and now - last < RESUME_GRACE_S:
            return False
        if not self._resume(registration, automated("\n".join(line.text for line in lines))):
            return False
        self._resumed[registration.session] = now
        self._delivered(registration.session, lines)
        return True


class ResumedSessions(ABC):
    #: The harness's own name, for a refusal to say.
    product: str
    #: The flag its launch and reopen commands end on, before their prompt.
    last_flag: str
    #: This project's sessions load skills from the same tree Claude Code does.
    skills_dir = ".claude/skills"
    #: No `watch` or `freeze`: it keeps no process registry to find a session's process by. It pushes by resuming the
    #: session, and stops as the account's adapter that opened it closes it.
    abilities: tuple[Ability, ...] = (Ability.LAUNCH, Ability.STOP, Ability.PUSH)
    reports_open = False  # no hook rides its launch command
    has_inbox = False
    saved_after_launch = False
    #: Its message is on its command, and tmux refuses a command over 16 KiB, which the rest of the command shares.
    start_message_limit = 12_000

    def __init__(self, age_through: Callable[[Multiplexer, Mapping[str, str], str], int | None]) -> None:
        self._age_through = age_through
        self._far_written = WrittenReads(age_through)
        self._created: dict[str, float] = {}  # when this process made each session: running before anything is written

    @abstractmethod
    def identity(self) -> SessionIdentity: ...

    @abstractmethod
    def _written(self, session: str) -> float | None:
        """When this machine's record of `session` was last written; None for none."""

    @abstractmethod
    def _holds(self, session: str) -> bool:
        """Whether this machine holds anything of `session`."""

    @abstractmethod
    def _turn_over_here(self, session: str) -> bool: ...

    @abstractmethod
    def _turn_over_far(self, route: Multiplexer, env: Mapping[str, str], session: str) -> bool: ...

    @abstractmethod
    def _helper_over_here(self, session: str, helper: str, since: float) -> bool: ...

    @abstractmethod
    def _helper_far(
        self, route: Multiplexer, env: Mapping[str, str], session: str, helper: str
    ) -> tuple[int | None, list[str]] | None:
        """The age and last lines of `helper`'s transcript there; None when `session` has nothing there."""

    @abstractmethod
    def _last_turn_at(self, session: str) -> str | None: ...

    def worktree_remove(self, session: str) -> list[str]:
        return []  # neither removes a worktree by its session's id

    def worktree_folder(self, folder: Path, worktree: str, run: Callable[..., Any]) -> Path | None:
        return None  # under its machine's home folder, not under `folder`

    def command_prompt(self, command: Sequence[str]) -> str:
        return command[-1] if command[-2] == self.last_flag else ""  # where `launch` and `reopen` put it

    def last_message(
        self, session: str, reach: Reach = NO_MACHINE, turn: str = "", redraw: Callable[[], object] = lambda: None
    ) -> dict[str, str]:
        return {}  # its transcript stamps no message

    def last_turns(self, asked: Sequence[tuple[str, float]], now: float) -> list[str | None]:
        return [self._last_turn_at(session) for session, _ in asked]

    def background_active_at(self, assignee: str, reach: Reach = NO_MACHINE) -> float | None:
        return None  # its transcript records no background command's launch or exit

    def helper_over(self, session: str, helper: str, since: float, reach: Reach = NO_MACHINE) -> bool:
        if self._holds(session) or not (machine := reach(session)):
            return self._helper_over_here(session, helper, since)
        if not all(map(cursor_sessions.SESSION_ID.fullmatch, (session, helper))):
            return True
        account, route = machine
        try:
            found = self._helper_far(route, account.env, session, helper)
        except MultiplexerError as error:  # unread is not ended: the session's own end clears the helper
            logger.warning("cannot tell whether a helper of session %s still runs: %s", session, error)
            return False
        if found is None:
            return True
        age, lines = found
        # an age is counted on that machine's clock, in whole seconds, so the two clocks need not agree
        return age is not None and time.time() - age >= since - 1 and cursor_sessions.closed(lines)

    def transcript_written(self, session: str, reach: Reach = NO_MACHINE, since: float | None = None) -> float | None:
        return self._far_written(session, reach, since)

    def turn_over(self, session: str, reach: Reach = NO_MACHINE) -> bool:
        if self._holds(session) or not (machine := reach(session)):
            return self._turn_over_here(session)
        if not cursor_sessions.SESSION_ID.fullmatch(session):
            return False
        account, route = machine
        try:
            return self._turn_over_far(route, account.env, session)
        except MultiplexerError as error:  # unread is not over: no session is cut off on a guess
            logger.warning("cannot tell whether the turn of session %s is over: %s", session, error)
            return False

    def user_stopped_through(
        self, session: str, route: Multiplexer, env: Mapping[str, str], *, spare_jobs: bool = False
    ) -> float | None:
        return None

    def user_wrote_at(self, session: str, since: float) -> float | None:
        return None  # its transcript does not say who wrote a prompt: `typed_prompts` does

    def user_wrote_through(
        self, session: str, route: Multiplexer, env: Mapping[str, str], *, since: float
    ) -> float | None:
        return None

    def owner(
        self, session: str, accounts: Sequence[Account], route_of: Callable[[Account], Multiplexer | None]
    ) -> Account | None:
        return None  # its transcript names no account

    def local_id(self, session: str) -> str:
        made = self._created.get(session, -cursor_sessions.LIVE_WINDOW_S)
        unwritten = time.time() - made < cursor_sessions.LIVE_WINDOW_S and self._written(session) is None
        return session if unwritten or self.identity().live(session) else ""

    def runs(self, session: str) -> bool:
        return False  # it lists no running sessions; `identity` reads what it writes

    def processes(self, fresh: bool = False) -> None:
        return None

    def listed_through(self, route: Multiplexer, env: Mapping[str, str]) -> None:
        return None

    def runs_through(self, session: str, route: Multiplexer, env: Mapping[str, str]) -> bool:
        try:
            age = self._age_through(route, env, session)
        except MultiplexerError as error:  # unread is not ended
            logger.warning("cannot tell whether session %s runs: %s", session, error)
            return True
        return age is not None and age <= cursor_sessions.LIVE_WINDOW_S

    def named(self, session: str) -> str:
        return ""

    def running_session(self, holder: str) -> RunningSession | None:
        return None  # nothing names the process to stop

    def stop(self, running: RunningSession) -> None:
        raise SessionRefused(f"{self.product} lists no running sessions, so no session of its is stopped")

    def freeze_through(self, task: str, sessions: Sequence[str], route: Multiplexer) -> None:
        raise SessionRefused(f"{self.product} sessions cannot be frozen")

    def thaw_through(self, task: str, route: Multiplexer) -> None:
        raise SessionRefused(f"{self.product} sessions cannot be thawed")

    def notifier(
        self,
        delivered: Callable[[str, Sequence[Line]], None],
        refresh: Callable[[Registration], bool] | None = None,
        *,
        reopen: Callable[[Registration, str], bool] | None = None,
        routes: SessionReach = NO_REACH,
        agent: Callable[[str], tuple[str, str | None] | None] = lambda session: None,
        reach: Reach = NO_MACHINE,
    ) -> ResumedNotifier:
        return ResumedNotifier(
            resume=self._resume(routes, agent),
            now=time.monotonic,
            delivered=delivered,
            runs=lambda session: routes.runs(
                session, lambda each: self.runs(each) or runs_on_machine(self, each, reach)
            ),
        )

    @abstractmethod
    def _resume(
        self, routes: SessionReach, agent: Callable[[str], tuple[str, str | None] | None]
    ) -> Callable[[Registration, str], bool]:
        """`resume_through` with this harness's command."""

    def refresh_with(
        self,
        since: Callable[[], float | None],
        task_of: Callable[[str], str | None],
        restart: Callable[[str, str], bool] | None,
        listening: Callable[[str], bool],
    ) -> Callable[[Registration], bool] | None:
        return None  # nothing says when a session's process started
