"""The Pulls context's start, from the collaborators `starpulse worker pulls` and `contexts` hand it."""

import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor import ACTOR, IN_PROCESS, TaskActor, guards_of, moves_of
from starpulse.actor.model import derivation
from starpulse.board.adapters.holder_idle import dispatcher, follow_holder_idle
from starpulse.board.adapters.lane_requests import LaneRequests
from starpulse.board.adapters.task.links import TaskLinks, cite_by_ref
from starpulse.bridge.subjects.account_room import account_room
from starpulse.bridge.subjects.last_event import last_event_is, last_event_sha
from starpulse.bridge.subjects.naming import headers_for, payload, subject_for
from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.contracts.sessions.account_pick import Kept
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.tasks.operator_ask import automated
from starpulse.contracts.values.state_values import Role
from starpulse.contracts.values.store_values import Ability, SessionState
from starpulse.event_log.asks import link_events, prompted, start_intents, start_requests, usage_limits
from starpulse.event_log.asks.incident_requests import follow_requested
from starpulse.event_log.asks.start_requests import follow_failed, follow_handed, follow_restarts, follow_waiting
from starpulse.event_log.asks.usage_limits import follow as follow_limits
from starpulse.event_log.database.location import project_folder
from starpulse.event_log.log import events as machine_events
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.readers.until_events import follow_until_events
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.sessions import helpers, reopened, switched
from starpulse.event_log.sessions import lines as session_lines
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.sessions.dispatched import started
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.github.adapters.outbound.forge import GitHubForge
from starpulse.github.adapters.outbound.forge_reads import GitHubReads
from starpulse.github.adapters.outbound.github import GITHUB_MACHINES, GitHubAdapter
from starpulse.github.adapters.outbound.head_reader import GitHubReader
from starpulse.github.adapters.outbound.installation_token import installation_token
from starpulse.github.adapters.outbound.kv_cursors import KvCursors
from starpulse.github.adapters.outbound.local_merges import LocalMerges
from starpulse.github.adapters.outbound.main_green import MainGreen
from starpulse.github.adapters.outbound.pin_reader import GitHub
from starpulse.github.adapters.outbound.pull.conflicts import Conflicts
from starpulse.github.adapters.outbound.pull.reads import KeptReader, PullReads, base_tip, mark_refused, settle_checks
from starpulse.github.adapters.outbound.pull.state import GitHubState
from starpulse.github.adapters.outbound.rest import connect, connect_client, pull_mergeable
from starpulse.github.model.checks import HeadRequired, no_head_checks
from starpulse.github.ports.cursor import Cursors
from starpulse.harness.model.harness import SESSION_MACHINES
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.pulls.adapters.outbound.card_prs import restate_all, restater, saved
from starpulse.pulls.adapters.outbound.links import PullLinks
from starpulse.pulls.adapters.outbound.requests import PullRequests, coalesced
from starpulse.pulls.model.pins import LiveBuild, running_commit
from starpulse.runs.adapters.inbound.log_ingest import LogIngest
from starpulse.runtime.collaborators import buckets
from starpulse.runtime.config.loading import Config
from starpulse.runtime.sessions.brief import task_brief
from starpulse.runtime.sessions.capacity import account_sessions, follow_room, session_capacity
from starpulse.runtime.sessions.delivery import handing, session_gone
from starpulse.runtime.sessions.long_pause import outlived
from starpulse.runtime.sessions.opening import (
    bound_to,
    ended_last,
    followed_harness,
    harness_move,
    kept,
    new_work,
    new_work_harness,
    opening,
    out_warning,
    still_runs,
    stopped_on_limit,
    turn_done,
)
from starpulse.runtime.sessions.reopen import (
    account_routes,
    defaults_of,
    finding_machine,
    opens_sessions,
    reaching_machine,
    reopener,
    restarts,
    running_elsewhere,
    running_unlisted,
    served,
    session_harness,
    session_model,
    session_reach,
)
from starpulse.runtime.sessions.running_out import follow_filled, ran_out
from starpulse.runtime.workers.incident_owner import owner_creator
from starpulse.scheduler.model.account_pick import AccountPickSetting
from starpulse.scheduler.model.full_accounts import FullAccountsSetting
from starpulse.scheduler.model.harness_setting import HarnessSetting
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes, AccountStates, session_name
from starpulse.sessions.adapters.outbound.account_start import Rules, account_starter
from starpulse.sessions.adapters.outbound.host import HarnessHost
from starpulse.sessions.adapters.outbound.registry import Registry, directory

if TYPE_CHECKING:
    from starpulse.board import NativeBoard

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.actor.application.commands.policy_actions import PolicyActions
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.event_log.log.event_log import EventLog
    from starpulse.pulls.adapters.outbound.pulls import PullStore
    from starpulse.sessions.ports.harness import Reach, SessionHarness, Windows
lazy from sqlalchemy.exc import SQLAlchemyError

lazy from starpulse.bridge.following import inbox
lazy from starpulse.event_log.store.policy_registry import follow_written
lazy from starpulse.github.adapters.inbound.stored_trail import StoredTrail
lazy from starpulse.github.adapters.outbound.app_jwt import app_jwt
lazy from starpulse.github.application.commands.ci_trail import CiTrail
lazy from starpulse.pulls.adapters.outbound.pulls import StoredPulls
lazy from starpulse.runtime.sessions.reports import halts
lazy from starpulse.sessions import identity
lazy from starpulse.sessions.ports.harness import NO_MACHINE, runs_on_machine, without_inbox
lazy from starpulse.sessions.ports.multiplexer import MultiplexerError
lazy from starpulse.views.application.commands.links import answer_link
lazy from starpulse.views.application.commands.starts import answer_start
lazy from starpulse.views.application.commands.switches import answer_switch

