"""The harness a task's start opens its session on: its launch reads it here, and so does admission, which judges that
harness's cap, pause and account room."""

import time
from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.sessions.account_pick import (
    AccountChoice,
    AccountRule,
    Kept,
    OutOfUsage,
    OutWarning,
    Unopened,
)
from starpulse.contracts.values.store_values import Ability, SessionState
from starpulse.event_log.asks import start_requests, usage_limits
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import helpers, switched
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.runtime.config.loading import Config
from starpulse.runtime.sessions.reopen import has_usage, opens_sessions, running_unlisted, usage_of
from starpulse.scheduler.model.account_pick import AccountPickSetting
from starpulse.scheduler.model.harness_setting import HarnessSetting
from starpulse.scheduler.model.state import USAGE_LIMIT, SchedulerState
from starpulse.sessions import identity
from starpulse.sessions.ports.accounts import SessionRoutes
from starpulse.sessions.ports.harness import FULL_AT, Account, AccountUsage, Reach, unreset
from starpulse.views.application.commands.moves import lane_refusal


def _open(rows: list[session_tasks.Listed]) -> session_tasks.Listed | None:
    """The last of `rows`, one task's oldest binding first, that is still open."""
    return next((each for each in reversed(rows) if each.state != SessionState.ENDED), None)


def _last_ended(rows: list[session_tasks.Listed]) -> session_tasks.Listed | None:
    """The one of `rows` that ended last."""
    return max((each for each in rows if each.ended_on), key=lambda each: str(each.ended_on), default=None)


def bound_to(log: EventLog, task: str) -> session_tasks.Listed | None:
    """The session last bound to `task` whose row is still open."""
    return _open(session_tasks.listed(log.engine, task))


def account_of(config: Config, row: session_tasks.Listed | None) -> Account | None:
    """The account `row` was opened on, of those whose adapter opens sessions; None when it names none of them."""
    named = (row.harness, row.account) if row else None
    return next((each for each in config.accounts if each.adapter and (each.harness, each.name) == named), None)


def ended_last(log: EventLog, task: str) -> session_tasks.Listed | None:
    """The session of `task` that ended last."""
    return _last_ended(session_tasks.listed(log.engine, task))


def stopped_on_limit(state: Bucket, task: str, row: session_tasks.Listed) -> bool:
    """Whether `row`, a session of `task`, stopped on its account's usage limit and is still unanswered."""
    stop = usage_limits.stopped(state).get(task) or {}
    return stop.get("session") in (row.session, row.runs)


def still_runs(
    log: EventLog, routes: SessionRoutes, row: session_tasks.Listed, unlisted: Callable[[str], bool | None]
) -> bool:
    """Whether `row`'s session runs: as the adapter it was opened through says, else as `unlisted`
    (`reopen.running_unlisted`) says, else whether its harness lists it."""
    runs = routes.running(log.engine, row.session)
    return identity.live_through(unlisted)(row.runs) if runs is None else runs


def turn_done(config: Config, state: Bucket, row: session_tasks.Listed, reach: Reach) -> bool | None:
    """Whether `row`'s last turn has ended and left no background helper running, both read where `reach` finds its
    machine; None for a harness that does not say when a turn ends."""
    harnesses = config.session_harnesses()
    over = harnesses[row.harness].turn_over(row.runs, reach)
    return over and not helpers.Helpers(state, harnesses, reach).running(row.runs)


def _held_elsewhere(
    log: EventLog,
    routes: SessionRoutes,
    state: Bucket,
    feed: BoardFeed,
    task: str,
    bound: session_tasks.Listed,
    unlisted: Callable[[str], bool | None],
) -> str:
    """Who the board shows as holding `task` that a move off `bound` would take it from, else "": a running session, or
    a holder that is no session of it, as a person."""
    holder = str((feed.task(task, lean=True) or {}).get("assignee") or "")
    if holder in ("", bound.session, bound.runs) or switched.left(state, holder):
        return ""
    if session_tasks.task_of(log.engine, holder) != task:
        return holder
    rows = session_tasks.listed(log.engine, task)
    if identity.live_through(unlisted)(next((row.runs for row in rows if row.session == holder), holder)):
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
    unlisted = running_unlisted(config, log.engine, routes)
    if (
        (bound := bound_to(log, task)) is None
        or bound.harness == harness
        or not still_runs(log, routes, bound, unlisted)
    ):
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
    if holder := _held_elsewhere(log, routes, state, feed, task, bound, unlisted):
        return f"{task} is held by {holder}, so a start naming {harness} does not move it"
    if stopped_on_limit(state, task, bound):  # it takes no turn until its account resets
        return ""
    reach = partial(routes.machine_of, log.engine, accounts=config.accounts, harness=bound.harness)
    done = turn_done(config, state, bound, reach)
    if bound.state == SessionState.WORKING if done is None else not done:
        return (
            f"{task}'s session {bound.session} is at work, so a start naming {harness} does not cut it off: send it"
            " again once its turn ends"
        )
    return ""


