"""A restart over the harness's own seams: its process registry, and the `[bridge] resume` command, else its terminal."""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from sqlalchemy import Engine

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.sessions import hook_rules
from starpulse.sessions.adapters.outbound import held_lines
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes, session_name
from starpulse.sessions.adapters.outbound.claude_code_notify import resume_with
from starpulse.sessions.identity import running_session
from starpulse.sessions.ports.harness import Account, RunningSession, SessionHarness
from starpulse.sessions.ports.multiplexer import MultiplexerError
from starpulse.sessions.ports.notify import Registration
from starpulse.sessions.ports.session import SessionRefused
from starpulse.sessions.ports.terminal import Terminal

logger = logging.getLogger(__name__)


def _account_of(engine: Engine, harness: str, accounts: Sequence[Account]) -> Callable[[str], Account | None]:
    """The account a session of `harness` records on its row, None for one that records none."""
    named = {account.name: account for account in accounts if account.harness == harness}
    if not named:
        return lambda session: None
    return lambda session: named.get(session_tasks.account_of(engine, harness, session))


def account_env(engine: Engine, harness: str, accounts: Sequence[Account]) -> Callable[[str], Mapping[str, str]]:
    """The environment a resume of a session of `harness` takes: that of the account its row records, else none."""
    account_of = _account_of(engine, harness, accounts)
    return lambda session: account.env if (account := account_of(session)) else {}


def terminal_reopen(
    harness: SessionHarness,
    terminal: Terminal,
    engine: Engine,
    accounts: Sequence[Account],
    server: str,
    lines: Path,
    routes: AccountRoutes = AccountRoutes(),  # noqa: B008 - frozen, and empty
    *,
    typed: bool = False,
) -> Callable[[Registration, str], bool]:
    """A resume that reopens the session's conversation through its account's adapter, else in `terminal`, in its folder
    and on the account its row records, and has `line`, kept in `lines` until then, handed to its inbox; False when
    nothing opened, as on an account `routes` does not launch. The session reaches StarPulse at its account's
    `starpulse_url`, else at `server` as its account's machine does. With `typed`, `line` is submitted as the prompt of
    the session's user instead."""
    account_of = _account_of(engine, harness.name, accounts)
    listed = any(account.harness == harness.name for account in accounts)  # a harness with none runs in the terminal

    def reopen(registration: Registration, line: str) -> bool:
        session, folder = registration.session, Path(registration.cwd)
        account = account_of(session)
        route = routes.of(account)
        # an adapter's folder is on the agents' machine, where this one cannot look
        if not route and not (terminal.automatic and (not listed or routes.launches(account)) and folder.is_dir()):
            return False
        name = session_name(engine, session)
        try:
            # a file, as a terminal's command line is too short for a batch of events
            kept = None if route or typed else held_lines.write_private(lines / f"{session}.line", line)
            if not (command := harness.reopen(session, kept, routes.reached(account, server), line if typed else "")):
                return False
            issued = hook_rules.issued(session, command, routes.env(account))
            if route and account:  # its machine runs no StarPulse command to read a file kept here
                if not typed:
                    held_lines.hold(lines, harness.name, account.name, session, line)
                try:
                    route.start(name, issued, PurePosixPath(folder))
                except MultiplexerError:
                    held_lines.drop(lines, session)
                    raise
            else:
                terminal.start(name, issued, folder)
        except (StartFailedError, MultiplexerError, OSError) as exc:  # a terminal that is not installed: `OSError`
            logger.warning("cannot reopen session %s: %s", session, exc)
            return False
        return True

    return reopen


@dataclass(frozen=True)
class HarnessRestarts:
    """Stops a session through `harness` and resumes it with `command`, its `{why}` reading `restart`, else with
    `reopen` when `command` is empty."""

    harness: SessionHarness
    command: Sequence[str]
    prompts: bool = True
    """Whether what starts sessions can resume one on a prompt of its user's."""
    env_of: Callable[[str], Mapping[str, str]] = field(kw_only=True)
    reopen: Callable[[Registration, str], bool] | None = field(default=None, kw_only=True)

    def running(self, holder: str, continuation: str) -> RunningSession | None:
        return running_session(self.harness, holder, continuation)

    def stopped(self, holder: str, continuation: str) -> str:
        running = self.running(holder, continuation)
        session = running.session if running else self.harness.local_id(continuation or holder)
        return session if self.prompts and session and self.harness.user_stopped(session) else ""

    def stop(self, session: RunningSession) -> None:
        if not (self.command or self.reopen):  # a stopped session nothing reopens would be lost
            raise SessionRefused("no [bridge] resume is set and the terminal opens nothing by itself")
        self.harness.stop(session)

    def resume(self, session: RunningSession, prompt: str) -> bool | None:
        resume = resume_with(self.command, why="restart", env_of=self.env_of, reopen=self.reopen)
        return resume(Registration(session.session, "", "", session.cwd), prompt)