_MERGEABLE_TIMEOUT = 10.0
logger = logging.getLogger(__name__)


def _then(first: Callable[[], None], second: Callable[[], None]) -> Callable[[], None]:
    """One callback that runs `first` and then `second`."""

    def both() -> None:
        first()
        second()

    return both


def _pull_reads(cursors: Cursors, token: str | None) -> PullReads:
    return PullReads(connect_client(lambda: token, caller="delivery_wiring"), cursors)


def _reader(cursors: Cursors | None, token: str | None) -> GitHubReader:
    """A head reader whose required set is the one the pull reads keep in `cursors`, so a merge spends no rules read; with
    no event log there is nothing kept, so it reads the rules itself."""
    if cursors is None:
        return GitHubReader(connect(token, caller="delivery_wiring"))
    return KeptReader(connect(token, caller="delivery_wiring"), _pull_reads(cursors, token))


def _main_green(config: Config, pins: GitHub, cursors: Cursors | None) -> MainGreen | None:
    if not (config.owner_source and config.board_repo):
        return None
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    return MainGreen(config.board_repo, pins.head, _reader(cursors, token))


def github_pulls(log: EventLog) -> PullStore:
    """The store of the pull requests `log` holds, read as GitHub reports them, for a caller that may not import the
    adapter."""
    from starpulse.github.adapters.outbound.pull.store import GitHubPulls  # it opens the database stack

    return GitHubPulls(log.engine)


def task_links(log: EventLog) -> TaskLinks:
    """The store of the task links `log` holds, for a caller that may not import the adapter."""
    return TaskLinks(log.engine)


def _forge(pulls: PullStore) -> GitHubForge | None:
    """The forge the policies write to: GitHub as the token the install holds signs in, a merge as the App; none without
    a token."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        return None
    as_app = lambda: connect(app_jwt(), caller="policy_forge")  # noqa: E731
    return GitHubForge(
        connect(token, caller="policy_forge"),
        lambda repo: connect(installation_token(as_app, repo), caller="policy_merge"),
        partial(mark_refused, pulls),
        partial(base_tip, pulls),
    )


def _stranded_checks(
    pulls: PullStore, cursors: Cursors | None, head_required: HeadRequired
) -> Callable[[dict[str, Any]], None] | None:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        return None
    reader = _reader(cursors, token)
    return lambda record: settle_checks(pulls, reader, record, time.time(), head_required)


def _holder_session_id(harness: SessionHarness, feed: BoardFeed, task: str) -> str:
    # The id to read the holding conversation under: after a branch only its continuation runs.
    holder = str((feed.task(task, lean=True) or {}).get("assignee") or "")
    return (identity.running_id(harness, holder, feed.continuation(task)) or holder) if holder else ""


def turn_ended(harness: SessionHarness, feed: BoardFeed, registry: Registry) -> Callable[[str], bool]:
    """Whether the session holding a task, given its id, ended its turn, by what its hooks last posted to `registry`, or
    told of a session that registers no inbox, as its row keeps it."""

    def ended(name: str) -> bool:
        session = _holder_session_id(harness, feed, name)
        if not session:
            return False
        row = session_tasks.session_row(feed.engine, session)
        return inbox.turn_ended(registry, session) or (row is not None and row[1].state == SessionState.SETTLED)

    return ended


def takes_typed(harnesses: Mapping[str, SessionHarness], log: EventLog) -> Callable[[str], bool]:
    """Whether the session named takes a line while it runs, as the harness of its row says; one with no row does."""

    def typed(session: str) -> bool:
        harness = session_tasks.harness_bound(log.engine, session)
        return harness is None or harnesses[harness].turn_over(session) is None

    return typed


def background_active_at(
    harness: SessionHarness, feed: BoardFeed, reach: Reach = NO_MACHINE
) -> Callable[[str], float | None]:
    """When the background command the session holding a task, given its id, runs last wrote its output."""

    def active_at(name: str) -> float | None:
        session = _holder_session_id(harness, feed, name)
        return harness.background_active_at(session, reach) if session else None

    return active_at


def _holder_running(
    harness: SessionHarness,
    read: Callable[[str], Any] | None,
    continuation: Callable[[str], str],
    opened: Callable[[str], bool | None] = lambda session: None,
    left: Callable[[str], bool] = lambda session: False,
    reach: Reach = NO_MACHINE,
) -> Callable[[str], bool]:
    """Whether the session holding a task still runs: never one that `left` it, else `opened` says so for one opened
    through an account's adapter, or it runs here, or, opened through none, on the machine `reach` finds for it; under
    the stored holder's id or its `continuation`, read by the harness the task's session runs on."""

    def running(task: str) -> bool:
        holder = str(((read(task) if read else None) or {}).get("assignee") or "")
        if not holder or left(holder):
            return False
        if up := opened(holder):
            return True
        # an adapter's stopped is not the last word: a conversation resumed by hand runs outside it
        if identity.running_id(harness, holder, continuation(task)) is not None:
            return True
        return up is None and any(
            runs_on_machine(harness, session, reach) for session in identity.conversation(holder, continuation(task))
        )

    return running


def _incident_publisher(config: Config) -> Callable[[str, bytes], None]:
    def publish(subject: str, body: bytes) -> None:
        from starpulse.bridge.publishing.incident_publish import publish_incident  # noqa: PLC0415 - the NATS client loads only for an incident

        publish_incident(config.bridge.port, config.bridge.board, subject, body)

    return publish


def _answer_publisher(config: Config, feed: BoardFeed) -> Callable[[str, dict[str, Any]], None]:
    """Publishes a link or start answer on its subject as the bridge would, now: the bridge reaches it behind every other
    event, after the asker stopped waiting. The bridge's own publish of it is then dropped as a duplicate. It is sent on
    a thread of its own: the connection it opens would hold the next ask behind it."""

    def send(event_id: str, fields: dict[str, Any]) -> None:
        from starpulse.bridge.publishing.incident_publish import publish_direct  # noqa: PLC0415 - the NATS client loads only for an answer
        from starpulse.event_log.log.event_log import Entry  # noqa: PLC0415 - the event log opens the database stack

        board = config.bridge.board
        entry = Entry(0, machine_events.STREAM, event_id, fields, fields["time"])
        if subject := subject_for(board, entry, lambda key: feed.uuid_of(key) or key):
            try:
                publish_direct(
                    config.bridge.port, subject, payload(entry), event_id, headers_for(board, subject, entry)
                )
            except Exception:
                logger.warning("task actor: %s was not sent ahead of the bridge", event_id, exc_info=True)

    def publish(event_id: str, fields: dict[str, Any]) -> None:
        threading.Thread(target=send, args=(event_id, fields), name="actor-answer").start()

    return publish


def archiving(board: NativeBoard, roles: StateRoles) -> tuple[Callable[..., Any], Callable[..., Any]]:
    """`board.edit` and `board.judge`, but a status write of `archived` goes through the board's archiver, which the field
    edit refuses, and is judged as no field change."""

    def edit(name: str, changes: Any, comment: str = "", /, actor: str = "", over: str = "") -> Any:
        if roles.has(Role.FINAL, roles.key_of(changes.get("status"))):
            return board.archive(name, comment, actor)
        return board.edit(name, changes, comment, actor=actor, over=over)

    def judge(name: str, changes: Any, comment: str = "", /, *args: Any, **kwargs: Any) -> Any:
        return board.judge(
            name,
            {} if roles.has(Role.FINAL, roles.key_of(changes.get("status"))) else changes,
            comment,
            *args,
            **kwargs,
        )

    return edit, judge


def _swapped(actor: TaskActor, board: NativeBoard, feed: BoardFeed) -> None:
    """Hand the task actor what it keeps of the Board machine `board` and `feed` were swapped to."""
    drawn = feed.machines["board"]
    actor.board_swapped(board.waits, moves_of(drawn), guards_of(drawn))


def _room_freed(actor: Callable[[], TaskActor | None]) -> Callable[[], None]:
    """The wake for an account's room: the actor is built after the capacity that holds it, so it is read at the wake."""

    def freed() -> None:
        if (held := actor()) is not None:
            held.capacity_changed()

    return freed


