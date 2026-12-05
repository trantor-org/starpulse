"""The route tables: the model of each event, response, request and body the API names."""

from typing import Any, NamedTuple

from pydantic import BaseModel

from starpulse.contracts import task_graphql
from starpulse.contracts.api.dto.admin import Admin
from starpulse.contracts.api.dto.dag import DagBody, Jobs
from starpulse.contracts.api.dto.errors import (
    ApiError,
    StaleEdit,
    WindowTooLong,
)
from starpulse.contracts.api.dto.graphql import GraphqlGone, GraphqlNotFound, GraphqlRequest, GraphqlResponse, ViewShown
from starpulse.contracts.api.dto.harnesses import Harnesses
from starpulse.contracts.api.dto.links import Link
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.milestones import (
    DocRecord,
    Docs,
    MilestoneRecord,
    Milestones,
)
from starpulse.contracts.api.dto.pages import DailyReports, MachinePage
from starpulse.contracts.api.dto.report import ContractReport, ReadyReport
from starpulse.contracts.api.dto.requests import (
    HarnessesRequest,
    IncidentRequest,
    CreateRequest,
    DocBatchRequest,
    DocCreateRequest,
    DocPatchRequest,
    LinkDeleteRequest,
    LinkPutRequest,
    MachineBatchRequest,
    MilestoneBatchRequest,
    MilestoneCreateRequest,
    MilestonePatchRequest,
    StepsRequest,
    TaskBatchRequest,
    TaskPatchRequest,
    TaskStartRequest,
)
from starpulse.contracts.api.dto.results import (
    Accepted,
    Archived,
    Completed,
    Created,
    Dispatched,
    DocsBatched,
    Edited,
    FreezeRequested,
    MachineAccepted,
    MachineRetired,
    MachinesBatched,
    MilestonesBatched,
    Parked,
    Reopened,
    Restored,
    Retired,
    Started,
    TasksBatched,
)
from starpulse.contracts.api.dto.trajectories import Trajectories
from starpulse.contracts.api.dto.transitions import (
    Spend,
)

#: Each GET route's `200` body, by path, or by its prefix for a path ending `/`.
RESPONSES: dict[str, Any] = {
    "/api/machines": MachinePage,
    "/api/jobs": Jobs,
    "/api/daily-reports": DailyReports,
    "/api/machines/": MachineRecord,
    "/api/harnesses": Harnesses,
    "/api/doctor": ContractReport,
    "/api/health": ReadyReport,
    "/api/jobs/": DagBody,
    "/api/milestones": Milestones,
    "/api/milestones/": MilestoneRecord,
    "/api/docs": Docs,
    "/api/docs/": DocRecord,
    "/api/views/": ViewShown,
    "/api/admin": Admin,
}

#: Each write route's request body.
REQUESTS: dict[str, type[BaseModel]] = {
    "/api/steps": StepsRequest,
    "/api/incidents": IncidentRequest,
    "/api/tasks": CreateRequest,
    "/api/tasks/batch": TaskBatchRequest,
    "/api/machines": MachineRecord,
    "/api/machines/{name}": MachineRecord,
    "/api/machines/batch": MachineBatchRequest,
    "/api/tasks/{id}": TaskPatchRequest,
    "/api/tasks/{id}/start": TaskStartRequest,
    "/api/milestones": MilestoneCreateRequest,
    "/api/milestones/batch": MilestoneBatchRequest,
    "/api/milestones/{id}": MilestonePatchRequest,
    "/api/docs": DocCreateRequest,
    "/api/docs/batch": DocBatchRequest,
    "/api/docs/{id}": DocPatchRequest,
    "/graphql": GraphqlRequest,
    "/api/admin": Admin,
    "/api/harnesses": HarnessesRequest,
}

