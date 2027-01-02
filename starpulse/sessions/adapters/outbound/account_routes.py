"""Which multiplexer adapter an account's sessions go through, and whether that route answers.

Every call to a session's machine goes through the adapter of the account its row names, or, for a session with no such
row, of the one Claude Code account that sets the settings folder the session says it runs under. A session neither names
is refused, and nothing runs in its place on StarPulse's own machine.

A session StarPulse opens through an adapter records it on its row as `<adapter>:<name>`, and only such a session is asked
of the adapter whether it runs: one a person opened is judged by its harness.

A failed call on a route that no longer answers marks its account down, with the reason, until a call on it is good
again. Nothing retries it on a timer: the next call, or a person's Reconnect, finds it back. The mark is kept in the
`state` bucket, so every process reads what any one of them found.
"""

import logging
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import cache, partial
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import Engine

from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.contracts.values.store_values import AccountState
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions import reopened, switched
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.store.workspaces import WorkspaceRecords
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.sessions import hook_rules
from starpulse.sessions.adapters.outbound import held_lines
from starpulse.sessions.adapters.outbound.multiplexer_herdr import HerdrMultiplexer
from starpulse.sessions.adapters.outbound.multiplexer_ssh import SshMultiplexer
from starpulse.sessions.ports.harness import Account, SessionHarness, Windows, unreset
from starpulse.sessions.ports.multiplexer import (
    AccountUntold,
    Completed,
    Multiplexer,
    MultiplexerError,
    SessionReach,
    project_on,
)
from starpulse.sessions.workspace import HeldSession

logger = logging.getLogger(__name__)

_DOWN = "accounts.down"
#: The variable of an account's `env` that names its Claude Code settings folder.
_CONFIG_DIR = hook_rules.CONFIG_DIR_VARIABLE
#: A name nothing is started under, so asking whether it runs only tries the route.
_PROBE = "starpulse-route"
_REASON_LIMIT = 160


def session_name(engine: Engine, session: str) -> str:
    """The name `session`'s process is opened and closed under on its account's machine: the one its
    row recorded when an adapter opened it, else its task's."""
    if row := session_tasks.opened_by(engine, session):
        return row[2].partition(":")[2]
    return f"starpulse-{session_tasks.task_of(engine, session) or session[:8]}"


def held_by(engine: Engine, session: str, cwd: PurePosixPath | str, route: Multiplexer) -> dict[str, str]:
    """`hook_rules.held` for reopening `session` in `cwd` on `route`'s machine: its row's task, and the task's made
    worktree, else `cwd`. A harness's own worktree is made from the project, so a `cwd` that is the project folder there
    names none, set empty for the harness's command to fill. Empty for a session no row names."""
    if not (task := session_tasks.task_of(engine, session)):
        return {}
    made = WorkspaceRecords(engine).read(task)
    if not made or made["removedOn"] is not None:
        return hook_rules.held(task, str(cwd))
    if made["kind"] != "harness":
        return hook_rules.held(task, made["folder"])
    if PurePosixPath(cwd) != PurePosixPath(project_on(route, Path(made["folder"]))):
        return hook_rules.held(task, str(cwd))
    # set, as one left out is inherited from the multiplexer's environment
    return {**hook_rules.held(task, ""), hook_rules.TOOL_HEADERS[hook_rules.WORKTREE_HEADER]: ""}


def signed_in(accounts: Sequence[Account], config_dir: str | None) -> Account:
    """The Claude Code account whose sessions run under the settings folder `config_dir`, empty for the harness's default,
    None for a session that did not say; `AccountUntold` when that and settings do not tell which it is."""
    if config_dir is None:
        raise AccountUntold(
            "the session does not say which Claude Code settings folder it runs under, so its account is not known: "
            f"send {hook_rules.CONFIG_DIR_HEADER}, empty for the default folder"
        )
    asked = PurePosixPath(config_dir) if config_dir else None
    mine = (account for account in accounts if account.harness == CLAUDE_CODE)
    found = [a for a in mine if (PurePosixPath(a.env[_CONFIG_DIR]) if a.env.get(_CONFIG_DIR) else None) == asked]
    if len(found) == 1:
        return found[0]
    names = f"sets {_CONFIG_DIR} to {config_dir}" if config_dir else f"leaves {_CONFIG_DIR} unset"
    if not found:
        raise AccountUntold(f"no {CLAUDE_CODE} account under [[accounts]] {names}, as the session does")
    several = ", ".join(account.name for account in found)
    raise AccountUntold(f"more than one account {names}, so the session's is not known: {several}")