def _no_session(task: str, **_: object) -> str:
    raise StartFailedError(f"this config starts no session (start_sessions = false), so {task} was not started")


def _held(config: Config) -> Callable[[str], set[str]]:
    """The accounts of a harness that a usage-limit stop still holds as full."""
    return lambda harness: usage_limits.held(buckets.state(config), harness)


def _down(config: Config) -> Callable[[str], dict[str, str]]:
    """The accounts of a harness whose route does not answer, to the reason."""
    return lambda harness: AccountStates(buckets.state(config)).down(harness)


def _usage(config: Config) -> Callable[[], Mapping[str, Windows]]:
    """Each usage meter's last posted windows."""
    return lambda: usage_limits.usage(buckets.state(config))


def _task_harness(
    config: Config,
    log: EventLog,
    feed: BoardFeed,
    selected: Callable[[], str],
    task: str,
    row: session_tasks.Listed | None = None,
) -> str:
    """The harness a session of `task` opens on: the one it follows (`followed_harness`), else the selected one."""
    chosen = selected()
    if not opens_sessions(config):  # it opens none, so there is none to follow
        return chosen
    return followed_harness(config, log, buckets.state(config), feed, task, chosen, row) or chosen


def _launcher(
    config: Config,
    harness: SessionHarness,
    base: Path,
    selected: Callable[[], str],
    feed: BoardFeed,
    log: EventLog,
    rules: Rules | None = None,
    *,
    brief: Callable[[str], str],
) -> Callable[[str], Any]:
    """Start a task's session on the harness of its last one, else the selected one (`_task_harness`)."""
    start = _starter(config, harness, base, feed, log, rules, brief=brief)
    return lambda task: start(task, harness=_task_harness(config, log, feed, selected, task))


def _starter(
    config: Config,
    harness: SessionHarness,
    base: Path,
    feed: BoardFeed,
    log: EventLog,
    rules: Rules | None = None,
    *,
    brief: Callable[[str], str],
) -> Callable[..., str]:
    """What starts a task's session on this board's accounts; it refuses every start while `start_sessions` is off."""
    if not config.start_sessions:
        return _no_session
    return account_starter(
        project_folder(base),
        harness,
        config.harnesses,
        accounts=config.accounts,
        woken=lambda task: session_tasks.wakes(buckets.state(config), task, config.session.attach_s),
        used=_woken(config),
        holder=lambda task: str((feed.task(task, lean=True) or {}).get("assignee") or ""),
        asks=lambda task: start_requests.asked_profile(buckets.state(config), task),
        asked_done=lambda task: start_requests.ask_profile(buckets.state(config), task, None),
        held=_held(config),
        allow_full=FullAccountsSetting(log).get,
        log=log,
        rules=rules,
        running=account_sessions(log, feed),
        server=served(config),
        routes=account_routes(config),
        down=_down(config),
        lines=directory(base, config.bridge.sessions_dir),
        usage=_usage(config),
        choice=AccountPickSetting(log).get,
        took=AccountPickSetting(log).took,
        others=config.session_harnesses(),
        defaults=defaults_of(lambda: feed),
        keeps=lambda task: kept(config, log, buckets.state(config), feed, task),
        finished=lambda task: bool(feed.finished([task])),
        brief=brief,
    )


