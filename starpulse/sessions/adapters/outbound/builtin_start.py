"""The built-in session starter: what Sessions starts a task's session with when no `session_start_url` is set.

It opens the launch command of the harness a start names, else of the configured one, in the configured terminal
(`terminal`, else tmux) as a session named for the task, in the config's directory, so a fresh `starpulse serve` board
needs no start service. A terminal that opens nothing by itself refuses every such start. A start that names no model
uses the harness's default; a deployment that routes each task to its own model sets `session_start_url` instead.
"""

import logging
import os
import shutil
import subprocess
import threading
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from functools import partial
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from sqlalchemy import Engine, select

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.contracts.sessions.account_pick import AccountChoice, AccountRule
from starpulse.contracts.values.store_values import Ability
from starpulse.event_log.log import events
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.store.workspaces import WorkspaceRecords
from starpulse.harness.model.harness import HARNESS
from starpulse.harness.model.harnesses import Harnesses
from starpulse.sessions import hook_rules
from starpulse.sessions.account_pick import pick_account
from starpulse.sessions.adapters.outbound import held_lines
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes
from starpulse.sessions.adapters.outbound.restarts import terminal_reopen
from starpulse.sessions.adapters.outbound.session_start import starter
from starpulse.sessions.ports.harness import Account, SessionHarness, Windows
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError
from starpulse.sessions.ports.notify import Registration
from starpulse.sessions.ports.terminal import Terminal

logger = logging.getLogger(__name__)

#: StarPulse's address where no account names one and the caller gives none: `serve`'s default.
SERVED = "http://127.0.0.1:8766"

_PLACING = threading.Lock()  # one start picks its account at a time
#: Each task whose session a start is opening, to its harness and account: no row names it yet.
_OPENING: dict[str, tuple[str, str]] = {}

#: Opens a session as the policy's launch rules say: the task, what opens it, the route to the machine it starts on and
#: the `(harness, name)` of the account that route reaches.
Rules = Callable[[str, Callable[[], str], Multiplexer | None, tuple[str, str] | None], str]

#: Reopens an ended session's conversation with a line, submitted as its user's prompt when true, and answers its id.
Reopen = Callable[[str, bool], str]


class _ReopenRefusedError(StartFailedError):
    """The terminal opened no earlier conversation, so the task still has no session."""


def scheduler_starter(
    url: str | None,
    cwd: Path,
    adapter: SessionHarness,
    harnesses: Harnesses | None,
    terminal: Terminal,
    accounts: Sequence[Account] = (),
    woken: Callable[[str], str | None] | None = None,
    held: Callable[[str], Collection[str]] = lambda harness: (),
    allow_full: Callable[[], bool] = lambda: False,
    log: EventLog | None = None,
    rules: Rules | None = None,
    running: Callable[[str], Mapping[str, str]] = lambda harness: {},
    server: str = SERVED,
    routes: AccountRoutes = AccountRoutes(),  # noqa: B008 - frozen, and empty
    down: Callable[[str], Mapping[str, str]] = lambda harness: {},
    lines: Path | None = None,
    usage: Callable[[], Mapping[str, Windows]] = dict,
    choice: Callable[[], AccountChoice] = AccountChoice,
    took: Callable[[str], None] = lambda account: None,
    others: Mapping[str, SessionHarness] = MappingProxyType({}),
) -> Callable[..., str]:
    """A start no operator asked for by hand: the service `url` names, else the built-in starter."""
    return starter(url, by="scheduler") or builtin_starter(
        cwd,
        adapter,
        harnesses,
        terminal=terminal,
        accounts=accounts,
        woken=woken,
        held=held,
        allow_full=allow_full,
        log=log,
        rules=rules,
        running=running,
        server=server,
        routes=routes,
        down=down,
        lines=lines,
        usage=usage,
        choice=choice,
        took=took,
        others=others,
    )


