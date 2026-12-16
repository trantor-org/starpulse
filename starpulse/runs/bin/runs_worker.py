"""`starpulse worker runs`: the Runs context (the run adapters no opt-in worker runs, and the pushed-runs follower) as its own process, beside
`serve`.

It reads the config and the history database `serve` does and meets `serve` only in the event log: the workflows each
adapter reports are kept there (`starpulse.runs.application.queries.projection`) for the page. What a restart must keep is in
that log and the event log (the pushed runs and their step graphs), so a new process resumes where the last
stopped and drops or repeats no run entry. `SIGTERM` stops it; `SIGHUP` re-reads the config and, as the adapters are
built once, only says whether a restart is needed.
"""

import argparse
import logging
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from starpulse.board.model.board_feed import follow
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.opening import database_url
from starpulse.event_log.wake import StopEvent
from starpulse.runs.adapters.outbound.run_history import import_state, record
from starpulse.runs.adapters.outbound.run_history import pushed as kept_pushed
from starpulse.runs.application.queries.projection import Publisher, drop_unnamed
from starpulse.runs.application.queries.push_runs import PUSHED_INSTANCE, RETENTION, PushRuns
from starpulse.runs.bin.blocks import RunsConfig, runs_built_blocks
from starpulse.runs.model import opt_in, run_events

logger = logging.getLogger(__name__)


def reload(path: Path, config: RunsConfig, load: Callable[[Path | None], RunsConfig]) -> None:
    """Re-read `path`; an invalid config is logged, and a change to what the worker was built from asks for a restart."""
    try:
        new = load(path)
    except (OSError, ValueError) as exc:
        logger.error("reload: %s: %s; keeping the running config", path, exc)
        return
    if runs_built_blocks(new) != runs_built_blocks(config):
        logger.warning("reload: a runs, database or board setting changed; restart the worker to apply it")
    else:
        logger.info("reload: no Runs setting changed")


def start(
    config: RunsConfig,
    path: Path | None,
    base: Path,
    log: EventLog,
    stop: StopEvent,
    *,
    load: Callable[[Path | None], RunsConfig],
    adapters: Any,
    worker_board: Callable[..., tuple[object, Any]],
    state: Bucket,
) -> Callable[[], None]:
    """Start the loops of the Runs context over `log`, each ending when `stop` is set, and return their reload.
    `adapters` are the `(instance, adapter)` pairs this context follows. Raises `ValueError` as `worker_board` does."""
    _, feed = worker_board(config, base, log, stop)
    publisher = Publisher(state, partial(record, log))
    # An instance the config no longer names keeps its last report in the bucket until dropped here.
    for instance in drop_unnamed(state, {PUSHED_INSTANCE, *(i.name for i in config.runs)}):
        logger.warning("runs: dropped the kept workflows of %s: the config no longer names it", instance)
    # each instance's current report enters the Run History once, before an adapter reports again; no later report does
    for instance in import_state(log.engine, state, {i.name: i.start_url or "" for i in config.runs}, time.time()):
        logger.info("runs: imported the kept workflows of %s into the Run History", instance)
    pushed = PushRuns(
        publisher.runs(PUSHED_INSTANCE, feed.runs(PUSHED_INSTANCE)), RETENTION, kept=kept_pushed(log.engine)
    )
    pushed.drop_unconfigured({*(p.name for p in config.producers), *(i.name for i in config.runs)})
    publisher.on_listing(pushed.prune)
    for instance, adapter in adapters:
        adapter.follow(instance.url, publisher.runs(instance.name, feed.runs(instance.name)), log)
    follow(pushed, log, run_events.STREAM, pushed.handle_entry, stop=stop)
    return lambda: reload(path, config, load)


def main(
    argv: list[str] | None,
    parser: argparse.ArgumentParser,
    *,
    discover: Callable[[Path | None], Path | None],
    load: Callable[[Path | None], RunsConfig],
    run_adapters: Callable[[argparse.ArgumentParser, RunsConfig], Any],
    worker_board: Callable[..., tuple[object, Any]],
    state_bucket: Callable[[RunsConfig], Bucket],
    hold: Callable[[threading.Event, Callable[[], None]], None],
    relay: Callable[[EventLog, Any], None] = lambda log, config: None,
) -> None:
    """Run the Runs worker; `runtime` passes the collaborators it builds (`run_adapters`, `worker_board`,
    `state_bucket` and `hold`), as no context imports it."""
    args = parser.parse_args(argv)
    path = discover(args.config)
    try:
        config = load(path)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{path}: {exc}\n")
    base = path.parent if path else Path.cwd()
    adapters = opt_in.followed_by(run_adapters(parser, config), None)
    log = EventLog(database_url(config.database_url, base))
    relay(log, config)
    stop = StopEvent()
    try:
        reload_config = start(
            config,
            path,
            base,
            log,
            stop,
            load=load,
            adapters=adapters,
            worker_board=worker_board,
            state=state_bucket(config),
        )
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    hold(stop, reload_config)