def _kept_waiting(
    config: Config, log: EventLog, feed: BoardFeed, selected: Callable[[], str]
) -> Callable[[str, str], Kept | None]:
    """The account a paused board keeps a task's `verb` start waiting for (`kept`), None when it does not, as for a start
    that opens on another harness than that account's. A task it keeps waiting is remembered, so that its resume after
    the reset carries its conversation on."""

    def waiting(task: str, verb: str) -> Kept | None:
        state = buckets.state(config)
        found = kept(config, log, state, feed, task)
        if not (found and found.waits):
            return None
        if (opening(config, log, state, feed)(task, verb) or selected()) != found.harness:
            return None
        usage_limits.keep_paused(state, task, found.session)
        return found

    return waiting


#: Moves a held task to a new session (`answer_switch`, its pin bound) and answers as the actor publishes it.
type Switch = Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]]


def _carry_on_line(task: str, asked: Mapping[str, str]) -> str:
    return f"Resume {task}" if "verb" in asked else ""


def _resumer(
    config: Config,
    harness: SessionHarness,
    base: Path,
    selected: Callable[[], str],
    feed: BoardFeed,
    dispatch: Callable[..., bool],
    log: EventLog,
    rules: Rules | None = None,
    left: Callable[[str], bool] = lambda session: False,
    switch: Switch | None = None,
    *,
    brief: Callable[[str], str],
) -> Callable[..., str | None]:
    """The task actor's `Resume` of a task's session: it reuses the live session, else one starts, on the pair of the
    session it replaces or reopens (`account_starter`), which the actor pins in place of a holder that is not running (a task in the operator's lanes stays there). The start
    `POST /api/v1/tasks/{id}:start` handed over runs it too, naming its own `harness`, `mode`, `model`, `effort` and
    `verb`. A new session, or a reopened one, is on the harness of the session it follows (`_task_harness`). A start
    naming another harness than the running session's moves the task through `switch` (`answer_switch`)."""
    start = _starter(config, harness, base, feed, log, rules, brief=brief)
    # a config that opens no session has none of its own to look for
    routes = account_routes(config) if config.start_sessions and opens_sessions(config) else None
    halted = halts(config, log.engine)

    def halted_for_good(row: session_tasks.Listed) -> bool:
        try:
            return bool(halted(row.harness, row.runs))
        except (MultiplexerError, SQLAlchemyError) as error:  # no process is closed over a halt that no one could read
            logger.warning("cannot tell whether session %s halted: %s", row.runs, error)
            return False

    def turn_ended_if_inboxless(row: session_tasks.Listed) -> bool | None:
        """Whether `row`'s last turn has ended and left no background helper running, for a session told only by
        reopening it; None for any other."""
        if routes is None:  # nothing reads its transcript, so its turn is never seen to end
            return None
        reach = partial(routes.machine_of, log.engine, accounts=config.accounts, harness=row.harness)
        return turn_done(config, buckets.state(config), row, reach)

    def takes_no_message(on: str, session: str) -> bool:
        """Whether harness `on` has no inbox, so a session on it reads the start's prompt as its user's turn."""
        return config.session_harnesses()[on].turn_over(session) is not None

    def pin(task: str, session: str, holder: str, state: str | None, on: str) -> None:
        if not dispatch(task, session, holder, feed.roles.rebinds(state), on):
            raise StartFailedError(f"{task} is running at {session} but was not pinned: the log did not answer")

    def undispatched(session: str) -> bool:
        """Whether `session` is bound to its task with no dispatch recorded, which is what moves a Ready task."""
        row = session_tasks.session_row(log.engine, session)
        return row is not None and row[1].dispatched_on is None

    def moved_off(row: session_tasks.Listed) -> bool:
        """Whether the task of `row` was moved off its session, whose conversation is then never reopened."""
        return left(row.session) or left(row.runs)

    def close(routes: AccountRoutes, bound: session_tasks.Listed) -> None:
        """Close `bound`, which can take no turn, for the session that replaces it to take its name."""
        if adapter := routes.adapters.get((bound.harness, bound.account or "")):
            adapter.close(session_name(log.engine, bound.session))

    def close_opened(routes: AccountRoutes, task: str, session: str) -> None:
        """Close `session`, which this start opened for `task` and cannot pin."""
        for row in session_tasks.listed(log.engine, task):
            if row.terminal and session in (row.session, row.runs):
                try:
                    close(routes, row)
                except MultiplexerError as error:
                    logger.warning("%s turned session %s away, which did not close: %s", task, session, error)

    unlisted = running_unlisted(config, log.engine, routes) if routes else lambda session: None
    session_live = identity.live_through(unlisted)

    def holds_already(task: str, holder: str, session: str) -> bool:
        """Whether `holder`'s conversation runs and is `session`'s. Another that runs keeps the task, so it raises."""
        continuation = feed.continuation(task) if holder else ""
        ids = identity.conversation(holder, continuation)
        if left(holder) or not any(map(session_live, ids)):
            return False
        if identity.holds(holder, harness.local_id(session), continuation):
            return True
        raise StartFailedError(
            f"{task} is held by running session {holder}, so the session {session} is unpinned. To move the task, stop"
            f" {holder}, then resume it"
        )

    def reused(routes: AccountRoutes, task: str, bound: session_tasks.Listed, text: str | None, words: str) -> bool:
        """Whether `bound` runs, and so took `text` in its inbox and the pin the board may lack. With no `text`, one whose
        turn has ended is told `words`."""
        if not still_runs(log, routes, bound, unlisted):
            return False
        agent = feed.task(task, lean=True) or {}
        holder = str(agent.get("assignee") or "")
        if holder not in (bound.session, bound.runs) and not holds_already(task, holder, bound.session):
            pin(task, bound.session, holder, agent.get("state"), bound.harness)
        elif agent.get("state") == feed.roles.ready and undispatched(bound.session):
            pin(task, bound.session, "", agent.get("state"), bound.harness)  # the start that opened it was cut short
        if not text and bound.state != SessionState.WORKING:
            text = words
        if text and not session_lines.publish(log, bound.session, text):
            raise StartFailedError(f"the log did not answer, so {bound.session} was not sent {task}'s lines")
        return True

    def move(task: str, barred: str, asked: dict[str, str], switch: Switch) -> None:
        """Move `task` off its running session to one the start `asked` opens, unless `barred` says why not."""
        if not barred:
            holder = str((feed.task(task, lean=True) or {}).get("assignee") or "")
            ask: dict[str, Any] = {"task": task, "holder": holder, "request": "", "start": asked}
            if (bound := bound_to(log, task)) and holder not in (bound.session, bound.runs):
                ask["bound"] = bound.session  # the session to close, which the board does not show as the holder
            made, _, told = switch(ask)
            barred = told["error"] if made == start_intents.REFUSED else ""
        if barred:
            raise StartFailedError(barred)

    def resume(task: str, text: str | None = None, words: str = "", **asked: str) -> str | None:
        """Where `text` went: the session with no inbox whose prompt holds it, which has it once it reports a start, or
        `prompted.SESSION_LINE` for a running one it was published to; None otherwise."""
        went = carry_on(task, text, words, **asked)
        try:  # it went through, so a later long pause starts fresh again
            usage_limits.forget_paused(buckets.state(config), task)
        except Unavailable:  # the session started: a raise would report it unstarted
            logger.warning("cannot forget that %s waited for its account", task, exc_info=True)
        return went

    def carry_on(task: str, text: str | None = None, words: str = "", **asked: str) -> str | None:
        # the board may not show the holder an earlier start bound, so the binding is asked, not the holder. An answer is
        # its user's own prompt, which no inbox line is
        replaced: session_tasks.Listed | None = None
        earlier: session_tasks.Listed | None = None
        closing: dict[str, Any] = {}
        if (
            routes is not None
            and switch is not None
            and "harness" in asked
            and (barred := harness_move(config, log, routes, buckets.state(config), feed, task, asked["harness"]))
            is not None
        ):
            move(task, barred, asked, switch)
            return None
        given = bool(text)  # the caller's own lines, apart from the rule's words
        if routes is not None and "answer" not in asked:
            if not (bound := bound_to(log, task)):
                if (last := ended_last(log, task)) and not moved_off(last):
                    if not session_live(last.runs):
                        earlier = last  # a wake reopens its conversation, unless that runs elsewhere
                    elif halted_for_good(last) and routes.running(log.engine, last.session) is not False:
                        # it takes no turn again, though its process is still up
                        replaced, closing = last, {"closing": partial(close, routes, last)}
            elif stopped_on_limit(buckets.state(config), task, bound):  # its resume moves the task off that account
                replaced, closing = bound, {"closing": partial(close, routes, bound)}
                if kept(config, log, buckets.state(config), feed, task, bound):  # a pause reopens it instead
                    earlier = bound
            elif text and turn_ended_if_inboxless(bound) and routes.running(log.engine, bound.session):
                # its process is up but idle: closed, and its chat reopened with `text` as the next turn
                replaced, earlier, closing = bound, bound, {"closing": partial(close, routes, bound)}
                words = ""  # a running session's delivery, not its restart: the lines alone, as `reused` sends them
            # a start someone asked for names its verb and runs no rule, so no rule has words for its idle session
            elif reused(routes, task, bound, text, "" if asked.get("quiet") else words or _carry_on_line(task, asked)):
                return prompted.SESSION_LINE if given else None
            elif not moved_off(bound):
                earlier = bound
        # a start the operator asked for names its own verb, and opens a new session; a quiet one only holds the
        # conversation open for an answer still to come, so it is no wake
        reopen = {"reopen": earlier.runs} if earlier and "verb" not in asked else {}
        conversation = earlier if reopen and "quiet" not in asked else None
        if answering := "answer" in asked:  # of the session its user stopped, which the actor names
            reopen = {"reopen": asked.pop("reopen")}
            rows = session_tasks.listed(log.engine, task)
            conversation = next((row for row in rows if reopen["reopen"] in (row.session, row.runs)), None)
        agent = feed.task(task, lean=True) or {}
        limit = config.session.fresh_after_s
        carried = ""  # the operator's own answer, which the board's lines follow
        state = buckets.state(config)
        # a paused board carries the conversation it kept on, however long the task waited
        if (
            conversation
            and not kept(config, log, state, feed, task, conversation)
            and (
                pause := outlived(
                    log.engine, feed.roles, task, agent.get("state"), conversation, limit, stopped=answering
                )
            )
        ):
            reopen = {}  # the starter gives the new session an `answer` it was handed
            if pause.asked and not answering and (answer := derivation.answer_key(agent)):
                carried = answer
        # a process that is gone took its helpers with it, whether or not its end was told
        if routes and earlier and not closing and routes.running(log.engine, earlier.session) is False:
            helpers.cleared(buckets.state(config), earlier.session)
        on = _task_harness(config, log, feed, selected, task, conversation or earlier or replaced)
        # the rule's words lead: a new session's starter drops a first line that only repeats its own launch line
        text = "\n".join(filter(None, (words, carried, text))) or None
        if not carried and "verb" not in asked and takes_no_message(on, conversation.runs if conversation else ""):
            text = automated(text or "")  # its start line alone is a prompt too
        query = {"harness": on, "verb": "Resume", **reopen, **asked, **({"text": text} if text else {})}
        before = str(agent.get("assignee") or "")
        with (  # a chat closed to be opened again has not ended
            reopened.reopening(buckets.state(config), earlier.session)
            if earlier and closing and reopen
            else nullcontext()
        ):
            session = start(task, **query, **closing)
        agent = feed.task(task, lean=True) or {}
        holder = str(agent.get("assignee") or "")
        went = session if given and takes_no_message(query["harness"], session) else None
        if holder == session and undispatched(session):
            # the starter bound the session it opened, so the board already shows it as the holder
            pin(task, session, before if before != session else "", agent.get("state"), query["harness"])
            return went
        if holder == session or (earlier and (session, holder) == (earlier.session, earlier.runs)):
            return went  # the start reused the holder's session
        closed = replaced is not None and holder in (replaced.session, replaced.runs)
        try:
            if not closed and holds_already(task, holder, session):
                return went  # reused too, under its harness id
        except StartFailedError:
            if routes is not None:  # another running session took the task while this one opened
                close_opened(routes, task, session)
            raise
        pin(task, session, holder, agent.get("state"), query["harness"])
        return went

    return resume


