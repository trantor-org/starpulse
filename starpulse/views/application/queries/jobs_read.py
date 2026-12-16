"""The jobs the Jobs view draws: the workflows of the Run read model beside what the feed holds of the page."""

import time
from collections.abc import Collection
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.runs.adapters.outbound.run_history import stored_jobs, stored_week


def read_jobs(feed: BoardFeed, now: float | None = None, names: Collection[str] | None = None) -> dict[str, Any]:
    """The `dags`, `domains`, `cues`, `pools` and `error` of the jobs at `now` (the clock's when none); with `names`,
    only the `dags` they name (`<instance>/<workflow>`)."""
    return {"dags": stored_jobs(feed.engine, time.time() if now is None else now, names), **feed.jobs_beside()}


def read_week(
    feed: BoardFeed, now: float | None = None, names: Collection[str] | None = None
) -> dict[str, dict[str, Any]]:
    """The statistics of each job's last seven days at `now` (the clock's when none), by job name; with `names`, only
    those jobs'."""
    return stored_week(feed.engine, time.time() if now is None else now, names)
