"""Jobs.

- `GET /api/jobs?offset=&limit=`: a page of the workflows the runs adapters report, each with its runner's start page,
  how many they report, and the stream position a `jobs` subscription follows from.
- `GET /api/jobs/{name}`: one workflow, `name` being `<instance>/<workflow>`.
"""

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.dag import DagBody, Jobs
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.application.commands.jobs import job_record, jobs_list


@answers("jobs")
def listed(request: Request) -> Jobs:
    api = seams(request)
    return jobs_list(query(request), api.feed.run_list, api.snapshots.position)


@answers("job")
def job(request: Request) -> DagBody:
    return job_record(seams(request).feed.run_list, request.path_params["name"])


routes: list[ApiRoute] = [
    ReadRoute("/jobs/{name:path}", job, op=Op("One job, with its runner's start page", BODIES["job"])),
    ReadRoute(
        "/jobs",
        listed,
        frozenset({"offset", "limit"}),
        op=Op("A page of the jobs, at a stream position", BODIES["jobs"]),
    ),
]
