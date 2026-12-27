"""The followers the Board writer starts on its feed for the producers above the Board: `board_worker` imports none of them."""

from collections.abc import Mapping, Sequence
from types import ModuleType

from starpulse.board.bin.board_worker import Followers
from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.wake import StopEvent
from starpulse.pulls.adapters.inbound.delivery import Projected as PullsProjected
from starpulse.runs.application.queries.projection import Projected as RunsProjected
from starpulse.runs.application.queries.run_deltas import RunDeltas
from starpulse.runs.model import opt_in
from starpulse.runs.model.config import RunsInstance
from starpulse.scheduler.adapters.remote import follow_status
from starpulse.sessions.ports.harness import SessionHarness
from starpulse.sessions.states import SessionChanges, SessionStates


def feed_followers(
    adapters: Sequence[tuple[RunsInstance, ModuleType]], state: Bucket, harnesses: Mapping[str, SessionHarness]
) -> Followers:
    """The pulls, runs, scheduler and sessions followers; the runs one watches the liveness of each opt-in worker in
    `adapters`, and the sessions one reads each session through its adapter in `harnesses`."""
    opted_in = [instance.name for instance, adapter in adapters if opt_in.worker_of(adapter)]

    def pulls(feed: BoardFeed, log: EventLog, stop: StopEvent) -> None:
        PullsProjected(state, feed).follow(stop)

    def runs(feed: BoardFeed, log: EventLog, stop: StopEvent) -> None:
        RunDeltas(feed, log).follow(stop)  # each run event the Run History takes, as a change of its job
        RunsProjected(state, feed, {name: opt_in.Liveness(state, name) for name in opted_in}).follow(stop)

    def sessions(feed: BoardFeed, log: EventLog, stop: StopEvent) -> None:
        SessionChanges(SessionStates(log.engine, harnesses), log, feed.publish).follow(stop)

    return Followers(
        pulls=pulls,
        runs=runs,
        scheduler=lambda feed, log, stop: follow_status(log, state, feed, stop),
        sessions=sessions,
    )
