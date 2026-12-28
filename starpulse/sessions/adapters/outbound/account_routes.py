"""Which multiplexer adapter an account's sessions go through, and whether that route answers.

A session StarPulse opens through an adapter records it on its row as `<adapter>:<name>`, and only such a session is
asked of the adapter: one a person opened is judged by its harness, as is one on the board's `terminal`.

A failed call on a route that no longer answers marks its account down, with the reason, until a call on it is good
again. Nothing retries it on a timer: the next call, or a person's Reconnect, finds it back. The mark is kept in the
`state` bucket, so every process reads what any one of them found.
"""

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache, partial
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import Engine

from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.contracts.values.store_values import AccountState, SessionState
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions import switched
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.sessions import hook_rules
from starpulse.sessions.adapters.outbound import claude_code_usage, held_lines
from starpulse.sessions.adapters.outbound.multiplexer_herdr import HerdrMultiplexer
from starpulse.sessions.adapters.outbound.multiplexer_ssh import SshMultiplexer
from starpulse.sessions.ports.harness import Account, SessionHarness, Windows
from starpulse.sessions.ports.multiplexer import (
    THIS_MACHINE,
    Completed,
    Multiplexer,
    MultiplexerError,
    SessionReach,
)
from starpulse.sessions.workspace import HeldSession

logger = logging.getLogger(__name__)

_DOWN = "accounts.down"
#: A name nothing is started under, so asking whether it runs only tries the route.
_PROBE = "starpulse-route"
_REASON_LIMIT = 160


def session_name(engine: Engine, session: str) -> str:
    """The name `session`'s process is opened and closed under, on its account's machine as in a terminal: the one its
    row recorded when an adapter opened it, else its task's."""
    if row := session_tasks.opened_by(engine, session):
        return row[2].partition(":")[2]
    return f"starpulse-{session_tasks.task_of(engine, session) or session[:8]}"


@dataclass(frozen=True)
class Holding:
    """A session StarPulse opened through an adapter: its harness, every id it has had, and that adapter."""

    harness: str
    ids: tuple[str, ...]
    ended: bool
    route: Multiplexer


