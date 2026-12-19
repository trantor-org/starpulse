"""Jobs.

- `GET /api/jobs?offset=&limit=`: a page of the jobs active or run in the last 24 hours, without their runs, each with
  its runner's start page, how many there are, every workflow's name, and the stream position its stream follows from.
- The same with `Accept: text/event-stream` and `from`: a `next` event for each change of the workflows after that
  position, holding only the rows of the jobs it changed, the pools and the error; 410 `REREAD` when the position is no
  longer held.
- `GET /api/jobs/{name}`: one workflow with its runs and 24-hour p95 duration, `name` being `<instance>/<workflow>`.
"""

from functools import partial

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.dag import JobBody, Jobs
from starpulse.contracts.api.dto.errors import ApiError, Gone
from starpulse.contracts.api.dto.requests import JobStreamRequest
from starpulse.contracts.api.dto.view_model import JobsChange
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.streams import or_events
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.commands.jobs import job_record, jobs_list
from starpulse.views.application.queries.jobs_read import read_job, read_job_list
from starpulse.views.application.queries.view_model import job_change


@answers("jobs")
def listed(request: Request) -> Jobs:
    api = seams(request)
    return jobs_list(query(request), partial(read_job_list, api.feed), api.snapshots.position)


def changes(request: Request) -> Response:
    api = seams(request)
    asked = checked_query(JobStreamRequest, query(request))
    return api.streams.summary_changes(
        request, asked.from_, lambda at, name, data: job_change(api.feed, at, name, data)
    )


@answers("job")
def job(request: Request) -> JobBody:
    name = request.path_params["name"]
    return job_record(partial(read_job, seams(request).feed, name), name)


routes: list[ApiRoute] = [
    ReadRoute("/jobs/{name:path}", job, op=Op("One job, with its runs and 24-hour p95 duration", BODIES["job"])),
    ReadRoute(
        "/jobs",
        or_events(listed, changes),
        frozenset({"offset", "limit", "from"}),
        op=Op(
            "A page of the jobs active or run in the last 24 hours, at a stream position",
            BODIES["jobs"],
            extra=(
                (
                    "200",
                    "text/event-stream",
                    "The page as JSON; with `Accept: text/event-stream` and `from`: one `next` event for each change of the jobs "
                    "past that position, holding the rows of the jobs it changed. `offset` and `limit` are not read",
                    JobsChange,
                ),
                ("410", "application/json", "The `from` position is no longer held: read the jobs again", Gone),
                (
                    "503",
                    "application/json",
                    "The server cannot answer now, as when the Board's changes are unavailable; retry shortly",
                    ApiError,
                ),
            ),
        ),
    ),
]
