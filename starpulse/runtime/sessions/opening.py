"""The harness a task's start opens its session on: its launch reads it here, and so does admission, which judges that
harness's cap, pause and account room."""

import time
from collections.abc import Callable
from datetime import datetime
from functools import partial

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.sessions.account_pick import Kept, OutOfUsage
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.values.store_values import SessionState
from starpulse.event_log.asks import start_requests, usage_limits
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import helpers, switched
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.runtime.config.loading import Config
from starpulse.runtime.sessions.reopen import has_usage, opens_sessions, usage_of
from starpulse.scheduler.model.account_pick import AccountPickSetting
from starpulse.sessions import identity
from starpulse.sessions.ports.accounts import SessionRoutes
from starpulse.sessions.ports.harness import FULL_AT, NO_MACHINE, Account, AccountUsage, Reach, unreset
from starpulse.views.application.commands.moves import lane_refusal


def bound_to(log: EventLog, task: str) -> session_tasks.Listed | None:
    """The session last bound to `task` whose row is still open."""
    open_rows = [each for each in session_tasks.listed(log.engine, task) if each.state != SessionState.ENDED]
    return open_rows[-1] if open_rows else None


def account_of(config: Config, row: session_tasks.Listed | None) -> Account | None:
    """The account `row` was opened on, of those whose adapter opens sessions; None when it names none of them."""
    named = (row.harness, row.account) if row else None
    return next((each for each in config.accounts if each.adapter and (each.harness, each.name) == named), None)


def ended_last(log: EventLog, task: str) -> session_tasks.Listed | None:
    """The session of `task` that ended last."""
    rows = [each for each in session_tasks.listed(log.engine, task) if each.ended_on]
    return max(rows, key=lambda each: str(each.ended_on), default=None)


def stopped_on_limit(state: Bucket, task: str, row: session_tasks.Listed) -> bool:
    """Whether `row`, a session of `task`, stopped on its account's usage limit and is still unanswered."""
    stop = usage_limits.stopped(state).get(task) or {}
    return stop.get("session") in (row.session, row.runs)


def still_runs(log: EventLog, routes: SessionRoutes, row: session_tasks.Listed) -> bool:
    """Whether `row`'s session runs: as the adapter it was opened through says, else whether it runs here."""
    runs = routes.running(log.engine, row.session)
    return identity.current().live(row.runs) if runs is None else runs


def turn_done(config: Config, state: Bucket, row: session_tasks.Listed, reach: Reach = NO_MACHINE) -> bool | None:
    """Whether `row`'s last turn has ended and left no background helper running, both read where `reach` finds its
    machine; None for a harness that does not say when a turn ends."""
    harnesses = config.session_harnesses()
    over = harnesses[row.harness].turn_over(row.runs, reach)
    return over and not helpers.Helpers(state, harnesses, reach).running(row.runs)


def _held_elsewhere(
    log: EventLog, routes: SessionRoutes, state: Bucket, feed: BoardFeed, task: str, bound: session_tasks.Listed
) -> str:
    """Who the board shows as holding `task` that a move off `bound` would take it from, else "": a running session, or
    a holder that is no session of it, as a person."""
    holder = str((feed.task(task, lean=True) or {}).get("assignee") or "")
    if holder in ("", bound.session, bound.runs) or switched.left(state, holder):
        return ""
    if session_tasks.task_of(log.engine, holder) != task:
        return holder
    rows = session_tasks.listed(log.engine, task)
    if identity.current().live(next((row.runs for row in rows if row.session == holder), holder)):
        return f"running session {holder}"
    # the adapter of a terminal `holder` shares with `bound` answers for `bound`'s process
    opened = session_tasks.opened_by(log.engine, holder)
    own = opened and opened != session_tasks.opened_by(log.engine, bound.session)
    return f"running session {holder}" if own and routes.running(log.engine, holder) else ""


