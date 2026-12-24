"""The records of `/api/v1`, each list paged by `pageSize` and `pageToken` and narrowed by `filter`, each read in the
`BASIC` or `FULL` view.

- `GET /api/v1/docs`, `/api/v1/milestones`, `/api/v1/machines` and `/api/v1/policies`, and one record of each by id or
  name under it.
- `GET /api/v1/machines/{name}/rows`: a page of a machine's rows, `-` every machine's but the Board's.
- `GET /api/v1/jobs` and `/api/v1/jobs/{name}`; with `Accept: text/event-stream` and `from`, each change past that position.
"""

from functools import partial
from typing import TYPE_CHECKING, get_args

from pydantic_core import to_json
from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import NotHere
from starpulse.contracts.api.dto.v1 import InvalidView
from starpulse.contracts.api.dto.v1_records import (
    DocSummaryV1,
    DocsV1,
    JobItemV1,
    JobsChangeV1,
    JobsStreamRequestV1,
    JobsV1,
    MilestonesV1,
    MilestoneV1,
    PoliciesV1,
    PolicyV1,
    RecordRequestV1,
    RecordsRequestV1,
    RowsRequestV1,
)
from starpulse.contracts.api.dto.v1_tasks import View
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.machines import held_record, held_records
from starpulse.views.adapters.inbound.api.streams import or_events
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.adapters.inbound.api.tasks import stream_position
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.queries import record_reads_v1 as records
from starpulse.views.application.queries import runtime_reads_v1 as runtime
from starpulse.views.model.encoding import encode
from starpulse.views.model.identity import served

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def viewed(request: Request) -> dict[str, list[str]]:
    """The request's query; raises a 400 for a `view` that is none, where a query's other faults are 422s."""
    asked = query(request)
    if (view := asked.get("view", ["BASIC"])[-1]) not in get_args(View):
        raise InvalidView(view=view).refused()
    return asked


def _listed(request: Request) -> RecordsRequestV1:
    return checked_query(RecordsRequestV1, viewed(request))


def _view(request: Request) -> View:
    return checked_query(RecordRequestV1, viewed(request)).view


@answers("v1_docs")
def doc_list(request: Request) -> DocsV1:
    return records.list_docs(_listed(request), seams(request).board)


@answers("v1_doc")
def doc_read(request: Request) -> DocSummaryV1:
    view, ref = _view(request), request.path_params["id"]
    if (record := seams(request).board.read_doc(ref)) is None:
        raise NotHere(noun="doc", ref=ref).refused()
    return records.doc_view(record, view)


@answers("v1_milestones")
def milestone_list(request: Request) -> MilestonesV1:
    return records.list_milestones(_listed(request), seams(request).board)


@answers("v1_milestone")
def milestone_read(request: Request) -> MilestoneV1:
    _view(request)  # both views hold the same
    ref = request.path_params["id"]
    if (record := seams(request).board.read_milestone(ref)) is None:
        raise NotHere(noun="milestone", ref=ref).refused()
    return MilestoneV1.model_validate(served(record))


@answers("v1_machines")
def machine_list(request: Request) -> Encoded:
    api = seams(request)
    asked = _listed(request)
    services = api.services
    machines, names, token, total = records.machines_listed(asked, services.machines, api.feed, services.documents)
    if asked.view == "BASIC":
        found = [encode("v1_machine", machines.row(name)) for name in names]
    else:
        held = held_records(api, {name: machines.held[name] for name in names if name not in machines.retired})
        found = [held.get(name) or encode("v1_machine", machines.retired_record(name)) for name in names]
    body = b'{"machines":[%s],"nextPageToken":%s,"totalSize":%d}'
    return Encoded(body % (b",".join(found), to_json(token), total), None)


