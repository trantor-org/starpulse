"""`starpulse worker board`: the Board context's writer (the lane dating) as its own process, beside
`serve`.

`board-release` is not here: the release of dependents runs in the Delivery worker (`starpulse worker pulls`).

It reads the config and the database `serve` does and meets `serve` only in the history there: this worker writes each
lane date, and `serve` takes it as the stream sends it.
`SIGTERM` stops it; `SIGHUP` re-reads the config and, as
the board and the writer are built once, only says whether a restart is needed.
"""

import argparse
import logging
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple, Protocol

from starpulse.board.adapters.display_settings import DisplaySettings, board_keeps
from starpulse.board.adapters.native import NativeBoard
from starpulse.board.application.queries.machine_tasks import MachineDeltas
from starpulse.board.application.queries.verdicts import Verdicts
from starpulse.board.bin.blocks import BoardConfig, board_built_blocks
from starpulse.board.model.board_feed import BoardFeed, LaneRecorder
from starpulse.board.model.board_feed import follow as follow_stream
from starpulse.board.model.feed.held import HeldSnapshot
from starpulse.event_log import verdict_events
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.opening import database_url
from starpulse.event_log.readmodel.changes import Changes
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.wake import StopEvent

logger = logging.getLogger(__name__)


class WriterStore(LaneRecorder, Protocol):
    """What the writer keeps its dating in (`HistoryStore`)."""

    def lane_path(self, task: str) -> list[dict]: ...


class Followers(NamedTuple):
    """What the producers above the Board announce to the feed, each a start `(feed, log, stop)` that `runtime` passes in as
    no context imports the others: the pull request projection, the runs projection with each opt-in worker's liveness,
    the scheduler's status, and each harness session's state."""

    pulls: Callable[[BoardFeed, EventLog, StopEvent], object]
    runs: Callable[[BoardFeed, EventLog, StopEvent], object]
    scheduler: Callable[[BoardFeed, EventLog, StopEvent], object]
    sessions: Callable[[BoardFeed, EventLog, StopEvent], object]


def reload(path: Path, config: BoardConfig, load: Callable[[Path | None], BoardConfig]) -> None:
    """Re-read `path`; an invalid config is logged, and a change to what the worker was built from asks for a restart."""
    try:
        new = load(path)
    except (OSError, ValueError) as exc:
        logger.error("reload: %s: %s; keeping the running config", path, exc)
        return
    if board_built_blocks(new) != board_built_blocks(config):
        logger.warning("reload: a database or board setting changed; restart the worker to apply it")
    else:
        logger.info("reload: no Board setting changed")


def start(
    config: BoardConfig,
    path: Path | None,
    base: Path,
    log: EventLog,
    stop: StopEvent,
    *,
    load: Callable[[Path | None], BoardConfig],
    assemble: Callable[..., tuple[NativeBoard, BoardFeed]],
    history_store: Callable[[BoardConfig, Path, Mapping[str, dict]], WriterStore],
    follow: Callable[[BoardFeed, StopEvent, EventLog], object],
    follow_board: Callable[..., None],
    followers: Followers,
    ready: Callable[[NativeBoard, BoardFeed], None] | None = None,
    snapshots: Changes | None = None,
    go: threading.Event | None = None,
) -> Callable[[], None]:
    """Start the Board writer's threads over `log`, each ending when `stop` is set, and return its reload. Its feed hears
    every change the snapshot draws: the rows any process writes, the machine rows, the dates, the claim refusals, the
    verdicts, and what `followers` start. `ready` is told the board and feed last, which another context in the process
    may share. With `snapshots`, the held snapshot stores its deltas there. Raises `ValueError` as `assemble` does.

    With `go`, the writer starts as a standby beside the writer it replaces: it builds the feed and the held snapshot from
    the read model, storing nothing itself. When `go` is set, which is once the old writer ended, it stores an empty
    `snapshot` delta first, so there is one writer at any instant and no rebuild between the two."""
    model = ReadModel(log.engine)
    board, feed = assemble(config, base, board_keeps(DisplaySettings(log)), model)
    store = history_store(config, base, feed.machines)
    feed.ready.set()
    feed.record_lanes(store, log)  # the lane each write makes is recorded by `serve`; the Board child places none
    board.attach(log, drawn=feed.machines)
    follow_board(config, base, board, feed, log, stop)
    held = HeldSnapshot(feed, store=None if go else snapshots)
    stop.listen(held.retire)  # a stream open tells its page the Board is stale from here until a writer stores again
    threading.Thread(
        target=held.run, args=(stop,), name="held-snapshot", daemon=True
    ).start()  # built whole, then folded
    MachineDeltas(feed, model, log).follow(stop)  # a context sharing this feed hears each machine row as a `move`

    follow(feed, stop, log)  # each row any process writes is drawn the moment it commits
    if go is not None:

        def take_over() -> None:
            go.wait()
            if stop.is_set() or snapshots is None:
                return
            held.take_over(snapshots)

        threading.Thread(target=take_over, name="board-take-over", daemon=True).start()
    verdicts = Verdicts(feed)
    follow_stream(verdicts, log, verdict_events.STREAM, verdicts.handle_entry, stop=stop)  # the verdicts
    followers.pulls(feed, log, stop)  # the pull requests, which the cards draw
    followers.runs(feed, log, stop)  # the runs and each opt-in worker's liveness
    followers.scheduler(feed, log, stop)  # the scheduler status
    followers.sessions(feed, log, stop)  # each session state a harness event changed
    if ready is not None:
        ready(board, feed)
    return lambda: reload(path, config, load)


def main(
    argv: list[str] | None,
    parser: argparse.ArgumentParser,
    *,
    discover: Callable[[Path | None], Path | None],
    load: Callable[[Path | None], BoardConfig],
    assemble: Callable[..., tuple[NativeBoard, BoardFeed]],
    history_store: Callable[[BoardConfig, Path, Mapping[str, dict]], WriterStore],
    follow: Callable[..., threading.Thread],
    follow_board: Callable[..., None],
    followers: Callable[[argparse.ArgumentParser, BoardConfig], Followers],
    hold: Callable[[threading.Event, Callable[[], None]], None],
    attach: Callable[[EventLog, Any], None] = lambda log, config: None,
) -> None:
    """Run the Board writer; `runtime` passes the collaborators it builds (`assemble`, `history_store`, the read model's
    `follow`, `followers` and `hold`), as no context imports it."""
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
            config, path, base, log, stop, load=load, assemble=assemble, history_store=history_store, follow=follow,
            follow_board=follow_board, followers=followers(parser, config),
        )  # fmt: skip
    except ValueError as exc:
        stop.set()  # `worker_board` may have started its read model follower before the start refused
        parser.exit(1, f"{exc}\n")
    hold(stop, reload_config)
    stop.set()  # a hold that returns ends the process; a test's no-op hold leaves the loops to stop here