def _other_ids(config: Config, harness: SessionHarness) -> dict[str, Callable[[str], str]]:
    """The `local_id` of each harness but `harness`, whose own instance holds the chats it made."""
    return {name: other.local_id for name, other in config.session_harnesses().items() if name != harness.name}


def _watchable(config: Config, harness: SessionHarness, held: Callable[[str], str | None]) -> Callable[[str], bool]:
    """Whether the harness that holds a session can watch it locally: the one `held` reads on its row, else Claude Code
    for a claude.ai URL, which no row is keyed by, else the selected one. No adapter's `local_id` is asked, as Claude
    Code's claims every id."""
    adapters = config.session_harnesses()

    def watchable(session: str) -> bool:
        unrecorded = Harness.CLAUDE_CODE if session.startswith("https://claude.ai/") else harness.name
        return Ability.WATCH in adapters.get(held(session) or unrecorded, harness).abilities

    return watchable


def _woken(config: Config) -> Callable[[str], str | None]:
    """Takes the reason the actor or the bridge kept for a task's start, for the dispatch to bind the session with."""
    return lambda task: session_tasks.woken(buckets.state(config), task, config.session.attach_s)


def _policy_session(
    config: Config,
    harness: SessionHarness,
    base: Path,
    selected: Callable[[], str],
    feed: BoardFeed,
    log: EventLog,
    rules: Rules | None = None,
    *,
    brief: Callable[[str], str],
) -> Callable[..., None]:
    """The task actor's start of a session a policy asked for or the scheduler picked: the starter, then the pin that
    replaces a dead holder. A Ready task is new work, so it starts where new work opens (`new_work_harness`), as the
    scheduler admits it; any other on its own (`_task_harness`)."""
    start = _starter(config, harness, base, feed, log, rules, brief=brief)
    dispatch = dispatcher(log, harness.local_id, others=_other_ids(config, harness), woken=_woken(config))

    def session_start(task: str, verb: str, holder: str) -> None:
        if new_work(feed, task):
            chosen = new_work_harness(config, log, buckets.state(config), feed, task, selected)
        else:
            chosen = _task_harness(config, log, feed, selected, task)
        session = start(task, harness=chosen, verb=verb)
        if not dispatch(task, session, holder, False, chosen):
            raise StartFailedError(f"{task} is running at {session} but was not pinned")

    return session_start


