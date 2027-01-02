"""The jobs and machine state counts of `/api/v1`: a page of each, one job, and one change to the jobs."""

import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from pydantic import TypeAdapter

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import NotHere
from starpulse.contracts.api.dto.v1.records import (
    JobBodyV1,
    JobItemV1,
    JobsChangeV1,
    JobsV1,
    MachineStateCountsV1,
    RecordsRequestV1,
    RowCountsRequestV1,
)
from starpulse.event_log.database.pinned import connected
from starpulse.event_log.readmodel import task_uuid
from starpulse.runs.ports.jobs import StoredJobs
from starpulse.views.application.queries.jobs_read import changed_jobs, read_job, read_job_list
from starpulse.views.application.queries.list_filter import list_filter
from starpulse.views.application.queries.machine_rows import every_row_count
from starpulse.views.application.queries.page_tokens import NAMED, following_of
from starpulse.views.application.queries.record_reads_v1 import size_of
from starpulse.views.model.job_rows import job_body, job_item

#: The most jobs a page holds in each view, held inside the 200 ms endpoint budget, and the most state counts.
MAX_JOBS = {"BASIC": 250, "FULL": 25}
MAX_COUNTS = 500
_COUNT_PLACE = TypeAdapter(tuple[str, str, str])
_RUN_LISTS = ("active", "failed", "closed")


def list_jobs(asked: RecordsRequestV1, feed: BoardFeed, stored: StoredJobs, position: Callable[[], int]) -> JobsV1:
    list_filter("jobs", asked.filter)
    at = position()  # before the jobs, so a subscription from it misses no change
    listed = read_job_list(feed, stored)
    dags = sorted(listed["dags"], key=lambda dag: dag["name"])
    size = size_of(MAX_JOBS[asked.view], asked.pageSize)
    page, token = following_of([((dag["name"],), dag) for dag in dags], size, asked.pageToken, asked.filter, NAMED)
    if asked.view == "FULL":
        bodies = stored.stored_bodies(feed.engine, time.time(), [dag["name"] for dag in page])
        held = {body["name"]: job_body(body) for body in bodies}
        jobs = _full_jobs([held[dag["name"]] for dag in page], feed)
    else:
        jobs = [JobItemV1.model_validate(job_item(dag)) for dag in page]
    return JobsV1.model_validate(
        {name: listed[name] for name in ("workflows", "error", "domains", "cues", "pools")}
        | {"tied": [{key: dag[key] for key in ("id", "name", "status", "finishedAt")} for dag in listed["tied"]]}
        | {"jobs": jobs, "nextPageToken": token, "totalSize": len(dags), "position": at}
    )


def one_job(name: str, view: str, feed: BoardFeed, stored: StoredJobs) -> JobItemV1:
    """The job `name` (`<instance>/<workflow>`) in `view`; a 404 for none."""
    if not (found := read_job(feed, stored, name)["dags"]):
        raise NotHere(noun="job", ref=name).refused()
    if view == "FULL":
        return _full_jobs([job_body(found[0])], feed)[0]
    return JobItemV1.model_validate(job_item(found[0]))


def _task_ids(keys: Iterable[str | None], feed: BoardFeed) -> dict[str, str]:
    """The id of each Task `keys` names, by key, read in one statement; a run no Task row holds has none."""
    if not (named := {key for key in keys if key}):
        return {}
    with connected(feed.engine) as db:
        return task_uuid.uuids(db, named)


def _identified(record: dict[str, Any], ids: Mapping[str, str]) -> dict[str, Any]:
    """`record` with `taskId` in place of its `task` key."""
    return {name: value for name, value in record.items() if name != "task"} | {"taskId": ids.get(record.get("task"))}


def _full_jobs(bodies: list[dict[str, Any]], feed: BoardFeed) -> list[JobBodyV1]:
    """Each of `bodies` with every run naming its Task by id."""
    runs = [run for body in bodies for name in _RUN_LISTS for run in body.get(name) or ()]
    ids = _task_ids((run.get("task") for run in runs), feed)
    return [
        JobBodyV1.model_validate(
            body | {name: [_identified(run, ids) for run in body[name]] for name in _RUN_LISTS if body.get(name)}
        )
        for body in bodies
    ]


def jobs_change(at: int, name: str, data: Mapping[str, Any]) -> JobsChangeV1 | None:
    found = changed_jobs(at, name, data)
    return None if found is None else JobsChangeV1.model_validate(found)


def state_counts(asked: RowCountsRequestV1, feed: BoardFeed, position: Callable[[], int]) -> MachineStateCountsV1:
    at, counts = every_row_count(feed, position)
    placed = [
        ((name, state), {"machine": name, "state": state, "count": n, "runs": runs}) for name, state, n, runs in counts
    ]
    size = size_of(MAX_COUNTS, asked.pageSize)
    page, token = following_of(placed, size, asked.pageToken, "", _COUNT_PLACE)
    return MachineStateCountsV1.model_validate(
        {"position": at, "counts": page, "nextPageToken": token, "totalSize": len(placed)}
    )
