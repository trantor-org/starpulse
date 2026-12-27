"""The jobs the jobs reads and their stream send: the workflows of the Run read model beside what the feed holds of them."""

import threading
import time
from collections.abc import Collection, Mapping
from hashlib import sha256
from typing import Any

from pydantic_core import to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.v1_records import JobRowV1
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


def _drawn(row: Mapping[str, Any]) -> bytes:
    """A digest of what the page draws of `row`. It draws a step's status from `stepStatus`, never the step's own."""
    steps = [
        {key: value for key, value in step.items() if key not in ("status", "raw")} for step in row["job"]["steps"]
    ]
    return sha256(to_json({**row, "job": {**row["job"], "steps": steps}})).digest()


class JobRows:
    """What the Board writer announces of a job a run event names: its row with the pools and error beside it, or None
    while the page would draw nothing new. A standby writer's changes are not stored, so until `stored` is set it
    remembers no row as announced."""

    def __init__(self, feed: BoardFeed, stored: threading.Event | None = None) -> None:
        self._feed = feed
        self._stored = stored
        self._announced: dict[str, bytes] = {}

    def __call__(self, name: str) -> dict[str, Any] | None:
        listed = read_listed_jobs(self._feed, names=(name,))
        if not (found := job_rows(listed["dags"], listed["domains"])):
            return None
        row = JobRowV1.model_validate(found[0]).model_dump(mode="json", by_alias=True)
        if self._announced.get(name) == (digest := _drawn(row)):
            return None
        if self._stored is None or self._stored.is_set():
            self._announced[name] = digest
        return {"rows": [row], "pools": listed["pools"], "error": listed["error"]}


def changed_jobs(at: int, name: str, data: Mapping[str, Any]) -> dict[str, Any] | None:
    """What the change `name` of the runs makes at stream position `at`, from the change alone: for a `runs` change, the
    rows, pools and error it carries; for an `error` change, no row, no pool, as no adapter reports one, and the error it
    carries; none for any other change."""
    if name == "runs":
        if "rows" not in data:  # it names the job alone, as an older writer announced: the page reads on reconnect
            return None
        return {"position": at, "rows": data["rows"], "pools": data["pools"], "error": data["error"]}
    if name != "error":
        return None
    return {"position": at, "rows": [], "pools": [], "error": data["error"]}