def _host(
    config: Config, harness: SessionHarness, base: Path, log: EventLog, feed: BoardFeed, state: Bucket
) -> HarnessHost:
    """The host a policy's session actions run on: the harness's inbox, its freeze and its stop."""
    bridge = config.bridge
    routes = account_routes(config)
    reach = session_reach(config, routes, log, harness.name, lambda: feed)
    hand = handing(state, lambda: feed)
    registry = inbox.registry_in(base, bridge.sessions_dir)
    machine = finding_machine(config, log.engine, harness, partial(inbox.config_dir, registry))
    return HarnessHost(
        harness,
        registry,
        harness.notifier(
            lambda session, lines: None,
            reopen=reopener(config, harness, log, base, lambda: feed),
            routes=reach,
            agent=session_model(config, harness.name, log, lambda: feed),
            reach=machine,
        ),
        reach=machine,
        routes=reach,
        elsewhere=running_elsewhere(config, log.engine, routes, harness.name),
        can_watch=_watchable(config, harness, partial(session_tasks.harness_bound, log.engine)),
        queue=partial(session_lines.publish, log),
        hand_over=lambda session, lines: hand(session, (), lines, "message"),
        holding=partial(routes.holding, log.engine, config.accounts),
        task_routes=partial(routes.task_routes, log.engine, config.accounts, harness.name),
        machine_of=lambda session, config_dir: (
            routes.machine_of(log.engine, session, config.accounts, config_dir) or machine(session)
        ),
    )


def policy_actions(
    config: Config,
    board: NativeBoard,
    feed: BoardFeed,
    edit: Any,
    log: EventLog | None,
    pulls: PullStore,
    harness: SessionHarness,
    base: Path,
    cursors: Cursors,
    bucket: Bucket,
    commands_in: Path,
) -> PolicyActions | None:
    """What the task actor does for a policy's moment, over the log's policies; None for a start with no event log."""
    if log is None:
        return None
    from starpulse.actor.application.commands.policy_actions import PolicyActions  # it opens the database stack

    routes, harnesses = account_routes(config), config.session_harnesses()
    host = _host(config, harness, base, log, feed, bucket)
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    reads = _pull_reads(cursors, token) if token else None
    return PolicyActions(
        log,
        feed,
        edit,
        machines={**GITHUB_MACHINES, **SESSION_MACHINES, **feed.machines},
        pulls=pulls,
        links=TaskLinks(log.engine),
        bucket=bucket,
        state=GitHubState(pulls, reads),
        cwd=project_folder(base),
        commands_in=commands_in,
        forge=_forge(pulls),
        sessions=host,
        create=board.create,
        milestone=board.read_milestone,
        workspace=config.workspace,
        decides_starts=config.start_sessions,
        held=lambda task: routes.held(log.engine, task, config.accounts, harnesses, host.config_dir),
        adapters=routes.adapters,
    )


