"""The harness a task's start opens its session on: its launch reads it here, and so does admission, which judges that
harness's cap, pause and account room."""

from collections.abc import Callable
from functools import partial

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.sessions.account_pick import AccountChoice
from starpulse.contracts.values.store_values import SessionState
from starpulse.event_log.asks import start_requests, usage_limits
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.runtime.config.loading import Config
from starpulse.runtime.sessions.reopen import opens_sessions, shown
from starpulse.scheduler.model.full_accounts import FullAccountsSetting
from starpulse.sessions.account_pick import pick_account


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


def _has_usage(config: Config, log: EventLog, state: Bucket, feed: BoardFeed, harness: str, task: str) -> bool:
    """Whether an account of `harness` has usage left for `task`'s model: none stopped on a limit, its pool not spent,
    and not full unless Admin takes full accounts. An account at its session limit or down only makes the start wait."""
    own = [account for account in config.accounts if account.harness == harness and account.adapter]
    runs = config.harnesses.runs_on(harness, *shown(lambda: feed)(task)) if config.harnesses else None
    usage = partial(
        config.session_harnesses()[harness].account_usage,
        usage=usage_limits.usage(state),
        model=runs[0] if runs else None,
    )
    spent = (account.name for account in own if usage(account).pool)
    refusing = {*usage_limits.held(state, harness), *spent}
    return pick_account(own, refusing, usage, AccountChoice(), FullAccountsSetting(log).get()) is not None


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
    moves it, one whose session stopped on a usage limit or whose harness has no account with usage left."""
    row = row or bound_to(log, task) or ended_last(log, task)
    if row is None or stopped_on_limit(state, task, row):
        return ""
    return row.harness if _has_usage(config, log, state, feed, row.harness, task) else ""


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