def new_work(feed: BoardFeed, task: str) -> bool:
    """Whether `task` is Ready, so a policy's or the scheduler's start of it opens where new work does."""
    card = feed.task(task, lean=True)
    return bool(card) and card["state"] == feed.roles.ready


def resets_at(state: Bucket, account: Account, usage: AccountUsage) -> float:
    """The epoch at which `account`, out of usage, has some again."""
    windows = unreset(usage_limits.usage(state).get(account.meter, {}), time.time()).values()
    full = [usage.resets] if usage.pool else [w["resets_at"] for w in windows if w["used_percentage"] >= FULL_AT]
    return max([usage_limits.held_until(state, account.harness).get(account.name, 0.0), *full])


def _until(epoch: float) -> str:
    at = datetime.fromtimestamp(epoch).astimezone()
    return f"{at:%a} {at.day} {at:%b %H:%M}"


def _own(config: Config, harness: str) -> list[Account]:
    return [account for account in config.accounts if account.harness == harness and account.adapter]


def _live_pause(state: Bucket, harness: str) -> dict[str, Any] | None:
    """The pause of `harness` that has not run out."""
    row = SchedulerState(state).harness_holds().get(harness)
    return row if row and row["until"] > time.time() else None


def _out_until(state: Bucket, harness: str) -> float:
    """When the pause a usage limit put on all of `harness` runs out, 0 with none."""
    row = _live_pause(state, harness)
    return row["until"] if row and row["reason"] == USAGE_LIMIT else 0.0


def _for_new(choice: AccountChoice, accounts: list[Account]) -> list[Account]:
    """Those of `accounts` a new start may take: under a manual target, the target alone."""
    if choice.rule is not AccountRule.MANUAL_TARGET:
        return accounts
    return [account for account in accounts if account.name == choice.target]


def _judged(config: Config, log: EventLog, harness: str) -> list[Account]:
    """The accounts of `harness` whose usage says whether it has any left for new work. A harness the manual target is not
    on opens no new start whatever its usage, so it is judged whole."""
    accounts = _own(config, harness)
    return _for_new(AccountPickSetting(log).get(), accounts) or accounts


def _usage_left(
    config: Config, log: EventLog, state: Bucket, feed: BoardFeed, task: str, accounts: list[Account], fresh: bool
) -> bool:
    """Whether a start of `task`, `fresh` when it has had no session, may take one of `accounts`, all one harness's, as
    the starter judges their usage."""
    if not accounts or _out_until(state, accounts[0].harness):
        return False
    usage = usage_of(config, log, state, lambda: feed, accounts[0].harness, task)
    return has_usage(log, state, accounts, usage, fresh=fresh)


def _elsewhere(
    config: Config, log: EventLog, state: Bucket, feed: BoardFeed, task: str, selected: str, fresh: bool
) -> Account | None:
    """The first account with usage left of the first harness in the configured order, `selected` aside, that can start
    `task`; None when no other has any."""
    choice = AccountPickSetting(log).get()
    for harness in dict.fromkeys(account.harness for account in config.accounts if account.adapter):
        adapter = config.session_harnesses().get(harness)
        if harness == selected or adapter is None or Ability.LAUNCH not in adapter.abilities:
            continue
        if (config.harnesses and not config.harnesses.can_start(harness)) or _live_pause(state, harness):
            continue
        for account in _for_new(choice, _own(config, harness)):
            if _usage_left(config, log, state, feed, task, [account], fresh):
                return account
    return None


def _out(config: Config, log: EventLog, state: Bucket, feed: BoardFeed, task: str, harness: str, fresh: bool) -> bool:
    """Whether `harness` has accounts that open sessions and none a new start may take has usage left for `task`."""
    accounts = _judged(config, log, harness)
    return bool(accounts) and not _usage_left(config, log, state, feed, task, accounts, fresh)


def spare_harness(config: Config, log: EventLog, state: Bucket, feed: BoardFeed, task: str, selected: str) -> str:
    """The harness new work of `task` takes instead of `selected`, on a board set to switch, once `selected` has no usage
    left; "" for `selected`, as when no other harness has any."""
    if not opens_sessions(config) or AccountPickSetting(log).get().out_of_usage is not OutOfUsage.SWITCH:
        return ""
    fresh = not session_tasks.listed(log.engine, task)
    if not _out(config, log, state, feed, task, selected, fresh):
        return ""
    free = _elsewhere(config, log, state, feed, task, selected, fresh)
    return free.harness if free else ""