def harness_move(
    config: Config, log: EventLog, routes: SessionRoutes, state: Bucket, feed: BoardFeed, task: str, harness: str
) -> str | None:
    """Whether a start of `task` naming `harness` moves it off its running session: None when no session of another
    harness runs for it, else why it cannot be moved, "" when it can."""
    if (bound := bound_to(log, task)) is None or bound.harness == harness or not still_runs(log, routes, bound):
        return None
    if (card := feed.task(task, lean=True)) is None:
        return None
    if barred := lane_refusal(feed, task, card, feed.roles.rebinds(card["state"])):
        # no switch moves such a task, but the resume itself replaces a session its usage limit stopped
        return None if stopped_on_limit(state, task, bound) else barred.model.error
    if frozen := card.get("frozen"):  # the switch refuses it, so the start does before it is handed over
        return f"{task} is frozen by {frozen['by']}: {frozen['reason']}"
    if session_tasks.opened_by(log.engine, bound.session) is None:
        return f"StarPulse opened {task}'s session through no account's adapter, so it cannot close it"
    if holder := _held_elsewhere(log, routes, state, feed, task, bound):
        return f"{task} is held by {holder}, so a start naming {harness} does not move it"
    if stopped_on_limit(state, task, bound):  # it takes no turn until its account resets
        return ""
    reach = partial(routes.machine_of, log.engine, accounts=config.accounts, harness=Harness.CURSOR)
    done = turn_done(config, state, bound, reach)
    if bound.state == SessionState.WORKING if done is None else not done:
        return (
            f"{task}'s session {bound.session} is at work, so a start naming {harness} does not cut it off: send it"
            " again once its turn ends"
        )
    return ""


def new_work(feed: BoardFeed, task: str) -> bool:
    """Whether `task` is Ready, so a policy's or the scheduler's start of it takes the selected harness."""
    card = feed.task(task, lean=True)
    return bool(card) and card["state"] == feed.roles.ready


def resets_at(state: Bucket, account: Account, usage: AccountUsage) -> float:
    """The epoch at which `account`, out of usage, has some again."""
    windows = unreset(usage_limits.usage(state).get(account.meter, {}), time.time()).values()
    full = [usage.resets] if usage.pool else [w["resets_at"] for w in windows if w["used_percentage"] >= FULL_AT]
    return max([usage_limits.held_until(state, account.harness).get(account.name, 0.0), *full])


def kept(
    config: Config,
    log: EventLog,
    state: Bucket,
    feed: BoardFeed,
    task: str,
    row: session_tasks.Listed | None = None,
) -> Kept | None:
    """Where a board set to pause keeps `task`: the account of `row`, else of the task's last session, while that account
    is out of usage, the session's stop on it is unanswered, or the task waited to carry that session on and no resume
    has gone through since; None when nothing keeps it."""
    if not any(account.adapter for account in config.accounts):  # none starts a session, so none is kept
        return None
    if AccountPickSetting(log).get().out_of_usage is not OutOfUsage.PAUSE:
        return None
    row = row or bound_to(log, task) or ended_last(log, task)
    account = account_of(config, row)
    if row is None or account is None:
        return None
    usage = usage_of(config, state, lambda: feed, account.harness, task)
    if not has_usage(log, state, [account], usage):
        resets = resets_at(state, account, usage(account))
        at = datetime.fromtimestamp(resets).astimezone()
        until = f"{at:%a} {at.day} {at:%b %H:%M}"
        waits = f"account {account.name} is out of usage until {until} {at:%Z}, and the board pauses such a task"
        return Kept(account.harness, account.name, row.session, waits, resets, f"{account.name} reset · {until}")
    if stopped_on_limit(state, task, row) or usage_limits.paused_session(state, task) == row.session:
        return Kept(account.harness, account.name, row.session, "")
    return None


def followed_harness(
    config: Config,
    log: EventLog,
    state: Bucket,
    feed: BoardFeed,
    task: str,
    row: session_tasks.Listed | None = None,
) -> str:
    """The harness of `row`, the earlier session a start of `task` follows, else of the task's last one, so a task stays
    where its work ran; "" for the selected one. That is a task with no session, and, so that a harness switch still
    moves it, one whose harness has no account with usage left, unless the board pauses such a task (`kept`). So is one
    stopped on a limit whose row names no account, which left none to hold full."""
    row = row or bound_to(log, task) or ended_last(log, task)
    if row is None or (not row.account and stopped_on_limit(state, task, row)):
        return ""
    if kept(config, log, state, feed, task, row):
        return row.harness
    own = [account for account in config.accounts if account.harness == row.harness and account.adapter]
    usage = usage_of(config, state, lambda: feed, row.harness, task)
    return row.harness if has_usage(log, state, own, usage) else ""


def opening(config: Config, log: EventLog, state: Bucket, feed: BoardFeed) -> Callable[[str, str], str]:
    """The harness a task's `verb` start is pinned to: the one `POST /api/v1/tasks/{id}:start` names, else the one it
    follows (`followed_harness`); "" for a start that opens on whichever harness is selected then."""
    follows = config.start_sessions and opens_sessions(config)

    def on(task: str, verb: str) -> str:
        if verb == "ask":
            asked = (start_requests.waiting_of(state, task) or {}).get("start", {})
            if named := asked.get("harness"):
                return named
        if not follows or not verb or (verb in ("policy", "pick") and new_work(feed, task)):
            return ""
        return followed_harness(config, log, state, feed, task)

    return on
