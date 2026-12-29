"""The figures the `contexts` worker draws at each scrape of its `/metrics`: what the store, the board and NATS hold."""

import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from starpulse.board.adapters.flow_aggregates import metrics_of as flow_aggregates_metrics_of
from starpulse.board.adapters.native import docs as native_docs
from starpulse.board.adapters.native.board import board_folder
from starpulse.board.adapters.native.doc_index import DocIndex
from starpulse.bridge.following import down_incidents
from starpulse.bridge.following.requests import metrics_of as bridge_metrics_of
from starpulse.event_log.database.opening import database_url
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.metrics.child_cpu import metrics_of as child_cpu_metrics_of
from starpulse.event_log.metrics.follower_lag import metrics_of as follower_lag_metrics_of
from starpulse.event_log.metrics.outbox_metrics import depth as outbox_depth
from starpulse.machine_engine.model.transitions import Table
from starpulse.pulls.adapters.outbound.pulls import StoredPulls
from starpulse.runtime.collaborators import buckets
from starpulse.runtime.collaborators.assembly import intake_metrics
from starpulse.runtime.config.loading import Config
from starpulse.scheduler.adapters.exposition import autopilot_exposition, incident_hold_exposition
from starpulse.views.adapters.outbound import board_flow, slice_outliers
from starpulse.views.adapters.outbound.pull_metrics import open_pulls_exposition
from starpulse.views.adapters.outbound.storage_metrics import SCRAPE_CACHE_S, Held, docs_exposition, storage_exposition

__all__ = ["figures"]

logger = logging.getLogger(__name__)


def _board_text(config: Config, feed: Any, store: Any) -> str:
    """The open tasks' figures of `feed`, none naming a task."""
    roles = feed.roles
    cards = feed.scheduled_tasks()
    # read together: each statement releases the interpreter, and one for each dependency held a scrape for seconds
    known = feed.titled({dep for card in cards for dep in card["dependencies"]})

    def never_done(task: str) -> bool:
        return task not in known and feed.placement(task)[2] is None  # an archived one is finished

    paths = store.lane_paths([card["id"] for card in cards])
    ready_lane = config.scheduler.eligible_lane(Table(feed.machines["board"]).initial, roles)
    return (
        board_flow.open_tasks_exposition(cards, roles, never_done)
        + board_flow.park_sources(cards, roles, paths)
        + board_flow.open_asks(cards, roles)
        + incident_hold_exposition(feed, ready_lane)
    )


def figures(
    config: Config,
    base: Path,
    log: EventLog,
    built: Callable[[], tuple[Any, Any] | None],
    history: Callable[..., Any],
) -> Callable[[], str]:
    """The text of the figures; `built` answers the board and feed once the Board context has published them, else None,
    and the board's figures are left out until then."""
    state = buckets.state(config)
    board_dir = board_folder(config.board, base)
    database = make_url(database_url(config.database_url, base)).database
    pulls = StoredPulls(log.engine)
    url = f"nats://127.0.0.1:{config.bridge.port}"
    lags = {down_incidents.CONSUMER: partial(down_incidents.lag_of, log, config.bridge.board)}
    storage = Held(
        lambda: (
            storage_exposition(database=Path(database) if database else None, board=board_dir)
            + docs_exposition(native_docs.counts(DocIndex(board_dir, log.engine)))
        )
    )
    try:
        storage.current()  # read before the contexts start: beside them its thousands of stats hold a scrape for seconds
    except Exception:  # a gauge that fails fails its scrape, never the worker's start
        logger.exception("StarPulse: the first storage read failed")
    drawn: list[Callable[[], str]] = [
        flow_aggregates_metrics_of(state),
        partial(autopilot_exposition, log, state),
        storage.current,
        bridge_metrics_of(url, config.bridge.board),
        follower_lag_metrics_of(log, state, others=lags),
        partial(slice_outliers.goal_exposition, config.analytics.size_goal_wte),
        child_cpu_metrics_of(state),
        partial(outbox_depth, log),
        Held(intake_metrics(config), SCRAPE_CACHE_S),
        partial(open_pulls_exposition, pulls.open_counts),
    ]

    def text() -> str:
        parts = [figure() for figure in drawn]
        if board_and_feed := built():
            _, feed = board_and_feed
            parts.append(_board_text(config, feed, history(config, base, feed.machines)))
        storage.refresh_if_due()  # last: its walk, started earlier, slows every figure drawn beside it
        return "".join(parts)

    return text
