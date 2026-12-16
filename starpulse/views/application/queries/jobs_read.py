"""The jobs the Jobs view draws: the workflows of the Run read model beside what the feed holds of the page."""

import time
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.runs.adapters.outbound.run_history import stored_jobs


def read_jobs(feed: BoardFeed, now: float | None = None) -> dict[str, Any]:
    """The `dags`, `domains`, `cues`, `pools` and `error` of the jobs at `now` (the clock's when none)."""
    return {"dags": stored_jobs(feed.engine, time.time() if now is None else now), **feed.jobs_beside()}