@dataclass(frozen=True)
class AccountRoutes:
    """The adapter of each account that names one, keyed by its harness and name.

    An account that names none runs in the board's `terminal` while the config writes that setting, or while no account
    names an adapter; else it launches nothing.
    """

    adapters: Mapping[tuple[str, str], Multiplexer] = field(default_factory=dict)
    terminal_written: bool = True

    def of(self, account: Account | None) -> Multiplexer | None:
        return self.adapters.get((account.harness, account.name)) if account else None

    def reached(self, account: Account | None, server: str) -> str:
        """The address a session on `account` reaches StarPulse at: the one the account names, else `server` as its
        adapter's machine reaches it."""
        route = self.of(account)
        named = account.starpulse_url if account else ""
        return (named or (route.reached(server) if route else server)).rstrip("/")

    def task_routes(self, engine: Engine, harness: str, task: str) -> list[Multiplexer]:
        """Each adapter a `harness` session of `task` was opened through."""
        if not self.adapters:
            return []
        rows = session_tasks.listed(engine, task)
        opened = dict.fromkeys(row.account for row in rows if row.terminal and row.harness == harness)
        return [adapter for account in opened if (adapter := self.adapters.get((harness, account)))]

    def env(self, account: Account | None) -> Mapping[str, str]:
        """The variables a session on `account` is opened with: its own, less those its way back gives, unless the
        account names its own address."""
        if not account:
            return {}
        route = self.of(account)
        if not route or account.starpulse_url:
            return account.env
        return {name: value for name, value in account.env.items() if name not in route.exports}

    def launches(self, account: Account | None) -> bool:
        """Whether a session on `account`, or with None on no account, can be opened at all."""
        return self.of(account) is not None or self.terminal_written or not self.adapters

    def opened(self, engine: Engine, session: str) -> tuple[str, str] | None:
        """The `(harness, account)` whose adapter `session` was opened through; None for one opened through none."""
        if not (self.adapters and session and (row := session_tasks.opened_by(engine, session))):
            return None
        key = (row[0], row[1])
        return key if key in self.adapters else None

    def route_of(self, engine: Engine, session: str) -> Multiplexer | None:
        """The adapter `session` was opened through, which its commands run through too."""
        key = self.opened(engine, session)
        return self.adapters[key] if key else None

    def held(
        self, engine: Engine, task: str, accounts: Sequence[Account], harnesses: Mapping[str, SessionHarness]
    ) -> list[HeldSession]:
        """`task`'s sessions as its workspace reaches them, oldest first: each opened through an adapter there, every
        other on this machine. Once one was opened through an adapter, a session opened through none whose account
        names an adapter is left out. A harness's remove runs with its session's account variables."""
        rows = session_tasks.listed(engine, task)
        of = {(account.harness, account.name): account for account in accounts}
        through = [self.adapters.get((row.harness, row.account)) if row.terminal else None for row in rows]
        held = []
        for row, route in zip(rows, through, strict=True):
            key = (row.harness, row.account)
            if any(through) and not route and key in self.adapters:
                continue
            harness, account = harnesses.get(row.harness), of.get(key)
            remove = harness.worktree_remove(row.runs) if harness else []
            if remove and (env := self.env(account)):
                remove = ["env", *(f"{name}={value}" for name, value in env.items()), *remove]
            held.append(
                HeldSession(route, tuple(remove), (row.harness, row.account) if route and row.account else None)
            )
        return held

    def address_of(self, engine: Engine, session: str, accounts: Sequence[Account]) -> str:
        """StarPulse's address as the machine of `session`'s account reaches it; "" when that account names none."""
        key = self.opened(engine, session)
        return next((a.starpulse_url for a in accounts if (a.harness, a.name) == key), "")

    def hand_line(self, folder: Path, session: str, socket: str, token: str) -> bool:
        """Write the first line `folder` holds for `session` into the inbox it registered."""
        return held_lines.hand(folder, self.adapters, session, socket, token)

    def machine_of(
        self, engine: Engine, session: str, accounts: Sequence[Account]
    ) -> tuple[Account, Multiplexer] | None:
        """The Claude Code account `session` runs on and its adapter, however the session was opened; None when the
        account names no adapter."""
        if not self.adapters:
            return None
        name = session_tasks.account_of(engine, CLAUDE_CODE, session)
        named = (a for a in accounts if (a.harness, a.name) == (CLAUDE_CODE, name))
        return next(((a, route) for a in named if (route := self.of(a))), None)

    def running(self, engine: Engine, session: str) -> bool | None:
        """Whether `session` still runs, as the adapter it was opened through says; None for one opened through none. An
        adapter that cannot tell counts it as running, so no live session is replaced."""
        if not (self.adapters and (row := session_tasks.opened_by(engine, session))):
            return None
        harness, account, terminal = row
        if not (adapter := self.adapters.get((harness, account))):
            return None
        try:
            return adapter.running(terminal.partition(":")[2])
        except MultiplexerError as error:
            logger.warning("cannot tell whether session %s runs: %s", session, error)
            return True

    def sessions(self, engine: Engine, harness: str, accounts: Sequence[Account], *, starts: bool) -> SessionReach:
        """What reaches each session of `harness` on the machine of the account its row records, which starts one there
        only where `starts`."""
        if not self.adapters:
            return THIS_MACHINE
        named = {account.name: account for account in accounts if account.harness == harness}

        def of(session: str) -> Multiplexer | None:
            return self.adapters.get((harness, session_tasks.account_of(engine, harness, session)))

        def start(session: str, command: Sequence[str], cwd: PurePosixPath) -> bool:
            account = named.get(session_tasks.account_of(engine, harness, session))
            if not (starts and (route := self.of(account))):
                return False
            opening = hook_rules.issued(session, command, self.env(account))
            route.start(session_name(engine, session), opening, cwd)
            return True

        return SessionReach(of, partial(self.running, engine), start)

    def holding(self, engine: Engine, session: str) -> Holding | None:
        """The session `session` names, under any of its ids, when it was opened through an adapter; None otherwise."""
        if not self.adapters or not (opened := session_tasks.opened_row(engine, session)):
            return None
        harness, row = opened
        if not (adapter := self.adapters.get((harness, row.account))):
            return None
        ids = (row.session, *(row.harness_ids or ()))
        return Holding(harness, ids, row.ended_on is not None, adapter)

    def gone(self, engine: Engine, local: Callable[[str], bool]) -> Callable[[str], bool]:
        """Whether a session no longer runs: its adapter's answer, else `local`'s."""
        reach = SessionReach(running=partial(self.running, engine))
        return lambda session: not reach.runs(session, lambda each: not local(each))

    def close_switched(self, state: Bucket, states: AccountStates) -> None:
        """Close each switched session whose account's route is not marked down. One that fails is tried at the next
        change of the marks."""
        down = states.marks()
        for session, row in switched.unclosed(state).items():
            adapter = self.adapters.get((row["harness"], row["account"]))
            if adapter and f"{row['harness']}/{row['account']}" not in down:
                try:
                    adapter.close(row["terminal"].partition(":")[2])
                except MultiplexerError as error:
                    logger.warning("cannot close the session %s was switched from: %s", row["task"], error)
                else:
                    switched.closed(state, session)

    def follow_switched(self, state: Bucket, states: AccountStates, stop: StopEvent) -> None:
        """Close the switched sessions now and as each account comes back, until `stop`."""
        if self.adapters:
            states.follow(partial(self.close_switched, state, states), stop)

    def ender(
        self, engine: Engine, command: Callable[[str, str], bool] | None, *, idle_only: bool = True
    ) -> Callable[[str, str], bool] | None:
        """What ends a task's sessions: each adapter one was opened through closes it, and `command`, the config's
        `[bridge] end`, runs as it does with no adapter. With `idle_only` a session mid-turn is left to the end its settle
        runs; without it, as for a session the scheduler found gone, it is closed all the same."""
        if not self.adapters:
            return command

        def end(task: str, lane: str = "") -> bool:
            closed = self._close(engine, task, idle_only)
            return (command is None or command(task, lane)) and closed

        return end

    def _close(self, engine: Engine, task: str, idle_only: bool) -> bool:
        rows = [row for row in session_tasks.listed(engine, task) if row.terminal]
        if idle_only and any(row.state in (SessionState.WORKING, SessionState.STOPPED) for row in rows):
            return True
        closed = True
        for harness, account, terminal in {(row.harness, row.account, row.terminal) for row in rows if row.terminal}:
            if adapter := self.adapters.get((harness, account)):
                try:
                    adapter.close(terminal.partition(":")[2])
                except MultiplexerError as error:
                    logger.warning("cannot close %s's session: %s", task, error)
                    closed = False
        return closed


