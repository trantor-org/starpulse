"""The followers the Board writer starts on its feed for the producers above the Board: `board_worker` imports none of them."""

import threading
from collections.abc import Mapping, Sequence

from starpulse.board.bin.board_worker import Followers
from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions.planned_stops import PlannedStops
from starpulse.event_log.sessions.unreached import Unreached
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.store import run_errors
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.pulls.adapters.inbound.delivery import Projected as PullsProjected
from starpulse.runs.application.queries import stored_jobs
from starpulse.runs.application.queries.run_deltas import RunDeltas
from starpulse.scheduler.adapters.remote import follow_status
from starpulse.sessions.ports.harness import Account, SessionHarness
from starpulse.sessions.states import SessionChanges, SessionStates
from starpulse.views.application.queries.jobs_read import JobRows


def feed_followers(
    state: Bucket, harnesses: Mapping[str, SessionHarness], accounts: Sequence[Account] = ()
) -> Followers:
    """The pulls, runs, scheduler and sessions followers; the runs one publishes each run event and each change of the
    run errors, and the sessions one reads each session through its adapter in `harnesses`, on `accounts`."""

    def pulls(feed: BoardFeed, log: EventLog, stop: StopEvent) -> None:
        PullsProjected(state, feed).follow(stop)

    def runs(feed: BoardFeed, log: EventLog, stop: StopEvent, stored: threading.Event | None) -> None:
        RunDeltas(feed, log, JobRows(feed, stored_jobs, stored)).follow(stop)  # each run event, as the row of its job
        errors = (stop, feed.errors_changed, "runs: the errors were not read", run_errors.ROWS)
        threading.Thread(target=log.run_on_wake, args=errors, name="run-errors", daemon=True).start()

    def sessions(feed: BoardFeed, log: EventLog, stop: StopEvent) -> None:
        stops, unreached = PlannedStops(state), Unreached(state)
        states = SessionStates(log.engine, harnesses, stops.all, accounts, unreached.reasons)
        changes = SessionChanges(states, log, feed.publish)
        changes.follow(stop)
        stops.follow(stop, changes.replan)
        unreached.follow(stop, changes.reached)

    return Followers(
        pulls=pulls,
        runs=runs,
        scheduler=lambda feed, log, stop: follow_status(log, state, feed, stop),
        sessions=sessions,
    )
