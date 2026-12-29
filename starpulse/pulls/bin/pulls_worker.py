"""`starpulse worker pulls`: the Pulls context as its own process, beside `serve`.

It is the pull request store's projection from the machine events and the webhook deliveries, the task actor and the
release of dependents. It reads the config and the history database `serve` does and meets `serve` only in the event log
(`starpulse.pulls.adapters.inbound.delivery`): it keeps the pull request projection in a key-value bucket and counts the actor's metrics, which the intake receiver serves. `SIGTERM` stops it; `SIGHUP` re-reads the config and, when a Delivery setting changed, rebuilds the
loops in the same process.
"""

import argparse
import logging
import os
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log.database.opening import database_url
from starpulse.event_log.log import changes
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.store import StaleVersion
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.pulls.adapters.inbound.delivery import (
    Projected,
    Publisher,
    announce_saves,
    follow_events,
    publish_after_turns,
)
from starpulse.pulls.adapters.outbound.pull_events import JOBS_STREAM, MACHINE_STREAM, RecordProjection
from starpulse.pulls.adapters.outbound.pull_links import PullLinks
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.pulls.bin.blocks import PullsConfig, pulls_delivery_blocks, pulls_fixed_blocks
from starpulse.pulls.model.pins import Pins
from starpulse.pulls.ports.forge import ForgeFields

if TYPE_CHECKING:
    from starpulse.board import NativeBoard

logger = logging.getLogger(__name__)


class Delivery:
    """The Delivery loops of one config, taken down and built again in this process when a reload changes them."""

    def __init__(
        self,
        config: PullsConfig,
        board: NativeBoard,
        feed: BoardFeed,
        log: EventLog,
        pulls: PullStore,
        pins: Pins,
        start_delivery: Callable[..., tuple[Any, Callable[[], None] | None]],
        *,
        state: Bucket,
        forge_fields: ForgeFields,
    ) -> None:
        self._config = config
        self._forge_fields = forge_fields
        self._state = state
        self._built = (board, feed, log, pulls, pins)
        self._start_delivery = start_delivery
        self._stop = StopEvent()
        #: The task actor of the running loops, None while none runs.
        self._actor: Any = None
        #: `RecordProjection`'s times of the events it did not save, kept across a rebuild of the loops.
        self._unsaved: dict[tuple[str, int], float] = {}

    def start(self) -> None:
        """Start the loops of the running config, each ending when `stop` is called. Raises `ValueError` as
        `start_delivery` does."""
        board, feed, log, pulls, pins = self._built
        self._stop = stop = StopEvent()
        try:
            actor, projected = self._start_delivery(
                self._config,
                board,
                feed,
                log,
                pulls,
                pins,
                stop,
                after_project=Publisher(self._state, feed).publish,
                state=self._state,
            )
        except ValueError:
            stop.set()
            raise
        if projected:
            projection = RecordProjection(pulls, feed, projected, self._unsaved, forge=self._forge_fields)
            handlers = {MACHINE_STREAM: projection.handle, JOBS_STREAM: projection.handle_job}
            follow_events(log, feed, handlers, stop)
        self._actor = actor
        if actor:
            publish_after_turns(actor.publish, stop, actor.turned)

    def stop(self) -> None:
        self._stop.set()
        self._actor = None

    def merge_received(self, received_at: float) -> None:
        """Hand a merge webhook's write to the running task actor (`TaskActor.merge_received`); none running drops it,
        as the next actor reads the save's entry from its consumer."""
        if actor := self._actor:
            actor.merge_received(received_at)

    def turn_end(self, stop: dict[str, Any]) -> dict[str, Any]:
        """The running task actor's answer to a turn end (`TaskActor.turn_end`); declared when none runs."""
        actor = self._actor
        return actor.turn_end(stop) if actor else {"declared": True}

    def reload(self, path: Path, load: Callable[[Path | None], PullsConfig]) -> None:
        """Re-read `path`. An invalid config is logged and the running loops kept; a changed Delivery block takes them
        down and builds them again from the new config, and one the new config cannot build leaves the old config's
        loops running again."""
        try:
            new = load(path)
        except (OSError, ValueError) as exc:
            logger.error("reload: %s: %s; keeping the running config", path, exc)
            return
        if pulls_fixed_blocks(new) != pulls_fixed_blocks(self._config):
            logger.warning("reload: the database or board changed; restart the worker to apply it")
        if pulls_delivery_blocks(new) == pulls_delivery_blocks(self._config):
            logger.info("reload: no Delivery setting changed")
            return
        logger.info("reload: a Delivery setting changed; rebuilding the loops")
        running = self._config
        self.stop()
        self._config = new
        try:
            self.start()
        except ValueError as exc:
            logger.error("reload: %s; keeping the running config", exc)
            self._config = running
            self.start()