#: Every body a route may send, by route: what `encode` validates a body against.
BODIES: dict[str, Any] = {
    "error": ApiError,
    "machines": MachinePage | ApiError,
    "daily_reports": DailyReports | ApiError,
    "machine": MachineRecord | ApiError,
    "machine_create": MachineAccepted | ApiError,
    "machine_put": MachineAccepted | ApiError,
    "machine_retire": MachineRetired | ApiError,
    "machine_batch": MachinesBatched | ApiError,
    "spend": Spend | ApiError | WindowTooLong,
    "trajectories": Trajectories | ApiError | WindowTooLong,
    "harnesses": Harnesses | ApiError,
    "admin": Admin | ApiError,
    "doctor": ContractReport,
    "ready": ReadyReport,
    "jobs": Jobs | ApiError,
    "job": DagBody | ApiError,
    "start": Started | ApiError,
    "create": Created | ApiError,
    "task_batch": TasksBatched | ApiError,
    "task_link_put": Link | ApiError,
    "task_link_delete": Link | ApiError,
    "task_patch": Edited
    | StaleEdit
    | Restored
    | Retired
    | Reopened
    | Completed
    | Parked
    | FreezeRequested
    | Dispatched
    | ApiError,
    "task_delete": Archived | ApiError,
    "milestones": Milestones | ApiError,
    "milestone": MilestoneRecord | ApiError,
    "milestone_create": Accepted | ApiError,
    "milestone_patch": Accepted | ApiError,
    "milestone_archive": Accepted | ApiError,
    "milestone_batch": MilestonesBatched | ApiError,
    "docs": Docs | ApiError,
    "doc": DocRecord | ApiError,
    "doc_create": Accepted | ApiError,
    "doc_patch": Accepted | ApiError,
    "doc_archive": Accepted | ApiError,
    "doc_batch": DocsBatched | ApiError,
    "graphql": GraphqlResponse | ApiError,
    "view": ViewShown | ApiError,
    "ingest": Accepted | ApiError,
}


class Op(NamedTuple):
    """One method of one route: what it does, the model of the request body (a media type for a body no model
    describes), the models of its answer and its query names; `headers` the request
    headers the route requires, `required` the query names it requires, `status` the codes the handler answers
    success with, `extra` the answers beside those, each a status, a media type and what the answer means, and
    `description` what the route's document shows beyond its summary."""

    summary: str
    body: Any = None
    request: Any = None
    query: tuple[str, ...] = ()
    headers: tuple[str, ...] = ()
    required: tuple[str, ...] = ()
    status: tuple[str, ...] = ("200",)
    extra: tuple[tuple[Any, ...], ...] = ()
    description: str = ""


def _read(summary: str, kind: str | None = None, *query: str) -> Op:
    return Op(summary, None if kind is None else BODIES[kind], None, query)


def _write(summary: str, kind: str, request: Any = None, *status: str) -> Op:
    return Op(summary, BODIES[kind], request, status=status or ("200",))


_STREAM = "text/event-stream"

#: The routes the app serves that are no JSON API route, so no OpenAPI document names them.
EXCLUDED = frozenset({("GET", "/api/openapi"), ("GET", "/metrics"), ("GET", "/swagger")})

