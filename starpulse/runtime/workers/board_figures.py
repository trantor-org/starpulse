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
from starpulse.bridge.publishing.publisher import Unavailable, unanswered, wait_budget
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

#: How long the figures of one scrape may together wait for the NATS server, the bridge's aside: it asks on 2 s of its
#: own, over its own connection. Prometheus gives up at 10 s, and the local figures need the rest.
_NATS_S = 5.0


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


def _read(figure: Callable[[], str]) -> tuple[str, bool]:
    """`figure`'s text, and whether NATS left any of it out, whether the figure raised that or swallowed it."""
    before = unanswered()
    try:
        text = figure()
    except Unavailable as exc:
        logger.warning("StarPulse: a figure is left out of this scrape: %s", exc)
        return "", True
    return text, unanswered() > before


def _answered(bridge: Callable[[], str]) -> str:
    """The `bridge` figure asks on a connection of its own and answers nothing, not `Unavailable`, when none answers it."""
    if not (text := bridge()):
        raise Unavailable("the bridge did not answer")
    return text


def _left_out_exposition(count: int) -> str:
    name = "starpulse_scrape_figures_left_out"
    header = f"# HELP {name} Figures this scrape left out, whole or in part, as NATS did not answer\n"
    return header + f"# TYPE {name} gauge\n{name} {count}\n"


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
    before_intake: list[Callable[[], str]] = [
        flow_aggregates_metrics_of(state),
        partial(autopilot_exposition, log, state),
        storage.current,
        partial(_answered, bridge_metrics_of(url, config.bridge.board)),
        follower_lag_metrics_of(log, state, others=lags),
        partial(slice_outliers.goal_exposition, config.analytics.size_goal_wte),
        child_cpu_metrics_of(state),
        partial(outbox_depth, log),
    ]
    # held with whether it was left out: a later read runs on a thread of the holder's own, which no scrape sees
    intake = Held(partial(_read, intake_metrics(config)), SCRAPE_CACHE_S)
    open_pulls = partial(open_pulls_exposition, pulls.open_counts)

    def board_text() -> str:
        if not (board_and_feed := built()):
            return ""
        _, feed = board_and_feed
        return _board_text(config, feed, history(config, base, feed.machines))

    reads = [
        *(partial(_read, figure) for figure in before_intake),
        intake,
        partial(_read, open_pulls),
        partial(_read, board_text),
    ]

    def text() -> str:
        with wait_budget(_NATS_S):
            parts = [read() for read in reads]
        storage.refresh_if_due()  # last: its walk, started earlier, slows every figure drawn beside it
        return "".join(part for part, _ in parts) + _left_out_exposition(sum(left_out for _, left_out in parts))

    return text
