"""The built-in session starter: what Sessions starts a task's session with.

It opens the launch command of the harness a start names, else of the configured one, through the multiplexer adapter of
one of that harness's accounts, as a session named for the task, in the config's directory. A harness none of whose
accounts names an adapter refuses every such start. A start that names no model uses the harness's default.
"""

import logging
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from functools import cache, partial
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, NamedTuple

from sqlalchemy import Engine, select

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.contracts.sessions.account_pick import AccountChoice, AccountRule, Kept
from starpulse.contracts.sessions.harness import holder_id
from starpulse.contracts.values.store_values import Ability
from starpulse.event_log.asks import start_requests
from starpulse.event_log.log import events
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.sessions import typed_prompts
from starpulse.event_log.store.workspaces import WorkspaceRecords
from starpulse.harness.model.harness import HARNESS
from starpulse.harness.model.harnesses import Harnesses, concrete
from starpulse.sessions import hook_rules
from starpulse.sessions.account_pick import own_choice, pick_account, resume_takes_full
from starpulse.sessions.adapters.outbound import held_lines
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes
from starpulse.sessions.adapters.outbound.restarts import account_reopen
from starpulse.sessions.ports.harness import Account, SessionHarness, Windows
from starpulse.sessions.ports.multiplexer import FolderGone, Multiplexer, MultiplexerError, called_for, project_on
from starpulse.sessions.ports.notify import Registration
from starpulse.sessions.profile import Default, Launch, differs, launch_of, mapped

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
    """The account's adapter opened no earlier conversation, so the task still has no session."""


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
    model: str | None,
    sessions: Mapping[str, int],
) -> Account:
    named = [account for account in accounts if account.harness == adapter.name]
    mine = [account for account in named if routes.of(account)]
    if not mine:
        raise StartFailedError(f"no {adapter.name} account names a multiplexer adapter, so none starts a session")
    unreached = down(adapter.name)
    capped = {
        a.name: a.session_limit
        for a in mine
        if a.name not in unreached and a.session_limit and sessions.get(a.name, 0) >= a.session_limit
    }
    stopped = held(adapter.name)
    chosen = choice()
    account_usage = partial(adapter.account_usage, usage=usage(), model=model)
    spent = {
        a.name: f"has its {each.pool} pool full until {datetime.fromtimestamp(each.resets, UTC):%Y-%m-%d %H:%M} UTC"
        for a in mine
        if (each := account_usage(a)).pool
    }
    free = pick_account(mine, {*stopped, *capped, *unreached, *spent}, account_usage, chosen, allow_full())
    if free is None:
        # a switch to any other account, with one reached but full, says so in the route's own words
        if any_other and chosen.rule is not AccountRule.MANUAL_TARGET and {a.name for a in mine} - unreached.keys():
            raise StartFailedError("no other account has room")
        raise StartFailedError(_refusal(adapter.name, named, mine, capped, spent, unreached, sessions, chosen))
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
    spent: Mapping[str, str],
    unreached: Mapping[str, str],
    sessions: Mapping[str, int],
    choice: AccountChoice,
) -> str:
    """Why no account takes a start. `no <harness> account has room` marks a start that waits for room."""
    why = {name: f"is full, {sessions[name]} of its {limit} sessions are live" for name, limit in capped.items()}
    why |= spent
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
    pick: Callable[[Mapping[str, int]], Account],
    running: Callable[[str], Mapping[str, str]],
) -> Account:
    """The account of `harness` `pick` takes for `task`, counted against it until `_OPENING` drops the task. The
    task's own session is not counted, as this start takes its place."""
    with _PLACING:
        opening = {each: name for each, (on, name) in _OPENING.items() if on == harness}
        live = {**running(harness), **opening}
        live.pop(task, None)
        account = pick(Counter(live.values()))
        _OPENING[task] = (harness, account.name)
    return account


class _Opening(NamedTuple):
    #: The `--model` and `--effort` the session is started with; None passes neither.
    agent: tuple[str, str | None] | None
    #: The pair its start records: the one it follows or begins on, before a change asked for.
    pair: tuple[str | None, str | None]
    #: Why it starts, None when nothing names a reason.
    reason: str | None
    #: The model, effort and reason of a change asked for, recorded once it runs.
    asked: tuple[str, str | None, str] | None


