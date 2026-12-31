"""The harness a task's start opens its session on, whose cap, pause and account room admit it, and the reads of a task's
earlier sessions its resume chooses that harness from."""

from collections.abc import Callable

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.values.store_values import SessionState
from starpulse.event_log.asks import start_requests, usage_limits
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import switched
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.runtime.config.loading import Config
from starpulse.runtime.sessions.long_pause import outlived
from starpulse.runtime.sessions.reopen import opens_sessions
from starpulse.sessions import identity

#: The starts the task actor sends through its resume, which can reopen a chat on the harness that holds it.
_RESUMES = frozenset({"resume", "revive", "restart", "limit"})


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


def opening(config: Config, log: EventLog, state: Bucket, feed: BoardFeed) -> Callable[[str, str], str]:
    """The harness a task's `verb` start is pinned to: the one `POST /api/v1/tasks/{id}:start` names, else that of the
    chat a resume reopens; "" for a start that opens on whichever harness is selected then."""
    adapters = config.session_harnesses()
    reopens = config.start_sessions and opens_sessions(config)

    def reopened(task: str) -> str | None:
        """The harness whose chat a resume of `task` reopens; None when its session is a new one."""
        if row := bound_to(log, task):
            if stopped_on_limit(state, task, row):
                return None  # its resume moves the task off that account
        else:
            row = ended_last(log, task)
            if row is None or identity.current().live(row.runs):
                return None
        if switched.left(state, row.session) or switched.left(state, row.runs):
            return None
        if adapters[row.harness].turn_over(row.runs) is None:
            return None  # it takes messages in its inbox, so no chat of its harness is reopened
        lane = (feed.task(task, lean=True) or {}).get("state")
        if outlived(log.engine, feed.roles, task, lane, row, config.session.fresh_after_s):
            return None
        return row.harness

    def on(task: str, verb: str) -> str:
        if verb == "ask":
            return (start_requests.waiting_of(state, task) or {}).get("start", {}).get("harness") or ""
        if verb in _RESUMES and reopens:
            return reopened(task) or ""
        return ""

    return on
