"""The jobs and machine rows of `/api/v1`: a page of each, one job, and one change to the jobs."""

import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from pydantic import TypeAdapter
from pydantic_core import from_json, to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import NotHere
from starpulse.contracts.api.dto.v1.records import (
    JobBodyV1,
    JobItemV1,
    JobsChangeV1,
    JobsV1,
    MachineRowCountsV1,
    RecordsRequestV1,
    RowCountsRequestV1,
    RowsRequestV1,
)
from starpulse.contracts.api.dto.v1.shared import InvalidFilter
from starpulse.event_log.database.pinned import connected
from starpulse.event_log.readmodel import task_uuid
from starpulse.runs.ports.jobs import StoredJobs
from starpulse.views.application.queries.jobs_read import changed_jobs, read_job, read_job_list
from starpulse.views.application.queries.list_filter import list_filter
from starpulse.views.application.queries.machine_rows import (
    every_row_count,
    rows_following_of_machine,
    rows_of_machine,
    v1_rows,
)
from starpulse.views.application.queries.page_tokens import NAMED, following_of, page_place, page_token
from starpulse.views.application.queries.record_reads_v1 import size_of
from starpulse.views.model.job_rows import job_body, job_item

#: The most jobs a page holds in each view, held inside the 200 ms endpoint budget, and the most rows, which a page of
#: open Tasks' rows is inside it at.
MAX_JOBS = {"BASIC": 250, "FULL": 25}
MAX_ROWS = 500
_ROW_PLACE = TypeAdapter(tuple[str, str, str])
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
        | {"tied": [{key: dag[key] for key in ("name", "status", "finishedAt")} for dag in listed["tied"]]}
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


def list_rows(asked: RowsRequestV1, machine: str, feed: BoardFeed, position: Callable[[], int]) -> bytes:
    """A `MachineRowsV1`, encoded as the rows are read: validating a page twice costs what its budget has no room for."""
    tasks, named_machines, open_only = _narrowing(asked.filter, feed)
    size = size_of(MAX_ROWS, asked.pageSize)
    if tasks is None:  # a page of them all: written by SQLite, never parsed and written again
        after = page_place(asked.pageToken, asked.filter, _ROW_PLACE)[:-1] if asked.pageToken else ("", "")
        at, rows, total, last = rows_following_of_machine(
            machine, feed, position, after, size, named=named_machines, open_only=open_only
        )
        token = page_token(last, asked.filter) if last else ""
        return b'{"position":%d,"rows":%s,"nextPageToken":%s,"totalSize":%d}' % (at, rows, to_json(token), total)
    found = from_json(rows_of_machine(machine, tasks, feed, position, open_only=open_only))
    items = found["items"] if tasks else []  # two `taskId` groups with no task in common keep none
    if named_machines is not None:
        items = [row for row in items if row["machine"] in named_machines]
    placed = sorted((((row["machine"], row["id"]), row) for row in items), key=lambda each: each[0])
    page, token = following_of(placed, size, asked.pageToken, asked.filter, _ROW_PLACE)
    return to_json(
        {"position": found["position"], "rows": v1_rows(page, feed), "nextPageToken": token, "totalSize": len(placed)}
    )


def row_counts(asked: RowCountsRequestV1, feed: BoardFeed, position: Callable[[], int]) -> MachineRowCountsV1:
    at, counts = every_row_count(feed, position)
    placed = [
        ((name, state), {"machine": name, "state": state, "count": n, "runs": runs}) for name, state, n, runs in counts
    ]
    size = size_of(MAX_ROWS, asked.pageSize)
    page, token = following_of(placed, size, asked.pageToken, "", _ROW_PLACE)
    return MachineRowCountsV1.model_validate(
        {"position": at, "counts": page, "nextPageToken": token, "totalSize": len(placed)}
    )


def _narrowing(text: str, feed: BoardFeed) -> tuple[list[str] | None, set[str] | None, bool]:
    """The keys of the tasks a rows filter names by id or key and the machines it names, each None where it names none,
    and whether it keeps open Tasks' rows alone."""
    tasks: list[str] | None = None
    machines: set[str] | None = None
    open_only = False
    groups = list_filter("rows", text)
    located = feed.locate_many([str(term.value) for group in groups for term in group if term.field == "taskId"])
    for group in groups:
        fields = {term.field for term in group}
        if fields == {"taskId"}:
            named = [located[str(term.value)][0] for term in group]
            tasks = named if tasks is None else [task for task in tasks if task in named]
        elif fields == {"machine"}:
            among = {str(term.value) for term in group}
            machines = among if machines is None else machines & among
        elif fields == {"open"} and all(term.value for term in group):
            open_only = True
        else:
            fault = "a field joins by OR only with itself, and open takes `= true`"
            raise InvalidFilter(filter=text, fault=fault).refused()
    return tasks, machines, open_only
