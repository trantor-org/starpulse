"""Jobs.

- `GET /api/jobs?offset=&limit=`: a page of the workflows the runs adapters report, each with its runner's start page,
  how many they report, and the stream position a `jobs` subscription follows from.
- `GET /api/jobs/{name}`: one workflow, `name` being `<instance>/<workflow>`.
"""


from starlette.requests import Request
from starlette.responses import Response

from starpulse.views.adapters.inbound.api.answering import answer, query, reading, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.application.commands.jobs import job_record, jobs_list
from starpulse.views.model.encoding import encode


@reading
def listed(request: Request) -> Response:
    api = seams(request)
    return answer(request, encode("jobs", jobs_list(query(request), api.feed.run_list, api.snapshots.position)), 200)


@reading
def job(request: Request) -> Response:
    status, body = job_record(seams(request).feed.run_list, request.path_params["name"])
    return answer(request, encode("job", body), status)


routes: list[ApiRoute] = [ReadRoute("/jobs/{name:path}", job), ReadRoute("/jobs", listed, frozenset({"offset", "limit"}))]
