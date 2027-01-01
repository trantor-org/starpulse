"""`starpulse worker scheduler`: the Scheduler context (the capacity sampler and the dispatch loop) as its own process,
beside `serve`.

It reads the config `serve` does and meets `serve` only in the event log's store and the `state` bucket
(`starpulse.scheduler.adapters.remote`): it keeps the status the page strip draws and wakes on the settings `serve`
writes. What a restart must keep (a task's one start, a harness's pause, the switch) is in those, so a new process
resumes where the last stopped. `SIGTERM` stops it; `SIGHUP` re-reads the config and rebuilds the runtime in the same
process when a Scheduler setting changed.
"""

import argparse
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log.database.opening import database_url
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.scheduler.adapters.remote import follow_wakes, publisher
from starpulse.scheduler.adapters.runtime import Runtime
from starpulse.scheduler.bin.blocks import SchedulerConfig, scheduler_fixed_blocks, scheduler_live_blocks
from starpulse.scheduler.bin.scheduler_service import start_scheduler
from starpulse.sessions.ports.harness import NO_MACHINE, Reach

if TYPE_CHECKING:
    from starpulse.board import NativeBoard

logger = logging.getLogger(__name__)

FIRST_PASS_S = 120.0  # the hang guard on `start`'s wait for the loop's first tick

#: Makes the reader of the host's CPU and memory use, which leaves out the control groups it is given.
HostProbe = Callable[[Sequence[str]], Callable[[], Mapping[Any, float]]]


class Scheduler:
    """The runtime of one config, taken down and built again in this process when a reload changes it."""

    def __init__(
        self,
        config: SchedulerConfig,
        feed: BoardFeed,
        log: EventLog,
        *,
        probe: HostProbe,
        state: Bucket,
        delivered: Callable[[EventLog, Mapping[str, Any]], bool],
        rooms: Callable[..., Callable[[], bool]] = lambda *_: lambda: True,
        ends: Callable[..., Callable[[str, str], bool] | None] = lambda config, log: None,
        opens: Callable[..., Callable[[], str] | None] = lambda config, log, state, feed: None,
        reach: Callable[..., Reach] = lambda config, log: NO_MACHINE,
    ) -> None:
        self._config = config
        self._state = state
        self._delivered = delivered
        self._rooms = rooms
        self._ends = ends
        self._opens = opens
        self._reach = reach
        self._built = (feed, log)
        self._probe = probe
        self._stop = StopEvent()
        self._wakes = threading.Event()
        self.runtime: Runtime | None = None

    def start(self) -> None:
        """Start the sampler and the loop of the running config, each ending when `stop` is called, and wake the loop
        for each setting `serve` writes."""
        feed, log = self._built
        self._stop = stop = StopEvent()
        self.runtime = start_scheduler(
            self._config,
            feed,
            log,
            stop,
            probe=self._probe(self._config.scheduler.cpu_excluded_groups),
            publish=publisher(log, self._state, feed, stop=stop),
            state=self._state,
            delivered=self._delivered,
            rooms=self._rooms,
            ends=self._ends,
            opens=self._opens,
            reach=self._reach,
        )
        follow_wakes(self._state, self._wake, stop, self._failed)

    def _failed(self) -> None:
        runtime = self.runtime
        if runtime is not None and runtime.loop is not None:
            runtime.loop.note_failed()

    def _wake(self) -> None:
        runtime = self.runtime
        if runtime is None:
            return
        if runtime.loop is not None:
            runtime.loop.wake()
        runtime.push_status()

    def stop(self) -> None:
        self._stop.set()
        if self.runtime is not None and self.runtime.loop is not None:
            self.runtime.loop.wake()  # the loop looks at `stop` between events

    def reload(self, path: Path, load: Callable[[Path | None], SchedulerConfig]) -> None:
        """Re-read `path`. An invalid config is logged and the running one kept; a changed Scheduler block takes the
        runtime down and builds it again from the new config."""
        try:
            new = load(path)
        except (OSError, ValueError) as exc:
            logger.error("reload: %s: %s; keeping the running config", path, exc)
            return
        if scheduler_fixed_blocks(new) != scheduler_fixed_blocks(self._config):
            logger.warning("reload: the database or board changed; restart the worker to apply it")
        if scheduler_live_blocks(new) == scheduler_live_blocks(self._config):
            logger.info("reload: no Scheduler setting changed")
            return
        logger.info("reload: a Scheduler setting changed; rebuilding the runtime")
        self.stop()
        self._config = new
        self.start()