def told(accounts: Sequence[Account], config_dir: str | None) -> Account | None:
    """The account `signed_in` tells; None when it tells none."""
    with suppress(MultiplexerError):
        return signed_in(accounts, config_dir)
    return None


def _key(harness: str, row: Any, accounts: Sequence[Account], config_dir: Callable[[], str | None]) -> tuple[str, str]:
    """The `(harness, name)` of the account `row`, a session of `harness`, names, else for a Claude Code one of that
    `told` by `config_dir`; the name is empty for neither."""
    name = row.account or ""
    if not name and harness == CLAUDE_CODE and (account := told(accounts, config_dir())):
        name = account.name
    return harness, name


@dataclass(frozen=True)
class Holding:
    """A session on an account an adapter reaches: its harness, every id it has had, oldest first, that adapter, and the
    name it runs under there, empty for one StarPulse did not open."""

    harness: str
    ids: tuple[str, ...]
    ended: bool
    route: Multiplexer
    name: str


@dataclass(frozen=True)
class AccountRoutes:
    """The adapter of each account that names one, keyed by its harness and name; an account that names none launches
    nothing."""

    adapters: Mapping[tuple[str, str], Multiplexer] = field(default_factory=dict)

    def of(self, account: Account | None) -> Multiplexer | None:
        return self.adapters.get((account.harness, account.name)) if account else None

    def reached(self, account: Account | None, server: str) -> str:
        """The address a session on `account` reaches StarPulse at: the one the account names, else `server` as its
        adapter's machine reaches it."""
        route = self.of(account)
        named = account.starpulse_url if account else ""
        return (named or (route.reached(server) if route else server)).rstrip("/")

    def task_routes(
        self,
        engine: Engine,
        accounts: Sequence[Account],
        harness: str,
        task: str,
        config_dir_of: Callable[[str], str | None],
    ) -> tuple[list[Multiplexer], list[str]]:
        """The adapter of each account a `harness` session of `task` ran on, told as `holding` tells it, and each such
        session not ended whose account no adapter reaches."""
        routes: dict[Multiplexer, None] = {}
        unreached = []
        for row in session_tasks.listed(engine, task):
            if row.harness != harness:
                continue
            if route := self.adapters.get(_key(harness, row, accounts, partial(config_dir_of, row.runs))):
                routes[route] = None
            elif row.ended_on is None:
                unreached.append(row.runs)
        return list(routes), unreached

    def env(self, account: Account | None) -> Mapping[str, str]:
        """The variables a session on `account` is opened with: its own, less those its way back gives, unless the
        account names its own address."""
        if not account:
            return {}
        route = self.of(account)
        if not route or account.starpulse_url:
            return account.env
        return {name: value for name, value in account.env.items() if name not in route.exports}

    def reaching(
        self, engine: Engine, accounts: Sequence[Account], session: str, config_dir: str | None
    ) -> tuple[Account, Multiplexer]:
        """The account of `session` and its adapter: the one its row names, else the one `signed_in` tells by
        `config_dir`; `MultiplexerError` when neither is known or it names no adapter."""
        found = session_tasks.session_row(engine, session) if session else None
        return self._account_route(accounts, found, config_dir)

    def reached_among(
        self, engine: Engine, accounts: Sequence[Account], sessions: Collection[tuple[str, str | None]]
    ) -> set[tuple[str, str | None]]:
        """Those of `sessions`, each paired with its settings folder, that `reaching` finds a way to, their rows read
        once."""
        rows, reached = session_tasks.session_rows(engine, {session for session, _ in sessions}), set()
        for session, config_dir in sessions:
            with suppress(MultiplexerError):
                self._account_route(accounts, rows.get(session), config_dir)
                reached.add((session, config_dir))
        return reached

    def _account_route(
        self, accounts: Sequence[Account], found: tuple[str, Any] | None, config_dir: str | None
    ) -> tuple[Account, Multiplexer]:
        harness, row = found or ("", None)
        if row and row.account:
            named = (a for a in accounts if (a.harness, a.name) == (harness, row.account))
            if (account := next(named, None)) is None:
                raise MultiplexerError(
                    f"the session runs on the {harness} account {row.account}, which is not in settings"
                )
        elif harness in ("", CLAUDE_CODE):
            account = signed_in(accounts, config_dir)
        else:
            raise AccountUntold(f"the {harness} session names no account, so the machine it runs on is not known")
        if (route := self.of(account)) is None:
            raise MultiplexerError(f"the {account.harness} account {account.name} names no multiplexer adapter")
        return account, route

    def held(
        self,
        engine: Engine,
        task: str,
        accounts: Sequence[Account],
        harnesses: Mapping[str, SessionHarness],
        config_dir_of: Callable[[str], str | None],
    ) -> list[HeldSession]:
        """`task`'s sessions as its workspace reaches them, oldest first, each through the adapter of its account, told
        as `holding` tells it, None where no adapter reaches it. Once StarPulse opened one, a session a person opened whose account names an adapter is
        left out. A harness's remove runs with its session's account variables."""
        rows = session_tasks.listed(engine, task)
        of = {(account.harness, account.name): account for account in accounts}
        launched = any(row.terminal and (row.harness, row.account) in self.adapters for row in rows)
        held = []
        for row in rows:
            key = _key(row.harness, row, accounts, partial(config_dir_of, row.runs))
            route = self.adapters.get(key)
            if launched and route and not row.terminal:
                continue
            harness, account = harnesses.get(row.harness), of.get(key)
            remove = harness.worktree_remove(row.runs) if harness else []
            if remove and (env := self.env(account)):
                remove = ["env", *(f"{name}={value}" for name, value in env.items()), *remove]
            held.append(HeldSession(route, tuple(remove), key if route else None))
        return held

    def hand_line(self, folder: Path, session: str, socket: str, token: str, queue: Callable[[str, str], bool]) -> bool:
        """Write the first line `folder` holds for `session` into the inbox it registered, else give it to `queue`."""
        return held_lines.hand(folder, self.adapters, session, socket, token, queue)

    def machine_of(
        self,
        engine: Engine,
        session: str,
        accounts: Sequence[Account],
        config_dir: str | None = None,
        harness: str | Collection[str] = CLAUDE_CODE,
    ) -> tuple[Account, Multiplexer] | None:
        """The account of `harness`, or of one of them, that `session` runs on and its adapter, told as `reaching` tells them, however the
        session was opened; None when neither is known or the account names no adapter."""
        if not self.adapters:
            return None
        with suppress(MultiplexerError):
            account, route = self.reaching(engine, accounts, session, config_dir)
            if account.harness in ((harness,) if isinstance(harness, str) else harness):
                return account, route
        return None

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

    def sessions(
        self,
        engine: Engine,
        harness: str,
        accounts: Sequence[Account],
        *,
        starts: bool,
        state: Bucket | None = None,
        usable: Callable[[Account, str], bool] | None = None,
    ) -> SessionReach:
        """What reaches each session of `harness` on its account's machine, as `reaching` tells it, which starts one on the
        account its row records only where `starts`. A reopen is held in `state`, for the watch of the session's end."""
        mine = [account for account in accounts if account.harness == harness]
        named = {account.name: account for account in mine}

        def of(session: str, config_dir: str | None) -> Multiplexer:
            return self.reaching(engine, mine, session, config_dir)[1]

        def among(sessions: Collection[tuple[str, str | None]]) -> set[tuple[str, str | None]]:
            return self.reached_among(engine, mine, sessions)

        def machine(session: str, config_dir: str | None) -> tuple[Account, Multiplexer] | None:
            return self.machine_of(engine, session, mine, config_dir, harness)

        def starting(session: str) -> tuple[Account, Multiplexer] | None:
            account = named.get(session_tasks.account_of(engine, harness, session))
            route = self.of(account) if starts else None
            return (account, route) if account and route else None

        def start(session: str, command: Sequence[str], cwd: PurePosixPath) -> bool:
            if not (found := starting(session)):
                return False
            account, route = found
            env = {**self.env(account), **held_by(engine, session, cwd, route)}
            opening = hook_rules.issued(account.harness, session, command, env)
            route.start(session_name(engine, session), opening, cwd)
            return True

        def close(session: str) -> None:
            if found := starting(session):
                found[1].close(session_name(engine, session))

        def has_usage(session: str) -> bool:
            found = starting(session) if usable else None
            return not (usable and found) or usable(found[0], session)

        reach = SessionReach(of, machine, partial(self.running, engine), start, close, usable=has_usage, among=among)
        return reach if state is None else replace(reach, reopening=partial(reopened.reopening, state))

    def holding(
        self, engine: Engine, accounts: Sequence[Account], session: str, config_dir_of: Callable[[str], str | None]
    ) -> Holding | None:
        """The session `session` names, under any of its ids, when an adapter reaches its account: the one its row
        names, else the one it registered from by `config_dir_of`; None otherwise."""
        if not self.adapters or not (found := session_tasks.session_row(engine, session)):
            return None
        harness, row = found
        if not (adapter := self.adapters.get(_key(harness, row, accounts, partial(config_dir_of, session)))):
            return None
        ids = (row.session, *(row.harness_ids or ()))
        return Holding(harness, ids, row.ended_on is not None, adapter, (row.terminal or "").partition(":")[2])

    def opened(self, engine: Engine, session: str) -> Holding | None:
        """The session `session` names, under any of its ids, when StarPulse opened it through an adapter."""
        found = self.holding(engine, (), session, lambda _session: None)
        return found if found and found.name else None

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

    def ender(self, engine: Engine) -> Callable[[str, str], bool] | None:
        """What ends the sessions of a task the scheduler found gone, mid-turn or not: each adapter one was opened through
        closes it; None with no adapter."""
        if not self.adapters:
            return None
        return lambda task, lane="": self._close(engine, task)

    def _close(self, engine: Engine, task: str) -> bool:
        rows = [row for row in session_tasks.listed(engine, task) if row.terminal]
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
        self.project_dir = account.project_dir

    def reached(self, address: str) -> str:
        return self.route.reached(address)

    def start(self, name: str, command: Sequence[str], cwd: PurePosixPath) -> None:
        self._call(lambda: self.route.start(name, command, cwd))

    def running(self, name: str) -> bool:
        return self._call(lambda: self.route.running(name))

    def ended(self, name: str, stop: StopEvent) -> bool:
        # False is no answer of the machine's, so it says nothing of the account
        return self._call(lambda: self.route.ended(name, stop), answered=bool)

    def close(self, name: str) -> None:
        self._call(lambda: self.route.close(name))

    def run(
        self, command: Sequence[str], cwd: PurePosixPath, stdin: str | None = None, timeout: float | None = None
    ) -> Completed:
        return self._call(lambda: self.route.run(command, cwd, stdin, timeout))

    def _call[T](self, call: Callable[[], T], answered: Callable[[T], bool] = lambda _result: True) -> T:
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
        if answered(result):
            self._states.answered(self._account)
        return result