class AccountStates:
    """Which accounts are down, since when and why."""

    def __init__(self, state: Bucket, now: Callable[[], float] = time.time) -> None:
        self._state = state
        self._now = now

    def marks(self) -> dict[str, dict[str, Any]]:
        """Each down account, as `<harness>/<name>`, to its `reason` and `since`."""
        return kept.load_map(self._state, _DOWN)

    def down(self, harness: str) -> dict[str, str]:
        """Each account of `harness` that is down, to its short reason."""
        mine = f"{harness}/"
        return {key.removeprefix(mine): mark["reason"] for key, mark in self.marks().items() if key.startswith(mine)}

    def follow(self, changed: Callable[[], None], stop: StopEvent) -> None:
        """Call `changed` once now and at each mark made or cleared, by whichever process, until `stop`."""
        kept.follow(self._state, f"{_DOWN}.>", changed, stop)

    def failed(self, account: Account, error: str) -> None:
        """Mark `account` down for `error`, logged whole. One already down keeps its mark: an outage is logged once,
        whichever call finds it again."""
        news = False

        def mark(held: dict[str, Any] | None) -> dict[str, Any]:
            nonlocal news
            news = held is None
            return held or {"reason": error.strip().partition("\n")[0][:_REASON_LIMIT], "since": self._now()}

        try:
            kept.swap_entry(self._state, _DOWN, f"{account.harness}/{account.name}", mark)
        except Unavailable:  # the caller is owed the route's own error
            logger.warning("cannot mark %s account %s down", account.harness, account.name, exc_info=True)
            return
        if news:
            whole = " ".join(error.split())
            logger.warning("%s account %s is down: %s", account.harness, account.name, whole)

    def answered(self, account: Account) -> None:
        try:
            kept.keep_entry(self._state, _DOWN, f"{account.harness}/{account.name}", None)
        except Unavailable:  # a raise would report a session this call started as unstarted, and start another
            logger.warning("cannot mark %s account %s up", account.harness, account.name, exc_info=True)


