"""The jobs the jobs reads and their stream send: the workflows of the Run read model beside what the feed holds of them."""

import time
from collections.abc import Collection, Mapping
from typing import Any

from pydantic_core import to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.dag import JobsChange
from starpulse.runs.adapters.outbound.run_history import listed_jobs, stored_job, stored_job_names, stored_jobs
from starpulse.views.model.job_rows import job_rows


def read_job_names(feed: BoardFeed) -> dict[str, Any]:
    """The `dags`, `domains`, `cues`, `pools` and `error` of the jobs, each of the `dags` holding only its `name`, for a
    read that needs no run."""
    return {"dags": [{"name": name} for name in stored_job_names(feed.engine)], **feed.jobs_beside()}


def read_listed_jobs(feed: BoardFeed, now: float | None = None, names: Collection[str] | None = None) -> dict[str, Any]:
    """What `read_job_names` answers, its `dags` those the jobs list holds at `now` (the clock's when none): active or run
    in the last day, without their ended runs; with `names`, only those it names (`<instance>/<workflow>`)."""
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
    """What `read_job_names` answers, its `dags` the one job `name`, listed or not, with its last day's figures."""
    return {"dags": stored_job(feed.engine, time.time(), name), **feed.jobs_beside()}


def job_change(feed: BoardFeed, at: int, name: str, data: Mapping[str, Any]) -> bytes | None:
    """`changed_jobs` as the `JobsChange` of the unversioned stream."""
    if (found := changed_jobs(feed, at, name, data)) is None:
        return None
    return to_json(JobsChange.model_validate(found), by_alias=True)


def changed_jobs(feed: BoardFeed, at: int, name: str, data: Mapping[str, Any]) -> dict[str, Any] | None:
    """What the change `name` of the runs makes at stream position `at`: for a `runs` change, the rows of the jobs it
    names in `changed`, read from the Run read model, with the pools and error of `feed`; for an `error` change, no row,
    as only an instance's error changes, the pools of `feed` and the error it carries; none for any other change."""
    if name not in ("runs", "error"):
        return None
    if name == "runs":
        listed = read_listed_jobs(feed, names=data.get("changed", ()))
        rows, beside = job_rows(listed["dags"], listed["domains"]), listed
    else:
        rows, beside = [], {**feed.jobs_beside(), "error": data["error"]}
    return {"position": at, "rows": rows, "pools": beside["pools"], "error": beside["error"]}