def start(
    config: SchedulerConfig,
    path: Path | None,
    base: Path,
    log: EventLog,
    stop: StopEvent,
    *,
    load: Callable[[Path | None], SchedulerConfig],
    worker_board: Callable[..., tuple[NativeBoard, BoardFeed]],
    probe: HostProbe,
    delivered: Callable[[EventLog, Mapping[str, Any]], bool],
    rooms: Callable[..., Callable[[], bool]],
    ends: Callable[..., Callable[[str, str], bool] | None] = lambda config, log: None,
    opens: Callable[..., Callable[[], str] | None] = lambda config, log, state, feed: None,
    reach: Callable[..., Reach] = lambda config, log: NO_MACHINE,
    state: Bucket,
) -> Callable[[], None]:
    """Start the sampler and the dispatch loop over `log` and return their reload once the loop has ticked once, so
    nothing started after this competes with that pass; the threads end when `stop` is set.
    Raises `ValueError` as `worker_board` does."""
    _, feed = worker_board(config, base, log, stop)
    scheduler = Scheduler(
        config,
        feed,
        log,
        probe=probe,
        state=state,
        delivered=delivered,
        rooms=rooms,
        ends=ends,
        opens=opens,
        reach=reach,
    )
    stop.listen(scheduler.stop)  # before `start`, so a start that raises after its threads began ends them too
    scheduler.start()
    if stop.is_set():  # set during `start`, which makes the scheduler's own stop afresh
        scheduler.stop()
    if scheduler.runtime is not None and scheduler.runtime.loop is not None:
        _await_first_pass(scheduler.runtime.loop.first_pass, stop)
    return lambda: scheduler.reload(path, load)


def _await_first_pass(first_pass: threading.Event, stop: StopEvent) -> None:
    stop.listen(first_pass.set)
    try:
        if not stop.is_set() and not first_pass.wait(FIRST_PASS_S):
            logger.warning("StarPulse: the scheduler's first pass is still running after %.0f s", FIRST_PASS_S)
    finally:
        stop.unlisten(first_pass.set)


def main(
    argv: list[str] | None,
    parser: argparse.ArgumentParser,
    *,
    discover: Callable[[Path | None], Path | None],
    load: Callable[[Path | None], SchedulerConfig],
    worker_board: Callable[..., tuple[NativeBoard, BoardFeed]],
    hold: Callable[[threading.Event, Callable[[], None]], None],
    probe: HostProbe,
    delivered: Callable[[EventLog, Mapping[str, Any]], bool],
    rooms: Callable[..., Callable[[], bool]],
    state_bucket: Callable[[SchedulerConfig], Bucket],
    ends: Callable[..., Callable[[str, str], bool] | None] = lambda config, log: None,
    opens: Callable[..., Callable[[], str] | None] = lambda config, log, state, feed: None,
    reach: Callable[..., Reach] = lambda config, log: NO_MACHINE,
    attach: Callable[[EventLog, Any], None] = lambda log, config: None,
) -> None:
    """Run the Scheduler worker; `runtime` passes the collaborators it builds, as no context imports it."""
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
    try:
        reload_config = start(
            config,
            path,
            base,
            log,
            stop,
            load=load,
            worker_board=worker_board,
            probe=probe,
            delivered=delivered,
            rooms=rooms,
            ends=ends,
            opens=opens,
            reach=reach,
            state=state_bucket(config),
        )
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    hold(stop, reload_config)