def _next_account(
    adapter: SessionHarness,
    accounts: Sequence[Account],
    held: Callable[[str], Collection[str]],
    allow_full: Callable[[], bool],
    routes: AccountRoutes,
    down: Callable[[str], Mapping[str, str]],
    usage: Callable[[], Mapping[str, Windows]],
    choice: Callable[[], AccountChoice],
    took: Callable[[str], None],
    any_other: bool,
    sessions: Mapping[str, int],
) -> Account | None:
    named = [account for account in accounts if account.harness == adapter.name]
    mine = [account for account in named if routes.launches(account)]
    if named and not mine:
        raise StartFailedError(f"no {adapter.name} account names a multiplexer adapter, so none starts a session")
    if not mine:
        return None
    unreached = down(adapter.name)
    capped = {
        a.name: a.session_limit
        for a in mine
        if a.name not in unreached and a.session_limit and sessions.get(a.name, 0) >= a.session_limit
    }
    stopped = held(adapter.name)
    chosen = choice()
    account_usage = partial(adapter.account_usage, usage=usage())
    free = pick_account(mine, {*stopped, *capped, *unreached}, account_usage, chosen, allow_full())
    if free is None:
        # a switch to any other account, with one reached but full, says so in the route's own words
        if any_other and chosen.rule is not AccountRule.MANUAL_TARGET and {a.name for a in mine} - unreached.keys():
            raise StartFailedError("no other account has room")
        raise StartFailedError(_refusal(adapter.name, named, mine, capped, unreached, sessions, chosen))
    if chosen.rule is AccountRule.ROUND_ROBIN:
        took(free.name)
    return free


def run_through(route: Multiplexer, env: Mapping[str, str]) -> Callable[..., Any]:
    """`subprocess.run`'s shape for a harness's own command, run on the agents' machine with the account's `env`."""

    def run(
        argv: Sequence[str], *, cwd: Path, timeout: float | None = None, **_: object
    ) -> subprocess.CompletedProcess[str]:
        added = ["env", *(f"{name}={value}" for name, value in env.items())] if env else []
        done = route.run([*added, *argv], PurePosixPath(cwd), timeout=timeout)
        return subprocess.CompletedProcess(argv, done.exit_code, done.output, done.output)

    return run


def _refusal(
    harness: str,
    named: Sequence[Account],
    mine: Sequence[Account],
    capped: Mapping[str, int],
    unreached: Mapping[str, str],
    sessions: Mapping[str, int],
    choice: AccountChoice,
) -> str:
    """Why no account takes a start. `no <harness> account has room` marks a start that waits for room."""
    why = {name: f"is full, {sessions[name]} of its {limit} sessions are live" for name, limit in capped.items()}
    why |= {a.name: f"is down: {unreached[a.name]}" for a in mine if a.name in unreached}
    if choice.rule is AccountRule.MANUAL_TARGET:
        if all(account.name != choice.target for account in named):
            return f"the manual target {choice.target} is no {harness} account"
        if all(account.name != choice.target for account in mine):
            return f"the manual target {choice.target} names no multiplexer adapter"
        return f"no {harness} account has room: the manual target {choice.target} {why.get(choice.target, 'is full')}"
    reasons = [f"account {name} {reason}" for name, reason in why.items()]
    if len(why) < len(mine):
        reasons.append("the rest are full" if why else "each is full")
    return f"no {harness} account has room: {'; '.join(reasons)}"


def _claim_account(
    task: str,
    harness: str,
    pick: Callable[[Mapping[str, int]], Account | None],
    running: Callable[[str], Mapping[str, str]],
) -> Account | None:
    """The account of `harness` `pick` takes for `task`, counted against it until `_OPENING` drops the task. The
    task's own session is not counted, as this start takes its place."""
    with _PLACING:
        opening = {each: name for each, (on, name) in _OPENING.items() if on == harness}
        live = {**running(harness), **opening}
        live.pop(task, None)
        account = pick(Counter(live.values()))
        if account:
            _OPENING[task] = (harness, account.name)
    return account