class _WatchedRoute:
    """A route that marks its account by how each call on it goes."""

    def __init__(self, account: Account, route: Multiplexer, states: AccountStates) -> None:
        self._account = account
        self.route = route
        self._states = states
        self.takes_input = route.takes_input
        self.exports = route.exports

    def reached(self, address: str) -> str:
        return self.route.reached(address)

    def start(self, name: str, command: Sequence[str], cwd: PurePosixPath) -> None:
        self._call(lambda: self.route.start(name, command, cwd))

    def running(self, name: str) -> bool:
        return self._call(lambda: self.route.running(name))

    def close(self, name: str) -> None:
        self._call(lambda: self.route.close(name))

    def run(
        self, command: Sequence[str], cwd: PurePosixPath, stdin: str | None = None, timeout: float | None = None
    ) -> Completed:
        return self._call(lambda: self.route.run(command, cwd, stdin, timeout))

    def _call[T](self, call: Callable[[], T]) -> T:
        try:
            result = call()
        except MultiplexerError as error:
            try:  # a route that still answers refused this one call, which says nothing against the account
                self.route.running(_PROBE)
            except MultiplexerError:
                self._states.failed(self._account, str(error))
            else:
                self._states.answered(self._account)
            raise
        self._states.answered(self._account)
        return result


@cache
def _ssh(
    harness: str,
    host: str,
    user: str,
    port: int | None,
    key: str,
    env: tuple[tuple[str, str], ...],
    way_back: tuple[tuple[str, str], ...],
) -> Multiplexer:
    """One per machine a process reaches, so each keeps one connection."""
    keyed = Path(key) if key else None
    return SshMultiplexer(
        host, user=user, port=port, key=keyed, harness=harness, env=dict(env), way_back=dict(way_back)
    )


def _adapter(account: Account, way_back: Mapping[str, str], exported: Mapping[str, str]) -> Multiplexer:
    if account.adapter == "herdr":
        return HerdrMultiplexer(Path(account.socket_path))
    env = tuple(sorted({**exported, **account.env}.items()))
    where = (account.ssh_host, account.ssh_user, account.ssh_port, account.ssh_key)
    return _ssh(account.harness, *where, env, tuple(way_back.items()))


def watched(
    accounts: Sequence[Account], adapters: Mapping[tuple[str, str], Multiplexer], states: AccountStates
) -> dict[tuple[str, str], Multiplexer]:
    """`adapters`, by `(harness, name)`, each marking its account by how its calls go."""
    return {
        (a.harness, a.name): _WatchedRoute(a, adapters[a.harness, a.name], states)
        for a in accounts
        if (a.harness, a.name) in adapters
    }