def start_delivery(
    config: Config,
    board: NativeBoard,
    feed: BoardFeed,
    log: EventLog,
    pulls: PullStore,
    pins: GitHub,
    stop: StopEvent,
    *,
    state: Bucket,
    after_project: Callable[[], None] | None = None,
    base: Path | None = None,
    commands_in: Path | None = None,
) -> tuple[TaskActor | None, Callable[[], None] | None]:
    """Start the Pulls context: the task actor, the projection of the pull store to the Board,
    and the unblock of dependents, as `config` asks. Returns the actor and the projection's ask (call it when the store
    changed), each None when not started.

    The actor records the lane of each write it makes on `feed` (`BoardFeed.record_written`); `after_project` runs
    after each set of pull request rows reaches the feed. A policy's command runs in `commands_in`, else in `base`'s
    project folder. Raises `ValueError` naming a table the board cannot serve.
    """
    folder = base or Path.cwd()
    # a config can turn the store off, and a task then carries no PR state
    release = config.release
    reads_kept = KvCursors(buckets.github_reads(config))
    live = LiveBuild(release.repo, running_commit) if release and release.settle == "release" else None
    actor = None
    if config.task_actor:
        edit, judge = archiving(board, feed.roles)
        harness = config.session_harness()
        briefed = partial(task_brief, feed, board, config.harnesses)
        registry = inbox.registry_in(folder, config.bridge.sessions_dir)
        routes = account_routes(config)
        session_live = identity.live_through(running_unlisted(config, log.engine, routes))
        holder_harness = session_harness(config, log.engine)

        commands = commands_in or project_folder(folder)
        rules = policy_actions(config, board, feed, edit, log, pulls, harness, folder, reads_kept, state, commands)
        launched = rules.launch if rules else None  # how the built-in starter opens a session
        switching = partial(
            answer_switch,
            feed=feed,
            dispatch=dispatcher(log, harness.local_id, holder_harness),
            started=lambda task: started(log.engine, task),
            start=_starter(config, harness, folder, feed, log, launched, brief=briefed),
            opened=partial(session_tasks.opened_by, log.engine),
            restore=partial(session_tasks.taken, log.engine),
            close=partial(routes.close_switched, state, AccountStates(state)),
            state=state,
        )

        acting: TaskActor  # built below, from the resume that pins through it
        # the board's resume, and the start `POST /api/v1/tasks/{id}:start` hands over, which names its own harness and verb
        resume = _resumer(
            config,
            harness,
            folder,
            HarnessSetting(log).get,
            feed,
            dispatcher(log, harness.local_id, others=_other_ids(config, harness), woken=_woken(config)),
            log,
            launched,
            left=partial(switched.left, state),
            switch=partial(switching, pin=lambda task, session: acting.pin_switched(task, session)),
            brief=briefed,
        )
        reach = finding_machine(config, log.engine, harness, partial(inbox.config_dir, registry))
        died = switched.gone(
            state,
            routes.gone(
                log.engine,
                session_gone(harness, reach),
            ),
        )
        actor = acting = TaskActor(
            feed,
            pulls,
            edit,
            board.waits,
            moves_of(feed.machines["board"]),
            judge,
            config.repos,
            config.release.settle if config.release else None,
            pins,
            config.board_repo,
            merge_label=config.merge_label,
            kept_waiting=_kept_waiting(config, log, feed, HarnessSetting(log).get),
            out_warning=partial(out_warning, config, log, state, feed, HarnessSetting(log).get),
            ran_out=partial(ran_out, config, log, state, feed),
            latest=lambda subject, since: last_event_is(log.engine, subject, since),
            started=lambda task: started(log.engine, task),
            cite=cite_by_ref(TaskLinks(log.engine), feed.relinked),
            answer_link=lambda ask, relink, beside: answer_link(
                ask,
                feed,
                ReadModel(log.engine),
                TaskLinks(log.engine),
                StoredPulls(log.engine),
                {"github": GitHubAdapter()},
                GitHubReads(
                    connect(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"), caller="link_ask"),
                    LogIngest(log),
                    PullLinks(feed),
                ),
                session_live,
                relink,
                beside,
            ),
            answer_start=lambda ask: answer_start(
                ask,
                feed,
                dispatcher(log, harness.local_id, holder_harness),
                lambda task: started(log.engine, task),
                session_live,
                partial(inbox.entrypoint, registry),
                row_of=partial(session_tasks.task_of, log.engine),
            ),
            answer_switch=switching,
            latest_sha=lambda subject: last_event_sha(log.engine, subject),
            read=board.read,
            memories=feed.actor_memories,
            idle=IN_PROCESS,
            resume=resume,
            takes_typed=takes_typed(config.session_harnesses(), log),
            session_gone=died,
            alive=_holder_running(
                harness,
                board.read,
                feed.continuation,
                partial(routes.running, log.engine),
                partial(switched.left, state),
                reach,
            ),
            background_at=background_active_at(harness, feed, reaching_machine(config, log.engine)),
            helpers_running=helpers.Helpers(
                state,
                config.session_harnesses(),
                reaching_machine(config, log.engine, without_inbox(config.session_harnesses())),
            ).running,
            live=live,
            main_green=_main_green(config, pins, reads_kept),
            owner_source=config.owner_source,
            guards=guards_of(feed.machines["board"]),
            mergeable=lambda repo, number: pull_mergeable(repo, number, _MERGEABLE_TIMEOUT),
            head=LocalMerges(config.github.clones if config.github else {}).heads(
                GitHubReader(
                    connect(
                        os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"),
                        _MERGEABLE_TIMEOUT,
                        caller="task_actor_head",
                    )
                ).head
            ),
            forge=GitHubReads(
                connect(
                    os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"),
                    _MERGEABLE_TIMEOUT,
                    caller="task_actor_reads",
                ),
                LogIngest(log),
                PullLinks(feed),
            ),
            forge_state=GitHubState(pulls),
            conflicts=Conflicts(LogIngest(log), PullLinks(feed)),
            checks=_stranded_checks(
                pulls, reads_kept, config.github.required_of_head if config.github else no_head_checks
            ),
            advance=lambda machine, task, event: (
                machine_events.publish(machine, event, actor=ACTOR, task=task, log=log) is not None
            ),
            sequences=config.sequences,
            awaits=config.awaits,
            log=log,
            state=state,
            requests=LaneRequests(log.engine),
            publish=_incident_publisher(config),
            bus_board=config.bridge.board,
            deployed=(
                f"starpulse.{config.bridge.board}.deploy.{config.board_fault_deploy}.applied"
                if config.board_fault_deploy
                else ""
            ),
            answered=_answer_publisher(config, feed),
            create=owner_creator(board, ACTOR),
            remember=board.remember,
            capacity=session_capacity(
                config,
                log,
                state,
                feed,
                account_room(log, config.bridge.board, config.account_room_alert, _room_freed(lambda: actor), stop),
            ),
            launch=_launcher(config, harness, folder, HarnessSetting(log).get, feed, log, launched, brief=briefed),
            session_start=_policy_session(
                config, harness, folder, HarnessSetting(log).get, feed, log, launched, brief=briefed
            ),
            ask_start=resume,
            restarts=restarts(config, harness, log, folder, lambda: feed) if config.start_sessions else None,
            policy=rules,
            alert_prefix=config.alert_owner_prefix,
            limits=config.session,
            replaceable=_watchable(config, harness, partial(session_tasks.harness_bound, log.engine)),
        )
        # its consumer holds what was recorded while the actor was down, handed over once the gates are indexed
        follow_until_events(
            actor.event_seen, lambda entry: subject_for(config.bridge.board, entry), log, stop, actor.indexed
        )
        # its board judges by the written rules at once, so the write only has to wake the actor, which takes the watches
        # then; once at the start too, for a write made after the board read them
        follow_written(log, actor.policy_written, stop)
        actor.start(stop)
        feed.on_swapped(partial(_swapped, actor, board, feed))  # after `start`: a swap already made is taken now
        follow_holder_idle(
            actor.harness_event,
            log,
            state,
            stop,
            actor.indexed,
            actor.working,
            unstarted=actor.unstarted,
            closed=actor.closed,
            parked=actor.parked,
            startable_since=actor.startable_since,
            gone=actor.gone_holder,
            session_gone=died,
            turn_ended=turn_ended(harness, feed, registry),
            reviewing=actor.reviewing,
            replaying=actor.replaying,
            reading=actor.reading,
            between=actor.let_merges_in,
        )
        follow_waiting(actor.capacity_changed, state, stop)
        routes.follow_switched(state, AccountStates(state), stop)
        follow_handed(actor.events_handed, state, stop)
        follow_restarts(actor.restarts_asked, state, stop)
        follow_room(actor.capacity_changed, state, stop)
        follow_failed(actor.touch_failed_starts, state, stop)
        follow_limits(actor.limit_stopped, state, stop)
        follow_filled(actor.usage_filled, state, stop)
        follow_requested(actor.incidents_requested, state, stop)
        link_events.follow(actor.link_requested, log, stop)
        link_events.follow_cites(cite_by_ref(TaskLinks(log.engine), feed.relinked), log, stop)
        start_intents.follow(actor.start_requested, log, stop)
    projected = None
    if config.pull_requests:
        pull_requests = PullRequests(
            feed,
            pulls,
            repos=config.repos,
            pins=pins,
            trail=StoredTrail(CiTrail(log), pulls) if config.ci else None,
            published=after_project,
        )
        pulls.subscribe(pull_requests.rebuild_soon(stop))  # a save reaches the snapshot soon, behind no lock
        project = pull_requests.refresh
        if actor:  # the actor's consumer reads each save, and the pins are read after each projection
            project = _then(actor.timed_projection(project), actor.pulls_changed)
        # one projection once the Board replay is done, so it sees every task, then one for each event that changed a
        # record: the pin walk behind it can take minutes, so it runs on a thread of its own
        projected = coalesced(stop, project, "pull-project", after=feed.wait_replayed)
        feed.on_relinked(lambda _: projected())  # a link written or removed changes which pull requests a task reads
        if log is not None:  # no log, no card rows
            model = ReadModel(log.engine)
            restate = restater(feed.changes, model, pulls, feed.cited, feed.delivered)
            feed.on_relinked(lambda task: restate([task]))  # a link written here may name a pull no save moves again
            pulls.subscribe_saves(
                saved(model, restate)
            )  # the card rows hold each task's pull requests, so a save restates them
            threading.Thread(
                target=lambda: (feed.wait_replayed(), restate_all(model, restate)),
                name="card-prs-backfill",
                daemon=True,
            ).start()  # no save or link need ever move a row again, so one left behind is restated here
    if config.release is not None:
        if not (feed.roles.waiting and feed.roles.ready):
            raise ValueError("[release] needs a board that edits tasks and draws waiting and ready lanes")
    return actor, projected
