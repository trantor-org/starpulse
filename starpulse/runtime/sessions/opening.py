"""The harness a task's start opens its session on: its launch reads it here, and so does admission, which judges that
harness's cap, pause and account room."""

import time
from collections.abc import Callable, Sequence
from datetime import datetime
from functools import partial

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.sessions.account_pick import AccountChoice, Kept, OutOfUsage
from starpulse.contracts.values.store_values import SessionState
from starpulse.event_log.asks import start_requests, usage_limits
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.runtime.config.loading import Config
from starpulse.runtime.sessions.reopen import opens_sessions, shown
from starpulse.scheduler.model.account_pick import AccountPickSetting
from starpulse.scheduler.model.full_accounts import FullAccountsSetting
from starpulse.sessions.account_pick import pick_account
from starpulse.sessions.ports.harness import FULL_AT, Account, AccountUsage, unreset


def bound_to(log: EventLog, task: str) -> session_tasks.Listed | None:
    """The session last bound to `task` whose row is still open."""
    open_rows = [each for each in session_tasks.listed(log.engine, task) if each.state != SessionState.ENDED]
    return open_rows[-1] if open_rows else None


def ended_last(log: EventLog, task: str) -> session_tasks.Listed | None:
    """The session of `task` that ended last."""
    rows = [each for each in session_tasks.listed(log.engine, task) if each.ended_on]
    return max(rows, key=lambda each: str(each.ended_on), default=None)


def stopped_on_limit(state: Bucket, task: str, row: session_tasks.Listed) -> bool:
    """Whether `row`, a session of `task`, stopped on its account's usage limit and is still unanswered."""
    stop = usage_limits.stopped(state).get(task) or {}
    return stop.get("session") in (row.session, row.runs)


def new_work(feed: BoardFeed, task: str) -> bool:
    """Whether `task` is Ready, so a policy's or the scheduler's start of it takes the selected harness."""
    card = feed.task(task, lean=True)
    return bool(card) and card["state"] == feed.roles.ready


def _usage_of(
    config: Config, state: Bucket, feed: BoardFeed, harness: str, task: str
) -> Callable[[Account], AccountUsage]:
    """What an account of `harness` reports for the model `task` runs on."""
    runs = config.harnesses.runs_on(harness, *shown(lambda: feed)(task)) if config.harnesses else None
    return partial(
        config.session_harnesses()[harness].account_usage,
        usage=usage_limits.usage(state),
        model=runs[0] if runs else None,
    )


def _has_usage(
    log: EventLog, state: Bucket, accounts: Sequence[Account], usage: Callable[[Account], AccountUsage]
) -> bool:
    """Whether one of `accounts`, all one harness's, has usage left: not stopped on a limit, its pool not spent, and not
    full unless Admin takes full accounts. An account at its session limit or down only makes the start wait."""
    if not accounts:
        return False
    spent = (account.name for account in accounts if usage(account).pool)
    refusing = {*usage_limits.held(state, accounts[0].harness), *spent}
    return pick_account(accounts, refusing, usage, AccountChoice(), FullAccountsSetting(log).get()) is not None


def _resets(state: Bucket, account: Account, usage: AccountUsage) -> float:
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
    named = (row.harness, row.account) if row else None
    account = next((each for each in config.accounts if each.adapter and (each.harness, each.name) == named), None)
    if row is None or account is None:
        return None
    usage = _usage_of(config, state, feed, account.harness, task)
    if not _has_usage(log, state, [account], usage):
        at = datetime.fromtimestamp(_resets(state, account, usage(account))).astimezone()
        until = f"{at:%a} {at.day} {at:%b %H:%M %Z}"
        waits = f"account {account.name} is out of usage until {until}, and the board pauses such a task"
        return Kept(account.harness, account.name, row.session, waits)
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
    return row.harness if _has_usage(log, state, own, _usage_of(config, state, feed, row.harness, task)) else ""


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
