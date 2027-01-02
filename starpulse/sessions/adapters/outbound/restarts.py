"""A restart over the harness's own seams: its listing of what runs, and what reopens its conversation."""

import logging
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from sqlalchemy import Engine

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.sessions import typed_prompts
from starpulse.sessions import hook_rules
from starpulse.sessions.adapters.outbound import held_lines
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes, held_by, session_name, told
from starpulse.sessions.identity import conversation, running_session
from starpulse.sessions.ports.harness import NO_MACHINE, Account, Reach, RunningSession, SessionHarness, runs_on_machine
from starpulse.sessions.ports.multiplexer import FolderGone, Multiplexer, MultiplexerError
from starpulse.sessions.ports.notify import Registration
from starpulse.sessions.ports.session import SessionRefused
from starpulse.sessions.workspace import folder_answer

logger = logging.getLogger(__name__)


def _account_of(engine: Engine, harness: str, accounts: Sequence[Account]) -> Callable[[str], Account | None]:
    """The account a session of `harness` records on its row, None for one that records none."""
    named = {account.name: account for account in accounts if account.harness == harness}
    if not named:
        return lambda session: None
    return lambda session: named.get(session_tasks.account_of(engine, harness, session))


def _runs_on(
    harness: SessionHarness, engine: Engine, accounts: Sequence[Account], routes: AccountRoutes
) -> Callable[[Registration], Account | None]:
    """The account a session's row records, else the one it registered from or its conversation belongs to."""
    account_of = _account_of(engine, harness.name, accounts)
    own = [account for account in accounts if account.harness == harness.name]

    def runs_on(registration: Registration) -> Account | None:
        if account := account_of(registration.session) or told(accounts, registration.config_dir):
            return account
        return harness.owner(registration.session, own, routes.of) if own else None

    return runs_on


def _any_account(account: Account, session: str) -> bool:
    return True


def account_reopens(
    harness: SessionHarness,
    engine: Engine,
    accounts: Sequence[Account],
    routes: AccountRoutes,
    usable: Callable[[Account, str], bool] = _any_account,
) -> Callable[[Registration], bool]:
    """Whether a session runs on an account an adapter reopens it through, and `usable` says it may be resumed on."""
    runs_on = _runs_on(harness, engine, accounts, routes)

    def reopens(registration: Registration) -> bool:
        with suppress(StartFailedError, MultiplexerError):
            account = runs_on(registration)
            return bool(account and routes.of(account)) and usable(account, registration.session)
        return False

    return reopens


def _refuse_gone(route: Multiplexer, folder: PurePosixPath) -> None:
    """`FolderGone` when the machine of `route` says `folder` is not there; one that cannot say refuses nothing."""
    if folder_answer(str(folder), route, Path("/"))[0] == "absent":
        raise FolderGone(f"its folder {folder} is gone, so the session cannot be reopened")


def account_reopen(
    harness: SessionHarness,
    engine: Engine,
    accounts: Sequence[Account],
    server: str,
    lines: Path,
    routes: AccountRoutes = AccountRoutes(),  # noqa: B008 - frozen, and empty
    *,
    typed: bool = False,
    agent: Callable[[str], tuple[str, str | None] | None] = lambda session: None,
    applied: Callable[[str, float], None] = lambda session, at: None,
    usable: Callable[[Account, str], bool] = _any_account,
) -> Callable[[Registration, str], bool]:
    """A resume that reopens the session's conversation through its account's adapter, in its folder and on the account
    its row records, else the one it registered from or its conversation belongs to, and has `line`, kept in `lines`
    until then, handed to its inbox; False when nothing opened, as on an account that names no adapter or that
    `usable` refuses the session. `FolderGone`
    when that folder is gone from the account's machine, which no retry mends. The session
    reaches StarPulse at its account's `starpulse_url`, else at `server` as its account's machine does. With `typed`,
    `line` is submitted as the prompt of the session's user instead. `agent` answers the `(model, effort)` a session's
    conversation is reopened on, and `applied` is told of each session that did reopen and when its reopen began."""
    runs_on = _runs_on(harness, engine, accounts, routes)

    def reopen(registration: Registration, line: str) -> bool:
        session = registration.session
        try:
            account = runs_on(registration)
            if not account or not (route := routes.of(account)):
                return False
            folder = PurePosixPath(registration.cwd)
            _refuse_gone(route, folder)  # ahead of `usable`, whose refusal is retried until usage returns
            if not usable(account, session):
                return False
            # a harness with no inbox is given the line as its prompt, the one way it reads it
            prompted = typed or harness.turn_over(session) is not None
            reached, prompt = routes.reached(account, server), line if prompted else ""
            if not (command := harness.reopen(session, reached, prompt, agent(session))):
                return False
            name = session_name(engine, session)
            if route.running(name):  # refused before `hold`: the line held is for the one running, and is left to it
                raise MultiplexerError(f"{name} is already running")
            if not prompted and line:  # an empty one would be read as a message with nothing in it
                held_lines.hold(lines, harness.name, account.name, session, line)
            typed_prompts.sent(lines, session, harness.command_prompt(command))
            env = {**routes.env(account), **held_by(engine, session, registration.cwd, route)}
            issued = hook_rules.issued(harness.name, session, command, env)
            at = time.time()
            try:
                route.start(name, issued, folder)
            except MultiplexerError:
                if not prompted:
                    held_lines.drop(lines, session)
                raise
        except FolderGone:
            raise
        except (StartFailedError, MultiplexerError, OSError) as exc:  # a line that cannot be held: `OSError`
            logger.warning("cannot reopen session %s: %s", session, exc)
            return False
        try:
            applied(session, at)
        except Exception:
            # the session runs: a raise would report it unstarted
            logger.warning("cannot record what session %s was reopened on", session, exc_info=True)
        return True

    return reopen


