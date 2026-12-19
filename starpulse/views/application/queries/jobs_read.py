"""The jobs the Jobs view draws: the workflows of the Run read model beside what the feed holds of the page."""

import time
from collections.abc import Collection
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.runs.adapters.outbound.run_history import listed_jobs, stored_job, stored_job_names, stored_jobs


def read_jobs(feed: BoardFeed, now: float | None = None) -> dict[str, Any]:
    """The `dags`, `domains`, `cues`, `pools` and `error` of the jobs at `now` (the clock's when none); with `names`,
    only the `dags` they name (`<instance>/<workflow>`)."""
    return {"dags": stored_jobs(feed.engine, time.time() if now is None else now), **feed.jobs_beside()}


def read_job_names(feed: BoardFeed) -> dict[str, Any]:
    """`read_jobs` with each of the `dags` holding only its `name`, for a read that needs no run."""
    return {"dags": [{"name": name} for name in stored_job_names(feed.engine)], **feed.jobs_beside()}


def read_listed_jobs(feed: BoardFeed, now: float | None = None, names: Collection[str] | None = None) -> dict[str, Any]:
    """`read_jobs` with the `dags` the jobs list holds: those active or run in the last day, without their ended runs."""
    return {"dags": listed_jobs(feed.engine, time.time() if now is None else now, names), **feed.jobs_beside()}


def read_job_list(feed: BoardFeed) -> dict[str, Any]:
    """`read_listed_jobs` with the name of every workflow, listed or not, and in `tied` each unlisted one the Board's
    writers or cues name: a launch draws from its machine alone, so it needs no job."""
    now = time.time()
    listed, names = read_listed_jobs(feed, now), stored_job_names(feed.engine)
    board = feed.machines["board"]
    tied = {writer["actor"] for writers in board.get("writers", {}).values() for writer in writers}
    tied |= {cue["dag"] for cue in listed["cues"]}
    quiet = tied.intersection(names).difference(dag["name"] for dag in listed["dags"])
    return {**listed, "workflows": names, "tied": stored_jobs(feed.engine, now, quiet)}


def read_job(feed: BoardFeed, name: str) -> dict[str, Any]:
    """`read_jobs` of the one job `name`, listed or not, with its last day's figures."""
    return {"dags": stored_job(feed.engine, time.time(), name), **feed.jobs_beside()}