def start(
    config: PullsConfig,
    path: Path | None,
    base: Path,
    log: EventLog,
    stop: StopEvent,
    *,
    load: Callable[[Path | None], PullsConfig],
    worker_board: Callable[..., tuple[NativeBoard, BoardFeed]],
    history_store: Callable[[PullsConfig, Path, Mapping[str, dict]], Any],
    start_delivery: Callable[..., tuple[Any, Callable[[], None] | None]],
    pins_of: Callable[..., Pins],
    pull_store: Callable[[Engine], PullStore],
    ingest: Callable[[EventLog], Any],
    forge_fields: ForgeFields,
    go: threading.Event | None = None,
    prepared: Callable[[], None] | None = None,
    state: Bucket,
    saved: Bucket,
    intake_receiver: Callable[..., None] | None = None,
    intake_check: Callable[[PullsConfig, EventLog], None] | None = None,
) -> Callable[[], None]:
    """Start the Delivery loops over `log`, each ending when `stop` is set, and return their reload. Raises
    `ValueError` as `worker_board` and `start_delivery` do. A standby start (`go`) folds its replica read-only, calls
    `prepared`, and starts no loop and saves no record until `go` is set, so its predecessor's actor has ended first;
    it raises `intake_check`'s `ValueError` before `prepared`, so a predecessor is not ended for a receiver that cannot
    open."""
    loops: list[Delivery] = []

    def halt() -> None:
        for running in loops:
            running.stop()

    # ahead of every other listener of `stop`: each runs after the ones registered before it, and a reader's close can wait
    # on a gone bus while the task actor, not yet told to stop, faults the task it is reading
    stop.listen(halt)
    board, feed = worker_board(config, base, log, stop)
    # the task actor records the lane of each write it makes under its own name; the placements of the Board are `serve`'s
    feed.record_lanes(history_store(config, base, feed.machines), log)
    # the pull request answers the pins read: the Board's checkpoint no longer holds them
    Projected(state, feed).restore()
    if go is not None:
        if intake_check is not None:
            intake_check(config, log)
        if prepared is not None:
            prepared()
        stop.listen(go.set)  # a stop during the wait ends it
        if not stop.is_set():
            go.wait()
        if stop.is_set():
            return lambda: None
    store = pull_store(log.engine)
    pins = pins_of(lambda: feed.pull_answers().get("pins", {}), pulls=store)
    store.keep_lookups()  # this worker makes every save, so a lookup of an old record stays current until it is saved
    store.keep_listings()  # and so does the list of the old ones: the stored unfiltered list reads them once
    announce_saves(store, saved, stop)  # each save's key, in the `saved` bucket
    delivery = Delivery(config, board, feed, log, store, pins, start_delivery, state=state, forge_fields=forge_fields)
    if intake_receiver:  # a delivery writes the record of a pull request a task links and drops the rest; no `github` table retires its consumers
        links = PullLinks(feed)
        intake_receiver(
            config,
            log,
            stop,
            store,
            ingest(log),
            links,
            delivery.merge_received,
            lambda: log.publish(changes.CHECKS, {}),  # the actor's consumer holds it while no actor runs
            machines=feed.machines,
            board=board,
            tasks_for=links.tasks_for,
            turn_end=delivery.turn_end,
        )
    loops.append(delivery)
    delivery.start()
    if stop.is_set():  # `listen` does not call for a stop already set, and a stop during `start` met the old loops
        delivery.stop()
    return lambda: delivery.reload(path, load)


def main(
    argv: list[str] | None,
    parser: argparse.ArgumentParser,
    *,
    discover: Callable[[Path | None], Path | None],
    load: Callable[[Path | None], PullsConfig],
    worker_board: Callable[..., tuple[NativeBoard, BoardFeed]],
    history_store: Callable[[PullsConfig, Path, Mapping[str, dict]], Any],
    start_delivery: Callable[..., tuple[Any, Callable[[], None] | None]],
    buckets: Callable[[PullsConfig], tuple[Bucket, Bucket]],
    hold: Callable[[threading.Event, Callable[[], None]], None],
    pins_of: Callable[..., Pins],
    pull_store: Callable[[Engine], PullStore],
    ingest: Callable[[EventLog], Any],
    forge_fields: ForgeFields,
    attach: Callable[[EventLog, Any], None] = lambda log, config: None,
    go: threading.Event | None = None,
    prepared: Callable[[], None] | None = None,
    kept: Callable[[Bucket], None] | None = None,
    started: Callable[[Bucket], None] | None = None,
    intake_receiver: Callable[..., None] | None = None,
    intake_check: Callable[[PullsConfig, EventLog], None] | None = None,
) -> None:
    """Run the Delivery worker; `runtime` passes the collaborators it builds, as no context imports it."""
    args = parser.parse_args(argv)
    path = discover(args.config)
    try:
        config = load(path)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{path}: {exc}\n")
    base = path.parent if path else Path.cwd()
    log = EventLog(database_url(config.database_url, base))
    attach(log, config)
    stop = StopEvent()
    state, saved = buckets(config)
    if kept is not None:
        kept(state)
    try:
        reload_config = start(
            config,
            path,
            base,
            log,
            stop,
            load=load,
            worker_board=worker_board,
            history_store=history_store,
            start_delivery=start_delivery,
            pins_of=pins_of,
            pull_store=pull_store,
            ingest=ingest,
            go=go,
            prepared=prepared,
            state=state,
            saved=saved,
            intake_receiver=intake_receiver,
            intake_check=intake_check,
            forge_fields=forge_fields,
        )
    except ValueError as exc:
        stop.set()  # `worker_board` may have started its read model follower before the start refused
        parser.exit(1, f"{exc}\n")
    except (OperationalError, StaleVersion) as exc:  # a write the old worker still held during a reload
        stop.set()
        if isinstance(exc, OperationalError) and "locked" not in str(exc.orig):
            raise
        parser.exit(os.EX_TEMPFAIL, f"the store was busy: {exc}\n")
    if started is not None:
        started(state)  # after a standby's go, so a prepared replacement does not read as the running actor
    hold(stop, reload_config)
    stop.set()  # a hold that returns ends the process; a test's no-op hold leaves the loops to stop here
