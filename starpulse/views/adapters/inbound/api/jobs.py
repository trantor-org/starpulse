"""Jobs.

- `GET /api/jobs?offset=&limit=`: a page of the workflows the runs adapters report, each with its runner's start page,
  how many they report, and the stream position the Jobs View model and its stream follow from.
- The same with `Accept: text/event-stream` and `from`: a `next` event holding the Jobs View model for each change of
  the workflows after that position; 410 `REREAD` when the position is no longer held.
- `GET /api/jobs/{name}`: one workflow, `name` being `<instance>/<workflow>`.
"""

from functools import partial

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.dag import DagBody, Jobs
from starpulse.contracts.api.dto.errors import ApiError, Gone
from starpulse.contracts.api.dto.requests import JobStreamRequest
from starpulse.contracts.api.dto.view_model import JobsModel
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.streams import or_events
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.commands.jobs import job_record, jobs_list
from starpulse.views.application.queries.jobs_read import read_jobs
from starpulse.views.application.queries.view_model import job_change


@answers("jobs")
def listed(request: Request) -> Jobs:
    api = seams(request)
    return jobs_list(query(request), partial(read_jobs, api.feed), api.snapshots.position)


def changes(request: Request) -> Response:
    api = seams(request)
    asked = checked_query(JobStreamRequest, query(request))
    return api.streams.summary_changes(request, asked.from_, lambda _, name, data: job_change(api.feed, name, data))


@answers("job")
def job(request: Request) -> DagBody:
    return job_record(partial(read_jobs, seams(request).feed), request.path_params["name"])


routes: list[ApiRoute] = [
    ReadRoute("/jobs/{name:path}", job, op=Op("One job, with its runner's start page", BODIES["job"])),
    ReadRoute(
        "/jobs",
        or_events(listed, changes),
        frozenset({"offset", "limit", "from"}),
        op=Op(
            "A page of the jobs, at a stream position",
            BODIES["jobs"],
            extra=(
                (
                    "200",
                    "text/event-stream",
                    "The page as JSON; with `Accept: text/event-stream` and `from`: one `next` event holding the Jobs View model "
                    "for each change of the jobs past that position. `offset` and `limit` are not read",
                    JobsModel,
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