@cache
def _ssh(
    harness: str,
    host: str,
    user: str,
    port: int | None,
    key: str,
    known_hosts: str,
    env: tuple[tuple[str, str], ...],
    way_back: tuple[tuple[str, str], ...],
) -> Multiplexer:
    """One per machine a process reaches, so each keeps one connection."""
    keyed = Path(key) if key else None
    return SshMultiplexer(
        host,
        user=user,
        port=port,
        key=keyed,
        known_hosts=Path(known_hosts) if known_hosts else None,
        harness=harness,
        env=dict(env),
        way_back=dict(way_back),
    )


def _adapter(account: Account, way_back: Mapping[str, str], exported: Mapping[str, str]) -> Multiplexer:
    if account.adapter == "herdr":
        return HerdrMultiplexer(Path(account.socket_path))
    env = tuple(sorted({**exported, **account.env}.items()))
    where = (account.ssh_host, account.ssh_user, account.ssh_port, account.ssh_key, account.known_hosts)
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
    states: AccountStates,
    way_back: Mapping[str, str],
    exported: Mapping[str, str],
) -> AccountRoutes:
    """Each account's multiplexer adapter, as settings name it: the one every call to its machine goes through.

    An SSH account's machine reaches `way_back`, StarPulse's addresses, and its sessions are given `exported` too.
    """
    adapters = {(a.harness, a.name): _adapter(a, way_back, exported) for a in accounts if a.adapter}
    return AccountRoutes(watched(accounts, adapters, states))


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
        *,
        ids: Callable[[], Mapping[tuple[str, str], str]],
    ) -> None:
        """`routes` is `account_routes`'s, `abilities` each harness's, `live` each task holding a session of the
        harness named to the account it runs on, `usage` each usage meter's last posted windows, and `ids` the id of
        each account's row, by its harness and name."""
        self._accounts = accounts
        self._ids = ids
        self._usage = usage
        self._states = states
        self._routes = routes.adapters
        self._abilities = abilities
        self._live = live

    def names(self) -> list[str]:
        return [account.name for account in self._accounts]

    def meters(self, name: str) -> dict[str, str]:
        return {account.meter: account.harness for account in self._accounts if account.name == name}

    def records(self) -> list[dict[str, Any]]:
        """Each account as `AccountV1` takes it, in the order settings list them."""
        marks, posted = self._states.marks(), self._usage()
        live = {harness: list(self._live(harness).values()) for harness in {a.harness for a in self._accounts}}
        ids = self._ids()
        return [
            {"id": ids[a.harness, a.name]}
            | self._record(a, marks.get(f"{a.harness}/{a.name}"), live[a.harness], posted.get(a.meter, {}))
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
            "usage": unreset(posted, time.time()),
            "abilities": list(self._abilities.get(account.harness, ())),
        }
        return record | {field: value for field, value in optional.items() if value}