def account_routes(
    accounts: Sequence[Account],
    terminal_written: bool,
    states: AccountStates,
    way_back: Mapping[str, str],
    exported: Mapping[str, str],
) -> AccountRoutes:
    """Each account's multiplexer adapter, as settings name it: the one every call to its machine goes through.

    An SSH account's machine reaches `way_back`, StarPulse's addresses, and its sessions are given `exported` too.
    """
    adapters = {(a.harness, a.name): _adapter(a, way_back, exported) for a in accounts if a.adapter}
    return AccountRoutes(watched(accounts, adapters, states), terminal_written)


def _reach(account: Account) -> str:
    if account.adapter == "herdr":
        return account.socket_path
    host = f"{account.ssh_user}@{account.ssh_host}" if account.ssh_user else account.ssh_host
    return f"{host}:{account.ssh_port}" if account.ssh_port else host


class Accounts:
    """The accounts in settings, each with its state, and its route where an adapter reaches it."""

    def __init__(
        self,
        accounts: Sequence[Account],
        states: AccountStates,
        routes: AccountRoutes,
        abilities: Mapping[str, Sequence[str]],
        live: Callable[[str], Mapping[str, str]],
        usage: Callable[[], Mapping[str, Windows]] = dict,
    ) -> None:
        """`routes` is `account_routes`'s, `abilities` each harness's, `live` each task holding a session of the
        harness named to the account it runs on, and `usage` each usage meter's last posted windows."""
        self._accounts = accounts
        self._usage = usage
        self._states = states
        self._routes = routes.adapters
        self._abilities = abilities
        self._live = live

    def names(self) -> list[str]:
        return [account.name for account in self._accounts]

    def meters(self, name: str) -> set[str]:
        return {account.meter for account in self._accounts if account.name == name}

    def records(self) -> list[dict[str, Any]]:
        """Each account as `AccountV1` takes it, in the order settings list them."""
        marks, posted = self._states.marks(), self._usage()
        live = {harness: list(self._live(harness).values()) for harness in {a.harness for a in self._accounts}}
        return [
            self._record(a, marks.get(f"{a.harness}/{a.name}"), live[a.harness], posted.get(a.meter, {}))
            for a in self._accounts
        ]

    def follow(self, changed: Callable[[], None], stop: StopEvent) -> None:
        """Call `changed` once now and each time an account goes down or comes back, until `stop`."""
        self._states.follow(changed, stop)

    def reconnect(self, name: str) -> dict[str, Any] | None:
        """Try the route of the account named `name` now and answer it as it then is; None when settings name no such
        account. A name two harnesses share tries both and answers the first listed. One no adapter reaches has no
        route left to fail, so its mark is cleared."""
        for account in (a for a in self._accounts if a.name == name):
            if route := self._routes.get((account.harness, account.name)):
                with suppress(MultiplexerError):  # the failure is the account's state, which is answered
                    route.running(_PROBE)
            else:
                self._states.answered(account)
        return next((r for r in self.records() if r["name"] == name), None)

    def _record(
        self, account: Account, mark: Mapping[str, Any] | None, live: Sequence[str], posted: Windows
    ) -> dict[str, Any]:
        record: dict[str, Any] = {
            "name": account.name,
            "harness": account.harness,
            "liveSessions": live.count(account.name),
            "state": AccountState.DOWN if mark else AccountState.UP,
        }
        optional = {
            "adapter": account.adapter,
            "reach": _reach(account) if account.adapter else None,
            "usageMeter": account.usage_meter,
            "sessionLimit": account.session_limit,
            "downReason": mark and mark["reason"],
            "downSince": mark and datetime.fromtimestamp(mark["since"], UTC),
            "usage": claude_code_usage.unreset(posted, time.time()),
            "abilities": list(self._abilities.get(account.harness, ())),
        }
        return record | {field: value for field, value in optional.items() if value}