#: Every JSON route the app serves, by method and path: the model of each body it takes and answers with.
#: `tests/unit/contracts/test_openapi.py` fails when the app mounts a route that neither this table nor `EXCLUDED` holds.
ROUTES: dict[tuple[str, str], Op] = {
    ("GET", "/api/doctor"): _read("The contract report", "doctor"),
    ("GET", "/api/health"): Op(
        "Whether the server is ready",
        BODIES["ready"],
        extra=(("503", "application/json", "A component is not ready yet"),),
    ),
    ("GET", "/api/jobs/{name}"): _read("One job, with its runner's start page", "job"),
    ("GET", "/api/machines/{name}"): _read("One machine's declared definition, the Board's with its policy rows", "machine"),
    ("GET", "/api/machines"): _read("A page of the declared machines by name", "machines", "offset", "limit", "name"),
    ("POST", "/api/machines"): _write("Add a machine to the store", "machine_create", MachineRecord, "201"),
    ("POST", "/api/machines/batch"): _write("Apply many machine writes in order", "machine_batch", MachineBatchRequest),
    ("PUT", "/api/machines/{name}"): _write(
        "Write a machine's next version over the base named, with its policy rows", "machine_put", MachineRecord
    ),
    ("DELETE", "/api/machines/{name}"): _write("Retire a machine, keeping every version", "machine_retire"),
    ("GET", "/api/harnesses"): _read("The harnesses and their windows", "harnesses"),
    ("PUT", "/api/harnesses"): _write("Change the tiers and any harness, naming only the harnesses that change", "harnesses", HarnessesRequest),
    ("POST", "/api/steps"): _write("Record the seconds each step of an agent command took", "ingest", StepsRequest),
    ("PUT", "/api/incidents"): _write("Open an incident through the task actor", "ingest", IncidentRequest, "202"),
    ("POST", "/api/tasks"): _write("Create a task", "create", CreateRequest, "201"),
    ("POST", "/api/tasks/batch"): _write(
        "Create, patch and archive many tasks, in order", "task_batch", TaskBatchRequest
    ),
    ("PATCH", "/api/tasks/{id}"): _write(
        "Change the fields named of a task: edit it over the base read, reopen, complete, restore, retire, park, ask"
        " for a freeze or unfreeze, or dispatch a session to it",
        "task_patch",
        TaskPatchRequest,
    ),
    ("POST", "/api/tasks/{id}/start"): _write(
        "Start a session on a task and pin it as the holder", "start", TaskStartRequest
    ),
    ("PUT", "/api/tasks/{id}/links"): _write(
        "Ask the task actor to link the task to a pull request, which only the session holding the task may",
        "task_link_put",
        LinkPutRequest,
    ),
    ("DELETE", "/api/tasks/{id}/links"): _write(
        "Ask the task actor to remove one of the task's links, which only the session holding the task may",
        "task_link_delete",
        LinkDeleteRequest,
    ),
    ("DELETE", "/api/tasks/{id}"): _write(
        "Archive a task, recording the `reason` its optional body names", "task_delete"
    ),
    ("GET", "/api/milestones/{id}"): _read("One milestone, archived or open", "milestone"),
    ("PATCH", "/api/milestones/{id}"): _write(
        "Write or restore the fields of a milestone over their base", "milestone_patch", MilestonePatchRequest
    ),
    ("DELETE", "/api/milestones/{id}"): _write("Archive a milestone", "milestone_archive"),
    ("GET", "/api/milestones"): _read(
        "A page of the open milestones, or of those named", "milestones", "ids", "offset", "limit"
    ),
    ("POST", "/api/milestones"): _write("Create a milestone", "milestone_create", MilestoneCreateRequest, "201"),
    ("POST", "/api/milestones/batch"): _write(
        "Apply many milestone writes in order", "milestone_batch", MilestoneBatchRequest
    ),
    ("GET", "/api/docs/{id}"): _read("One doc, archived or open", "doc"),
    ("PATCH", "/api/docs/{id}"): _write(
        "Write or restore the fields of a doc over their base", "doc_patch", DocPatchRequest
    ),
    ("DELETE", "/api/docs/{id}"): _write("Archive a doc", "doc_archive"),
    ("GET", "/api/daily-reports"): Op(
        "One machine's daily report of counts and durations",
        BODIES["daily_reports"],
        query=("offset", "limit", "machine", "since", "until", "state", "bucket"),
        required=("machine", "since", "until"),
    ),
    ("GET", "/api/docs"): _read(
        "A page of the docs named or of a type, without bodies", "docs", "ids", "type", "offset", "limit"
    ),
    ("POST", "/api/docs"): _write("Create a doc", "doc_create", DocCreateRequest, "201"),
    ("POST", "/api/docs/batch"): _write("Apply many doc writes in order", "doc_batch", DocBatchRequest),
    ("GET", "/api/jobs"): _read("A page of the jobs, at a stream position", "jobs", "offset", "limit"),
    ("GET", "/api/admin"): _read("Admin's settings: autopilot, the scheduler's harness, quiet hours and limits, pauses, theme and prefs", "admin"),
    ("PUT", "/api/admin"): _write("Change any of Admin's settings, naming only those; it answers them all", "admin", Admin),
    ("GET", "/api/views/{id}"): _read("The GraphQL document a view stores", "view"),
    ("POST", "/graphql"): Op(
        "Query or subscribe to tasks, the board and ledger occurrences over GraphQL",
        BODIES["graphql"],
        GraphqlRequest,
        extra=(
            (
                "200",
                _STREAM,
                "A subscription: one `next` event per change, after `from` for `tasks`, `jobs` and `scheduler` (`occurrences` and `health` first send current state); a `tasks` change its `filter` drops has null cards, and a filter naming `archived`, `finishedWithinDays`, `similarTo` or `pull` is refused with 400",
            ),
            (
                "404",
                "application/json",
                "An `occurrences` subscription for an event no workflow is tied to",
                GraphqlNotFound,
            ),
            (
                "410",
                "application/json",
                "The `from` position is no longer held: the error code is `REREAD`, and the client reads the task list again",
                GraphqlGone,
            ),
        ),
        description=(
            "Reads tasks (filtered by a `TaskFilter`), the board and a ledger's occurrences; subscriptions (`tasks`, "
            "`occurrences`, `jobs`, `scheduler`, `health`) stream changes as server-sent events. "
            f"The Query and Task types it serves:\n\n```graphql\n{task_graphql.outline('Query', 'Task')}\n```"
        ),
    ),
    ("POST", "/intake/grafana"): _write("Ingest a Grafana alert", "ingest", "application/json", "202"),
    ("POST", "/intake/temporal-completion"): Op(
        "Ingest a Temporal completion",
        BODIES["ingest"],
        query=("workflow",),
        headers=("Nexus-Operation-State", "Nexus-Link"),
        required=("workflow",),
        status=("201",),
    ),
}