@answers("v1_machine")
def machine_read(request: Request) -> Encoded:
    api = seams(request)
    view, name = _view(request), request.path_params["name"]
    machines = records.Machines(api.services.machines, api.feed, api.services.documents, retired=True)
    if name not in machines.held and name not in machines.retired:
        raise NotHere(noun="machine", ref=name).refused()
    if view == "FULL" and name in machines.held:
        return held_record(api, name)  # built again only when what it is built from changed
    found = machines.row(name) if view == "BASIC" else machines.retired_record(name)
    return Encoded(encode("v1_machine", found), None)


@answers("v1_machine_rows")
def machine_rows(request: Request) -> Encoded:
    api = seams(request)
    asked = checked_query(RowsRequestV1, query(request))
    position = partial(stream_position, api)
    return Encoded(runtime.list_rows(asked, request.path_params["name"], api.feed, position), None)


@answers("v1_policies")
def policy_list(request: Request) -> PoliciesV1:
    return records.list_policies(_listed(request), seams(request).services.policy_registry)


@answers("v1_policy")
def policy_read(request: Request) -> PolicyV1:
    _view(request)  # both views hold the same
    return records.one_policy(request.path_params["name"], seams(request).services.policy_registry)


@answers("v1_jobs")
def job_list(request: Request) -> JobsV1:
    api = seams(request)
    return runtime.list_jobs(_listed(request), api.feed, api.snapshots.position)


def job_changes(request: Request) -> Response:
    api = seams(request)
    asked = checked_query(JobsStreamRequestV1, query(request))

    def change(at: int, name: str, data: dict) -> bytes | None:
        found = runtime.jobs_change(api.feed, at, name, data)
        return None if found is None else encode("v1_jobs_change", found)

    return api.streams.summary_changes(request, asked.from_, change)


@answers("v1_job")
def job_read(request: Request) -> JobItemV1:
    return runtime.one_job(request.path_params["name"], _view(request), seams(request).feed)


def _list(path: str, endpoint, kind: str, summary: str, extra: tuple = ()) -> ReadRoute:
    params = frozenset(RecordsRequestV1.model_fields) | ({"from"} if extra else frozenset())
    return ReadRoute(path, endpoint, params, op=Op(summary, BODIES[kind], extra=extra))


def _record(path: str, endpoint, kind: str, summary: str) -> ReadRoute:
    return ReadRoute(path, endpoint, frozenset(RecordRequestV1.model_fields), op=Op(summary, BODIES[kind]))


def routes(api: Api) -> list[ApiRoute]:
    stream = (
        "200",
        "text/event-stream",
        "The page as JSON; with `Accept: text/event-stream` and `from`: one `next` event holding a `JobsChangeV1` for "
        "each change of the jobs past that position. `pageSize`, `pageToken` and `view` are not read",
        JobsChangeV1,
    )
    return [
        _list("/v1/docs", doc_list, "v1_docs", "A page of the docs a filter keeps"),
        _record("/v1/docs/{id:path}", doc_read, "v1_doc", "A doc by its id or key, an archived one's too"),
        _list("/v1/milestones", milestone_list, "v1_milestones", "A page of the milestones a filter keeps"),
        _record("/v1/milestones/{id}", milestone_read, "v1_milestone", "A milestone by its id or key"),
        _list("/v1/machines", machine_list, "v1_machines", "A page of the machines a filter keeps"),
        _record("/v1/machines/{name}", machine_read, "v1_machine", "A machine by its name, a retired one too"),
        ReadRoute(
            "/v1/machines/{name}/rows",
            machine_rows,
            frozenset(RowsRequestV1.model_fields),
            op=Op(
                "A page of the rows one machine holds, or with `-` every one but the Board's, none with a trail",
                BODIES["v1_machine_rows"],
            ),
        ),
        _list("/v1/policies", policy_list, "v1_policies", "A page of the policies a filter keeps"),
        _record("/v1/policies/{name}", policy_read, "v1_policy", "A policy by its name or id, an archived one too"),
        _record("/v1/jobs/{name:path}", job_read, "v1_job", "One job by its name"),
        _list("/v1/jobs", or_events(job_list, job_changes), "v1_jobs", "A page of the jobs", (stream,)),
    ]