def _registration(session: RunningSession) -> Registration:
    return Registration(session.session, "", "", session.cwd, config_dir=session.config_dir)


@dataclass(frozen=True)
class HarnessRestarts:
    """Stops a session through `harness` and resumes it with `reopen`, when `reopens` says that can. One of an account
    `routes` reaches is asked of that account's machine: whether its user stopped it, and, where this machine does not
    list it, whether it runs. One no adapter opened is listed on the machine `reach` finds for it."""

    harness: SessionHarness
    reopen: Callable[[Registration, str], bool] | None = None
    prompts: bool = True
    """Whether what starts sessions can resume one on a prompt of its user's."""
    reopens: Callable[[Registration], bool] = lambda registration: True
    engine: Engine | None = None
    accounts: Sequence[Account] = ()
    routes: AccountRoutes = AccountRoutes()  # noqa: RUF009 - frozen, and empty
    config_dir: Callable[[str], str | None] = lambda session: None
    """The settings folder a session registered from."""
    reach: Reach = NO_MACHINE
    """The machine of a session no adapter opened."""

    def running(self, holder: str, continuation: str) -> RunningSession | None:
        # the folder is read now: an ended session's registration is gone by its resume
        if found := self._running(holder, continuation):
            return replace(found, config_dir=self.config_dir(found.session))
        return None

    def _running(self, holder: str, continuation: str) -> RunningSession | None:
        if (here := running_session(self.harness, holder, continuation)) or self.engine is None:
            return here
        for session in conversation(holder, continuation):
            held = self.routes.opened(self.engine, session)
            if held and not held.ended and self.routes.running(self.engine, session):
                return RunningSession(held.ids[-1], 0, "")
            if not held and runs_on_machine(self.harness, session, self.reach):
                return RunningSession(session, 0, "")
        return None

    def stopped(self, holder: str, continuation: str) -> str:
        running = self.running(holder, continuation)
        session = running.session if running else self.harness.local_id(continuation or holder)
        return session if self.prompts and session and self._stopped_at(session, running) is not None else ""

    def interrupted_at(self, session: RunningSession) -> float | None:
        return self._stopped_at(session.session, session)

    def _stopped_at(self, session: str, running: RunningSession | None) -> float | None:
        # the actor waits for a background command of a session this machine lists, and sees none of any other
        spare_jobs = running is not None and not running.pid
        machine = self.routes.machine_of(self.engine, session, self.accounts) if self.engine else None
        if machine is None:  # only its account's adapter reads its transcript
            return None
        account, route = machine
        try:
            return self.harness.user_stopped_through(session, route, account.env, spare_jobs=spare_jobs)
        except MultiplexerError as error:  # a machine that does not answer takes no prompt either
            logger.warning("cannot tell whether the user stopped session %s: %s", session, error)
            return None

    def stop(self, session: RunningSession, *, replaced: bool = False) -> None:
        if not (replaced or self.reopen):  # a stopped session nothing reopens would be lost
            raise SessionRefused("no account names a multiplexer adapter, so nothing would reopen it")
        if not (replaced or self.reopens(_registration(session))):
            raise SessionRefused(
                "no multiplexer adapter reaches the session's account, or it is out of usage, so nothing would reopen it"
            )
        if session.pid or self.engine is None:
            self.harness.stop(session)
        elif held := self.routes.opened(self.engine, session.session):
            try:
                held.route.close(held.name)
            except MultiplexerError as error:
                raise SessionRefused(str(error)) from error
        elif runs_on_machine(self.harness, session.session, self.reach):
            raise SessionRefused(f"{session.session} runs on its account's machine, where no adapter can stop it")

    def resume(self, session: RunningSession, prompt: str) -> bool | None:
        try:
            return bool(self.reopen) and self.reopen(_registration(session), prompt)
        except FolderGone as gone:
            logger.warning("cannot reopen session %s: %s", session.session, gone)
            return False