def account_starter(
    cwd: Path,
    adapter: SessionHarness,
    harnesses: Harnesses | None = None,
    *,
    lines: Path,
    accounts: Sequence[Account] = (),
    woken: Callable[[str], str | None] | None = None,
    used: Callable[[str], object] = lambda task: None,
    holder: Callable[[str], str] = lambda task: "",
    asks: Callable[[str], start_requests.Profile | None] = lambda task: None,
    asked_done: Callable[[str], object] = lambda task: None,
    held: Callable[[str], Collection[str]] = lambda harness: (),
    allow_full: Callable[[], bool] = lambda: False,
    log: EventLog | None = None,
    rules: Rules | None = None,
    running: Callable[[str], Mapping[str, str]] = lambda harness: {},
    server: str = SERVED,
    routes: AccountRoutes = AccountRoutes(),  # noqa: B008 - frozen, and empty
    down: Callable[[str], Mapping[str, str]] = lambda harness: {},
    usage: Callable[[], Mapping[str, Windows]] = dict,
    choice: Callable[[], AccountChoice] = AccountChoice,
    took: Callable[[str], None] = lambda account: None,
    others: Mapping[str, SessionHarness] = MappingProxyType({}),
    defaults: Callable[[str], Default] = lambda task: Default(),
    keeps: Callable[[str], Kept | None] = lambda task: None,
    finished: Callable[[str], bool] = lambda task: False,
    brief: Callable[[str], str] = lambda task: "",
) -> Callable[..., str]:
    """Start a task's session through its account's multiplexer adapter, in the workspace a rule made for it else the
    account's project folder (`cwd` where it names none), and answer the new session's id. The session's row in `log`'s store names its task from the start. A start this config
    can make is opened through `rules`, which records the launch's facts and opens it only as the policy's rules on them
    say. Its first message is held in `lines` until it registers its inbox, where the harness takes one there.
    A new session's message ends with what `brief` says of the task, whole or, past the harness's
    `start_message_limit`, not at all; a reopened conversation holds it already.

    A start that names a `harness` other than `adapter`'s runs on the adapter `others` holds for it.
    Of the `accounts` of the harness it runs on that `routes` maps to an adapter, the session runs on the one
    `pick_account` takes by `choice` and each
    meter's `usage`, never one `held` names, and its row names it, else `StartFailedError`; round robin's pick is kept by
    `took`. An account `down` names, as its route does not answer, takes no start at all. An account with a
    `session_limit` takes no start while `running` of its harness, each task holding a session slot to its account, names it that many
    times, whatever `allow_full` says. An account whose pool the start's model draws on is full takes none, whatever
    `allow_full` says.
    The session reaches StarPulse at its account's `starpulse_url`, else at `server` as its account's machine does.
    A harness with no account that names an adapter, a session the harness cannot make, or an adapter that cannot start
    it, raises `StartFailedError` naming the cause, as does a `harness` with no adapter of its own. What a start raises
    carries the harness it was on as `on_harness`.
    `allow_full` lets a task with no session take a full account; one that has had a session takes one only as `choice`'s
    manual target.
    A start with `leaving` moves the task off that account: it takes another, `to` when that names one, under a terminal
    name of its own, and its row's reason is `switch`. One `beside` a session still open takes that name and reason too,
    on whichever account the pick chooses.
    Any other start of a task `keeps` on an account of the same harness takes that account alone, and raises while it
    waits for usage.
    `closing` closes the stopped session this one replaces, whose terminal holds the task's name: it is called once an
    account has room, just before the new one opens.
    `reopen` names an ended session of the task, under any of its ids: its conversation is reopened on the account its
    row records, and its row's id answered, while that account may be taken and the harness can still resume it; else a new
    session starts, on the account `choice` picks as for any other. `answer` is submitted to the reopened one as its user's prompt, and is a new one's `text`.
    A `quiet` start gives the session nothing to read, neither a prompt nor a line, whether it reopens a conversation or
    starts a new one.
    A task `finished` names gets no session and raises, asked before its workspace is made and again just before its
    session opens, as a task can finish while its start is on the way.
    `mode`, which `POST /api/v1/tasks/{id}:start` may name, is ignored. `verb` is the prompt's verb (`Start`,
    `Resume`, or a policy's), and `text` what the session is told after it, in the same line. `model` and `effort` pass
    `--model` and `--effort` as `harnesses` maps them; a start that names no model takes the pair of the session it
    replaces (one `leaving` an account, `beside` or reopening a session, closing one, taking a task a session holds by
    `holder`, woken to resume one, or following one still open), else the pair `defaults` answers for the task
    (`sessions.profile`). The scheduler's pick and a policy's launch replace none by what woke them. A pair `harnesses`
    does not offer passes neither. The row holds the pair from the start, and its reason is `reason`, else `switch`,
    else what woke the task, else what chose the pair; a reopened row has it appended to its history.
    `woken` answers what woke the task and `used` drops it, once the session's row holds it. A change of pair `asks`
    holds for the task runs on a start that follows a session and names no pair of its own, and is recorded after it;
    `asked_done` drops it once a session of the task has started.
    """

    def folder(task: str, route: Multiplexer) -> tuple[Path, str]:
        """The folder `task`'s session opens in on `route`'s machine, its workspace unless it has none or it was removed,
        else the project's; and the worktree its harness is to make there, "" for none."""
        project = project_on(route, cwd)
        if log is None:
            return project, ""
        with log.engine.connect() as db:
            uuid = db.execute(select(task_uuid.of(task))).scalar_one()
        made = WorkspaceRecords(log.engine).read(uuid)
        if not made or made["removedOn"] is not None:
            return project, ""
        # a harness makes its worktree in the project, which each account's machine has at its own path
        return (project, task) if made["kind"] == "harness" else (Path(made["folder"]), "")

    def refuse_finished(task: str) -> None:
        if finished(task):
            raise StartFailedError(start_requests.finished_refusal(task))

    def runner(account: Account) -> Callable[..., Any]:
        """What runs a harness's own command on `account`'s machine, in its environment."""
        return run_through(routes.adapters[account.harness, account.name], account.env)

    def ended(
        chosen: SessionHarness, task: str, session: str
    ) -> tuple[list[Account], session_tasks.Listed, Path] | None:
        """The account of `task`'s ended `session`, its row and where its conversation began; None when it cannot be
        reopened, as when `chosen` did not run it. An account that is down is not asked."""
        if log is None:
            return None
        rows = (row for row in session_tasks.listed(log.engine, task) if row.harness == chosen.name)
        if (row := next((row for row in rows if session in (row.session, row.runs)), None)) is None:
            return None
        own = [each for each in accounts if (each.harness, each.name) == (chosen.name, row.account)]
        # its row's terminal is what says whether it runs, so one with none is not reopened
        if not own or not row.terminal or not routes.of(account := own[0]) or account.name in down(chosen.name):
            return None
        try:
            found = chosen.conversation(
                row.runs, runner(account), folder(task, routes.adapters[account.harness, account.name])[0]
            )
        except (MultiplexerError, OSError, subprocess.SubprocessError) as error:
            logger.warning("cannot tell whether session %s can be reopened: %s", row.runs, error)
            return None
        return (own, row, found) if found else None

    def reopened(
        chosen: SessionHarness,
        engine: Engine,
        kept: Path,
        task: str,
        row: session_tasks.Listed,
        began_in: Path,
        opening: _Opening,
        line: str,
        typed: bool,
    ) -> str:
        """The id of `row`, whose conversation was reopened with `line` and so holds `task` again."""
        reopen = account_reopen(
            chosen, engine, accounts, server, kept, routes, typed=typed, agent=lambda session: opening.agent
        )
        at = time.time()  # a report of the reopened process is newer than its start's record
        try:
            opened = reopen(Registration(row.runs, "", "", str(began_in)), line)
        except FolderGone as gone:  # removed since its folder was read
            raise _ReopenRefusedError(f"session {row.runs}: {gone}") from gone
        if not opened:
            raise _ReopenRefusedError(f"the account's adapter did not reopen session {row.runs}")
        try:
            session_tasks.taken(engine, task, row.session)  # a row its task had let go of is its live one again
            # its row is there already, so what this start says of it is appended
            if opening.reason or differs(opening.pair, (row.model, row.effort)):
                reason = opening.reason or "claim"
                session_tasks.change_profile(engine, chosen.name, row.session, *opening.pair, reason, at, started=True)
            settle(engine, chosen.name, task, row.session, opening)
        except Exception:
            # the session runs: a raise would report it unstarted and start another
            logger.warning("cannot record that %s runs %s", row.session, task, exc_info=True)
        return row.session

    def settle(engine: Engine, harness: str, task: str, session: str, opening: _Opening) -> None:
        """Record the change of pair asked for on `session`, which now runs `task`, and drop what its start used."""
        if opening.asked:
            session_tasks.change_profile(engine, harness, session, *opening.asked, asked=True)
        used(task)
        asked_done(task)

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
        beside: bool = False,
        reason: str | None = None,
    ) -> str:
        _ = mode
        if quiet:  # it waits for an answer still to come: nothing it is handed may set it working
            text = answer = None
        chosen = adapter if harness in (None, adapter.name) else others.get(harness)
        if chosen is None:
            raise StartFailedError(f"the built-in starter has no adapter for {harness}")
        if Ability.LAUNCH not in chosen.abilities:
            raise StartFailedError(f"{chosen.name} cannot start a session: it has no launch ability")
        # read and left kept: a start that fails, or whose session's row is not written, leaves it for the next to read
        cause = woken(task) if woken else None
        previous = session_tasks.last_ran(log.engine, task) if log else None
        follows = (
            leaving is not None
            or beside
            or reopen is not None
            or closing is not None
            or cause not in (None, "autopilot", "policy")
            or holder_id(holder(task)) is not None
            or (previous is not None and previous.live)
        )
        default = defaults(task)
        launch = launch_of(harnesses, chosen.name, (model, effort), previous if follows else None, default)
        ask = asks(task) if follows and not (model or effort) else None
        switched = "switch" if leaving is not None or beside else None

        def opening(launched: Launch) -> _Opening:
            why = reason or switched or (cause if cause != "autopilot" else None) or launched.reason or cause
            if ask and (wanted := mapped(harnesses, chosen.name, ask.harness, ask.model, ask.effort)):
                return _Opening(wanted, launched.pair, why, (*concrete(*wanted), ask.reason))
            return _Opening(launched.agent, launched.pair, why, None)

        pool = accounts
        if leaving is not None:  # a switch: another account than the task's session is on, and `to` when it names one
            if to == leaving:
                raise StartFailedError(f"{task} already runs on the {to} account")
            pool = [a for a in accounts if a.name != leaving and to in (None, a.name)]
            if not any(a.harness == chosen.name for a in pool):
                raise StartFailedError("no other account has room")
        by = choice
        held_to = keeps(task) if leaving is None else None
        if held_to and held_to.harness == chosen.name:
            if held_to.waits:
                raise StartFailedError(f"no {chosen.name} account has room: {held_to.waits}")
            # its own account alone, whatever the stored choice names
            pool = [a for a in accounts if (a.harness, a.name) == (chosen.name, held_to.account)]
            by = partial(own_choice, choice(), held_to.account)
        counted = running if any(a.session_limit for a in pool) else lambda harness: {}
        any_other = leaving is not None and to is None
        # read only when an account is picked, so a start refused before that asks the history store for nothing
        resumed = cache(lambda: reopen is not None or bool(log and session_tasks.listed(log.engine, task)))

        def claim(among: Sequence[Account], by: Callable[[], AccountChoice], runs: _Opening) -> Account:
            model_id = runs.agent[0] if runs.agent else None

            def full() -> bool:
                return resume_takes_full(by(), allow_full()) if resumed() else allow_full()

            pick = partial(_next_account, chosen, among, held, full, routes, down, usage, by, took, any_other, model_id)
            return _claim_account(task, chosen.name, pick, counted)

        def open_on(account: Account, runs: _Opening, reopens: Reopen | None = None) -> str:
            opened = partial(
                open_session,
                chosen,
                task,
                verb,
                text or "",
                runs,
                account,
                beside or leaving is not None,
                closing,
                reopens,
                answer,
                bool(quiet),
            )
            try:
                refuse_finished(task)
                far = (account.harness, account.name)
                return opened() if rules is None else rules(task, opened, routes.adapters[far], far)
            finally:
                _OPENING.pop(task, None)  # its row, written as it opened, names its account from here

        new = opening(launch)
        with called_for(task, "start"):
            if reopen and log and (earlier := ended(chosen, task, reopen)):
                own, row, found = earlier
                # the reopened session is the one it follows, whichever ran last
                ran = session_tasks.Ran(row.harness, row.model, row.effort, False) if row.model else previous
                again = opening(launch_of(harnesses, chosen.name, (model, effort), ran, default))
                reopens = partial(reopened, chosen, log.engine, lines, task, row, found, again)
                try:
                    # no new pick: round robin's turn stays, and a manual target naming another account is not asked
                    account = claim(own, partial(own_choice, choice(), own[0].name), again)
                except StartFailedError as refused:
                    logger.info("%s starts a new session, as its earlier one cannot be reopened: %s", task, refused)
                else:
                    try:
                        return open_on(account, again, reopens)
                    except _ReopenRefusedError as refused:
                        logger.warning("%s starts a new session: %s", task, refused)
            return open_on(claim(pool, by, new), new)

    def open_session(
        chosen: SessionHarness,
        task: str,
        verb: str,
        text: str,
        runs: _Opening,
        account: Account,
        switching: bool,
        closing: Callable[[], None] | None,
        reopens: Reopen | None,
        answer: str | None,
        quiet: bool,
    ) -> str:
        route = routes.adapters[account.harness, account.name]
        opens_in, worktree = folder(task, route)
        name = f"starpulse-{task}"
        if reopens:  # its conversation is the context: with no words it opens with nothing to read
            refuse_finished(task)
            if closing:
                closing()
            return reopens(answer or text, bool(answer))
        said = text.split("\n")
        if said[0] == f"{verb} {task}":  # a new session's launch prompt already opens with this line
            said = said[1:]
        text = "\n".join(filter(None, (answer, "\n".join(said))))
        briefed = "\n".join(filter(None, (text, brief(task))))
        if not quiet and len(f"{verb} {task}\n{briefed}".encode()) <= chosen.start_message_limit:
            text = briefed
        try:
            session = chosen.new_session(runner(account), opens_in)
            if switching:  # the old session may still hold the task's name on the same machine
                name = f"{name}-{session[-8:]}"
            hold = partial(held_lines.hold, lines, chosen.name, account.name, session)
            launch = chosen.launch(
                task, verb, runs.agent, session, routes.reached(account, server), hold, worktree, text, quiet
            )
            typed_prompts.sent(lines, session, "" if quiet else chosen.command_prompt(launch))
            try:
                refuse_finished(task)  # the new session's command can take seconds to make
                if closing:
                    closing()
                works_in = chosen.worktree_folder(opens_in, worktree, runner(account)) if worktree else opens_in
                env = {**routes.env(account), **hook_rules.held(task, str(works_in or ""))}
                route.start(name, hook_rules.issued(chosen.name, session, launch, env), PurePosixPath(opens_in))
            except MultiplexerError, StartFailedError:
                held_lines.drop(lines, session)
                raise
        except MultiplexerError as error:
            raise StartFailedError(f"the {account.adapter} adapter: {error}") from error
        if log is not None:
            # the session holds its task from here: the row is made now, so its own report adds nothing to it and it
            # takes the start's reason and account
            try:
                session_tasks.bind(
                    log.engine,
                    chosen.name,
                    session,
                    task,
                    reason=runs.reason or "claim",
                    account=account.name,
                    terminal=f"{account.adapter}:{name}",
                    model=runs.pair[0],
                    effort=runs.pair[1],
                )
                settle(log.engine, chosen.name, task, session, runs)
            except Exception:
                # the session runs: a raise would report it unstarted and start another
                logger.warning("cannot record that %s runs %s", session, task, exc_info=True)
        if not chosen.reports_open and log is not None:
            events.publish(
                HARNESS.name, "SESSION_STARTED", actor=chosen.name, task=task, data={"session": session}, log=log
            )
        return session

    def charged(task: str, *, harness: str | None = None, **asked: Any) -> str:
        try:
            return start(task, harness=harness, **asked)
        except Exception as failed:  # the scheduler pauses or halts the harness this start ran on, no other
            failed.__dict__["on_harness"] = harness or adapter.name
            raise

    return charged