def builtin_starter(
    cwd: Path,
    adapter: SessionHarness,
    harnesses: Harnesses | None = None,
    *,
    terminal: Terminal,
    accounts: Sequence[Account] = (),
    woken: Callable[[str], str | None] | None = None,
    held: Callable[[str], Collection[str]] = lambda harness: (),
    allow_full: Callable[[], bool] = lambda: False,
    log: EventLog | None = None,
    rules: Rules | None = None,
    run: Callable[..., Any] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
    running: Callable[[str], Mapping[str, str]] = lambda harness: {},
    server: str = SERVED,
    routes: AccountRoutes = AccountRoutes(),  # noqa: B008 - frozen, and empty
    down: Callable[[str], Mapping[str, str]] = lambda harness: {},
    lines: Path | None = None,
    usage: Callable[[], Mapping[str, Windows]] = dict,
    choice: Callable[[], AccountChoice] = AccountChoice,
    took: Callable[[str], None] = lambda account: None,
    others: Mapping[str, SessionHarness] = MappingProxyType({}),
) -> Callable[..., str]:
    """Start a task's session in `terminal`, in the workspace a rule made for it else `cwd`, and answer the new session's
    id. The session's row in `log`'s store names its task from the start. A start this config can make is opened through
    `rules`, which records the launch's facts and opens it only as the policy's rules on them say.

    An account `routes` maps to a multiplexer adapter is opened through it, and `terminal` and this machine's programs
    are not asked; one `routes` does not launch is never picked. The first line of a session opened through one is held
    in `lines` until it registers its inbox.

    A start that names a `harness` other than `adapter`'s runs on the adapter `others` holds for it.
    With `accounts` of the harness it runs on, the session runs on the one `pick_account` takes by `choice` and each
    meter's `usage`, never one `held` names, and its row names it, else `StartFailedError`; round robin's pick is kept by
    `took`. An account `down` names, as its route does not answer, takes no start at all. An account with a
    `session_limit` takes no start while `running` of its harness, each task holding a session slot to its account, names it that many
    times, whatever `allow_full` says.
    The session reaches StarPulse at its account's `starpulse_url`, else at `server` as its account's machine does.
    A terminal that opens nothing by itself, a missing program the terminal or the adapter needs, a session the adapter
    cannot make, or a terminal that cannot start, raises
    `StartFailedError` naming the cause, as does a `harness` with no adapter.
    A start with `leaving` moves the task off that account: it takes another, `to` when that names one, under a terminal
    name of its own, and its row's reason is `switch`.
    `closing` closes the stopped session this one replaces, whose terminal holds the task's name: it is called once an
    account has room, just before the terminal opens.
    The workspace the owner's command made for the task is marked trusted for the account before a session opens in it
    on this machine; one that cannot be raises `StartFailedError` and opens none.
    `reopen` names an ended session of the task, under any of its ids: its conversation is reopened on the account its
    row records, and its row's id answered, while that account has room and the harness can still resume it; else a new
    session starts, on the account `choice` picks as for any other. `answer` is submitted to the reopened one as its user's prompt, and is a new one's `text`.
    `mode` is accepted so the seam matches `session_start_url` and ignored. `verb` is the prompt's verb (`Start`,
    `Resume`, or a policy's), and `text` what the session is told after it, in the same line. `model` and `effort` pass `--model` and `--effort` as `harnesses` maps them; one it
    does not offer passes neither.
    """

    def folder(task: str) -> tuple[Path, str, bool]:
        """The folder `task`'s session opens in, its workspace unless it has none or it was removed, else `cwd`; and the
        worktree its harness is to make there, "" for none; and whether the folder was made for the task."""
        if log is None:
            return cwd, "", False
        with log.engine.connect() as db:
            uuid = db.execute(select(task_uuid.of(task))).scalar_one()
        made = WorkspaceRecords(log.engine).read(uuid)
        if not made or made["removedOn"] is not None:
            return cwd, "", False
        own = made["kind"] == "commands"
        return Path(made["folder"]), task if made["kind"] == "harness" else "", own

    def _check_terminal() -> None:
        """Refuse a start this machine's terminal cannot make, before `new_session`, which may create a chat."""
        if not terminal.automatic:
            raise StartFailedError(
                'a plain terminal gives no automatic starts; set terminal = "tmux" to start sessions'
            )
        for program in terminal.needs:
            if which(program) is None:
                raise StartFailedError(f"the built-in starter needs {program} on PATH")

    def runner(account: Account | None) -> Callable[..., Any]:
        """What runs a harness's own command on `account`'s machine, in its environment."""
        env = account.env if account else {}
        if route := routes.of(account):
            return run_through(route, env)
        return partial(run, env={**os.environ, **env}) if env else run

    def ended(chosen: SessionHarness, task: str, session: str) -> tuple[list[Account], Reopen] | None:
        """The account of `task`'s ended `session`, if any, and what reopens its conversation there; None when it cannot
        be reopened, as when `chosen` did not run it. An account that is down is not asked."""
        if log is None or lines is None:
            return None
        rows = (row for row in session_tasks.listed(log.engine, task) if row.harness == chosen.name)
        if (row := next((row for row in rows if session in (row.session, row.runs)), None)) is None:
            return None
        named = [account for account in accounts if account.harness == chosen.name]
        own = [account for account in named if account.name == row.account]
        account = own[0] if own else None
        # reopened as it was opened: its row's terminal is what says whether it runs
        if (named and not account) or bool(routes.of(account)) != bool(row.terminal):
            return None
        if account and account.name in down(chosen.name):
            return None
        try:
            found = chosen.conversation(row.runs, runner(account), folder(task)[0])
        except (MultiplexerError, OSError, subprocess.SubprocessError) as error:
            logger.warning("cannot tell whether session %s can be reopened: %s", row.runs, error)
            return None
        return (own, partial(reopened, chosen, log.engine, lines, task, row, found)) if found else None

    def reopened(
        chosen: SessionHarness,
        engine: Engine,
        kept: Path,
        task: str,
        row: session_tasks.Listed,
        began_in: Path,
        line: str,
        typed: bool,
    ) -> str:
        """The id of `row`, whose conversation was reopened with `line` and so holds `task` again."""
        reopen = terminal_reopen(chosen, terminal, engine, accounts, server, kept, routes, typed=typed)
        if not reopen(Registration(row.runs, "", "", str(began_in)), line):
            raise _ReopenRefusedError(f"the terminal did not reopen session {row.runs}")
        try:
            session_tasks.taken(engine, task, row.session)  # a row its task had let go of is its live one again
        except Exception:
            # the session runs: a raise would report it unstarted and start another
            logger.warning("cannot record that %s runs %s", row.session, task, exc_info=True)
        return row.session

    def start(
        task: str,
        *,
        harness: str | None = None,
        mode: str = "interactive",
        verb: str = "Start",
        model: str | None = None,
        effort: str | None = None,
        text: str | None = None,
        quiet: str | None = None,
        leaving: str | None = None,
        to: str | None = None,
        closing: Callable[[], None] | None = None,
        answer: str | None = None,
        reopen: str | None = None,
    ) -> str:
        _ = mode
        if quiet:  # every session opened here is given something to read
            raise StartFailedError(
                "the built-in starter reopens no conversation quietly; set session_start_url to do so"
            )
        chosen = adapter if harness in (None, adapter.name) else others.get(harness)
        if chosen is None:
            raise StartFailedError(f"the built-in starter has no adapter for {harness}")
        if Ability.LAUNCH not in chosen.abilities:
            raise StartFailedError(f"{chosen.name} cannot start a session: it has no launch ability")
        known = harnesses.harnesses.get(chosen.name) if harnesses else None
        pool = accounts
        if leaving is not None:  # a switch: another account than the task's session is on, and `to` when it names one
            if to == leaving:
                raise StartFailedError(f"{task} already runs on the {to} account")
            pool = [a for a in accounts if a.name != leaving and to in (None, a.name)]
            if not any(a.harness == chosen.name for a in pool):
                raise StartFailedError("no other account has room")
        counted = running if any(a.session_limit for a in pool) else lambda harness: {}
        any_other = leaving is not None and to is None

        def claim(among: Sequence[Account], took: Callable[[str], None]) -> Account | None:
            pick = partial(_next_account, chosen, among, held, allow_full, routes, down, usage, choice, took, any_other)
            return _claim_account(task, chosen.name, pick, counted)

        def open_on(account: Account | None, reopens: Reopen | None = None) -> str:
            opened = partial(
                open_session,
                chosen,
                task,
                verb,
                text or "",
                known,
                model,
                effort,
                account,
                leaving is not None,
                closing,
                reopens,
                answer,
            )
            try:
                if (route := routes.of(account)) is None:
                    _check_terminal()
                far = (account.harness, account.name) if account and route else None
                return opened() if rules is None else rules(task, opened, route, far)
            finally:
                _OPENING.pop(task, None)  # its row, written as it opened, names its account from here

        if reopen and (earlier := ended(chosen, task, reopen)):
            own, reopens = earlier
            try:
                account = claim(own, lambda name: None)  # no new pick, so round robin's turn stays
            except StartFailedError as refused:
                logger.info("%s starts a new session, as its earlier one cannot be reopened: %s", task, refused)
            else:
                try:
                    return open_on(account, reopens)
                except _ReopenRefusedError as refused:
                    logger.warning("%s starts a new session: %s", task, refused)
        return open_on(claim(pool, took))

    def open_session(
        chosen: SessionHarness,
        task: str,
        verb: str,
        text: str,
        known: Any,
        model: str | None,
        effort: str | None,
        account: Account | None,
        switching: bool,
        closing: Callable[[], None] | None,
        reopens: Reopen | None,
        answer: str | None,
    ) -> str:
        env = account.env if account else {}
        opens_in, worktree, own = folder(task)
        route = routes.of(account)
        name = f"starpulse-{task}"
        if own and route is None:  # trust is a permission: never given to a folder that was not made for the task
            chosen.trust({**os.environ, **env}, opens_in)
        if reopens:
            return reopens(answer or "\n".join(filter(None, (f"{verb} {task}", text))), bool(answer))
        text = "\n".join(filter(None, (answer, text)))
        try:
            session = chosen.new_session(runner(account), opens_in)
            if switching:  # the old session may still hold the task's name on the same machine
                name = f"{name}-{session[-8:]}"
            agent = known.agents().get((model or "", effort)) if known else None
            hold = (
                partial(held_lines.hold, lines, chosen.name, account.name, session)
                if account and route and lines
                else None
            )
            launch = chosen.launch(task, verb, agent, session, routes.reached(account, server), hold, worktree, text)
            if closing:
                closing()
            if route:
                try:
                    route.start(name, hook_rules.issued(session, launch, routes.env(account)), PurePosixPath(opens_in))
                except MultiplexerError:
                    if lines:
                        held_lines.drop(lines, session)
                    raise
            elif which(launch[0]) is None:
                raise StartFailedError(f"the built-in starter needs {launch[0]} on PATH")
            else:
                terminal.start(name, hook_rules.issued(session, launch, env), opens_in)
        except MultiplexerError as error:
            raise StartFailedError(f"the {account.adapter if account else ''} adapter: {error}") from error
        if log is not None:
            # the session holds its task from here: the row is made now, so its own report adds nothing to it and it
            # takes the start's reason and account
            try:
                reason = "switch" if switching else (woken(task) if woken else None) or "claim"
                session_tasks.bind(
                    log.engine,
                    chosen.name,
                    session,
                    task,
                    reason=reason,
                    account=account.name if account else None,
                    terminal=f"{account.adapter}:{name}" if account and route else None,
                )
            except Exception:
                # the session runs: a raise would report it unstarted and start another
                logger.warning("cannot record that %s runs %s", session, task, exc_info=True)
        if not chosen.reports_open and log is not None:
            events.publish(
                HARNESS.name, "SESSION_STARTED", actor=chosen.name, task=task, data={"session": session}, log=log
            )
        return session

    return start