def new_work_harness(
    config: Config,
    log: EventLog,
    state: Bucket,
    feed: BoardFeed,
    task: str,
    selected: Callable[[], str],
) -> str:
    """The harness new work of `task` opens on: the selected one, unless it has no usage left (`spare_harness`)."""
    chosen = selected()
    return spare_harness(config, log, state, feed, task, chosen) or chosen


def opens_new_work(config: Config, log: EventLog, state: Bucket, feed: BoardFeed) -> Callable[[], str]:
    """The harness the scheduler's next pick opens on, as far as that is known before the task is."""
    return partial(new_work_harness, config, log, state, feed, "", HarnessSetting(log).get)


def out_warning(
    config: Config,
    log: EventLog,
    state: Bucket,
    feed: BoardFeed,
    selected: Callable[[], str],
    task: str,
    start: Unopened,
) -> OutWarning | None:
    """What a board set to pause says of `task`'s `start`, new work that names no harness, when the selected one it stays
    on has no usage left; None for any other start, and for one `kept` to an account of that harness. It is judged over
    the sessions bound before the start, so it answers the same once the start has opened its own."""
    if not (config.start_sessions and opens_sessions(config)) or start.named:
        return None
    if AccountPickSetting(log).get().out_of_usage is not OutOfUsage.PAUSE:
        return None
    rows = session_tasks.listed(log.engine, task)
    earlier = [row for row in rows if row.bound_on is None or row.bound_on.timestamp() < start.at]
    if earlier and not (start.verb in ("policy", "pick") and start.ready):
        return None
    harness = selected()
    row = _open(earlier) or _last_ended(earlier)
    # such a start takes that account alone, and one that waits for it is said by `kept`'s own comment
    if row and (held := kept(config, log, state, feed, task, row)) and held.harness == harness:
        return None
    if not _out(config, log, state, feed, task, harness, not earlier):
        return None
    usage = usage_of(config, log, state, lambda: feed, harness, task)
    resets, name = min(
        (max(resets_at(state, account, usage(account)), _out_until(state, harness)), account.name)
        for account in _judged(config, log, harness)
    )
    until = f" until {_until(resets)} {datetime.fromtimestamp(resets).astimezone():%Z}" if resets else ""
    if free := _elsewhere(config, log, state, feed, task, harness, not earlier):
        instead = f"To start it now, name {free.harness} on the start, whose account {free.name} has usage left."
    elif AccountPickSetting(log).get().rule is AccountRule.MANUAL_TARGET:  # another may have usage, and none takes it
        instead = "And the manual target leaves no other harness to start it on."
    else:
        instead = "And no other harness has usage left."
    text = f"{task} stays on the selected harness: {harness} account {name} is out of usage{until}. {instead}"
    return OutWarning(harness, resets, text)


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
    usage = usage_of(config, log, state, lambda: feed, account.harness, task)
    if not has_usage(log, state, [account], usage):
        resets = resets_at(state, account, usage(account))
        until = _until(resets)
        zone = f"{datetime.fromtimestamp(resets).astimezone():%Z}"
        waits = f"account {account.name} is out of usage until {until} {zone}, and the board pauses such a task"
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
    selected: str,
    row: session_tasks.Listed | None = None,
) -> str:
    """The harness of `row`, the earlier session a start of `task` follows, else of the task's last one, so a task stays
    where its work ran; "" for the `selected` one. That is, so that a harness switch still moves it, a task whose harness
    has no account with usage left, unless the board pauses such a task (`kept`), and one stopped on a limit whose row
    names no account, which left none to hold full. A task with no session is new work (`spare_harness`)."""
    row = row or bound_to(log, task) or ended_last(log, task)
    if row is None:
        return spare_harness(config, log, state, feed, task, selected)
    if not row.account and stopped_on_limit(state, task, row):
        return ""
    if kept(config, log, state, feed, task, row):
        return row.harness
    usage = usage_of(config, log, state, lambda: feed, row.harness, task)
    return row.harness if has_usage(log, state, _own(config, row.harness), usage) else ""


def opening(config: Config, log: EventLog, state: Bucket, feed: BoardFeed) -> Callable[[str, str], str]:
    """The harness a task's `verb` start is pinned to: the one `POST /api/v1/tasks/{id}:start` names, else the one it
    follows (`followed_harness`), or for new work the one it takes instead of the selected harness (`spare_harness`); ""
    for a start that opens on whichever harness is selected then."""
    follows = config.start_sessions and opens_sessions(config)
    selected = HarnessSetting(log).get

    def on(task: str, verb: str) -> str:
        if verb == "ask":
            asked = (start_requests.waiting_of(state, task) or {}).get("start", {})
            if named := asked.get("harness"):
                return named
        if not follows or not verb:
            return ""
        if verb in ("policy", "pick") and new_work(feed, task):
            return spare_harness(config, log, state, feed, task, selected())
        return followed_harness(config, log, state, feed, task, selected())

    return on
