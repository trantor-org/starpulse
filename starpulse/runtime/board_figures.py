"""The figures the `contexts` worker draws at each scrape of its `/metrics`: what the store, the board and NATS hold."""

import logging
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from starpulse.board.adapters.alert_owner_metrics import alert_owner_exposition
from starpulse.board.adapters.flow_aggregates import metrics_of as flow_aggregates_metrics_of
from starpulse.board.adapters.native import DEFAULT_PATH
from starpulse.bridge import down_incidents
from starpulse.bridge.requests import metrics_of as bridge_metrics_of
from starpulse.event_log.child_cpu import metrics_of as child_cpu_metrics_of
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.follower_lag import metrics_of as follower_lag_metrics_of
from starpulse.event_log.opening import database_url
from starpulse.event_log.outbox_metrics import depth as outbox_depth
from starpulse.machine_engine.model.transitions import Table
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.runtime import buckets
from starpulse.runtime.assembly import intake_metrics
from starpulse.runtime.config import Config
from starpulse.scheduler.adapters.exposition import autopilot_exposition, incident_hold_exposition
from starpulse.views.adapters.outbound import board_flow, open_task_series, slice_outliers
from starpulse.views.adapters.outbound.pull_metrics import open_pulls_exposition
from starpulse.views.adapters.outbound.storage_metrics import SCRAPE_CACHE_S, Held, docs_exposition, storage_exposition

__all__ = ["figures"]

logger = logging.getLogger(__name__)


def _board_text(config: Config, feed: Any, store: Any) -> str:
    """The open tasks' figures and the open alert owners of `feed`."""
    now, roles = time.time(), feed.roles
    cards = feed.scheduled_tasks()
    # read together: each statement releases the interpreter, and one for each dependency held a scrape for seconds
    known = feed.titled({dep for card in cards for dep in card["dependencies"]})

    def never_done(task: str) -> bool:
        return task not in known and feed.placement(task)[2] is None  # an archived one is finished

    ids = [card["id"] for card in cards]
    paths = store.lane_paths(ids)
    ready_lane = config.scheduler.eligible_lane(Table(feed.machines["board"]).initial, roles)
    return (
        alert_owner_exposition(cards, config.alert_owner_prefix, roles.done, now, roles.final, feed.closed_referrers)
        + board_flow.open_tasks_exposition(cards, roles, never_done)
        + open_task_series.exposition(cards, roles, never_done, now, paths, store.sessions(ids))
        + open_task_series.park_sources(cards, roles, paths)
        + open_task_series.open_asks(cards, roles)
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
    board_dir = base / str(config.board.get("path", DEFAULT_PATH))
    database = make_url(database_url(config.database_url, base)).database
    pulls = PullStore(log.engine)
    url = f"nats://127.0.0.1:{config.bridge.port}"
    lags = {down_incidents.CONSUMER: partial(down_incidents.lag_of, log, config.bridge.board)}
    storage = Held(
        lambda: (
            storage_exposition(database=Path(database) if database else None, board=board_dir)
            + docs_exposition(board_dir, log.engine)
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
        lambda: slice_outliers.exposition(
            state, config.analytics.size_goal_wte, config.analytics.outlier_ratio, time.time()
        ),
        child_cpu_metrics_of(state),
        partial(outbox_depth, log),
        Held(intake_metrics(config), SCRAPE_CACHE_S),
        partial(open_pulls_exposition, pulls),
    ]

    def text() -> str:
        parts = [figure() for figure in drawn]
        if board_and_feed := built():
            _, feed = board_and_feed
            parts.append(_board_text(config, feed, history(config, base, feed.machines)))
        storage.refresh_if_due()  # last: its walk, started earlier, slows every figure drawn beside it
        return "".join(parts)

    return text
