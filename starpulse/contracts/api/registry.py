"""The route tables: the model of each event, response, request and body the API names."""

from typing import Any

from pydantic import BaseModel

from starpulse.contracts import task_graphql
from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.admin import Admin
from starpulse.contracts.api.dto.dag import DagBody, Jobs
from starpulse.contracts.api.dto.graphql import (
    GraphqlBadRequest,
    GraphqlGone,
    GraphqlNotFound,
    GraphqlRequest,
    GraphqlTooLarge,
    ViewShown,
)
from starpulse.contracts.api.dto.harnesses import Harnesses
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.milestones import DocRecord, Docs, MilestoneRecord, Milestones
from starpulse.contracts.api.dto.pages import DailyReports, MachinePage
from starpulse.contracts.api.dto.policy_definition import Policy, PolicyDocument, PolicyPage
from starpulse.contracts.api.dto.report import ContractReport, ReadyReport
from starpulse.contracts.api.dto.requests import (
    CreateRequest,
    DocBatchRequest,
    DocCreateRequest,
    DocPatchRequest,
    HarnessesRequest,
    IncidentRequest,
    MachineBatchRequest,
    MilestoneBatchRequest,
    MilestoneCreateRequest,
    MilestonePatchRequest,
    StepsRequest,
    TaskBatchRequest,
    TaskDeleteRequest,
    TaskPatchRequest,
    TaskStartRequest,
)

#: Each GET route's `200` body, by path, or by its prefix for a path ending `/`.
RESPONSES: dict[str, Any] = {
    "/api/machines": MachinePage,
    "/api/jobs": Jobs,
    "/api/daily-reports": DailyReports,
    "/api/machines/": MachineRecord,
    "/api/harnesses": Harnesses,
    "/api/policies": PolicyPage,
    "/api/policies/": Policy,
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
    "/api/policies/{name}": PolicyDocument,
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
    ("GET", "/api/machines/{name}"): _read(
        "One machine's declared definition, the Board's with its policy rows", "machine"
    ),
    ("GET", "/api/machines"): _read("A page of the declared machines by name", "machines", "offset", "limit", "name"),
    ("POST", "/api/machines"): _write("Add a machine to the store", "machine_create", MachineRecord, "201"),
    ("POST", "/api/machines/batch"): _write("Apply many machine writes in order", "machine_batch", MachineBatchRequest),
    ("PUT", "/api/machines/{name}"): _write(
        "Write a machine's next version over the base named, with its policy rows", "machine_put", MachineRecord
    ),
    ("DELETE", "/api/machines/{name}"): _write("Retire a machine, keeping every version", "machine_retire"),
    ("GET", "/api/policies/{name}"): _read("One policy's governing version", "policy"),
    ("GET", "/api/policies"): _read("A page of the policies by name", "policies", "offset", "limit", "name", "on"),
    ("PUT", "/api/policies/{name}"): _write("Create or replace a policy whole", "policy_put", PolicyDocument),
    ("DELETE", "/api/policies/{name}"): _write("Archive a policy, keeping every version", "policy_retire"),
    ("GET", "/api/harnesses"): _read("The harnesses and their windows", "harnesses"),
    ("PUT", "/api/harnesses"): _write(
        "Change the tiers and any harness, naming only the harnesses that change", "harnesses", HarnessesRequest
    ),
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
    ("DELETE", "/api/tasks/{id}"): _write(
        "Archive a task, recording the `reason` its optional body names", "task_delete", TaskDeleteRequest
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
    ("GET", "/api/admin"): _read(
        "Admin's settings: autopilot, the scheduler's harness, quiet hours and limits, pauses, theme and prefs", "admin"
    ),
    ("PUT", "/api/admin"): _write(
        "Change any of Admin's settings, naming only those; it answers them all", "admin", Admin
    ),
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
                "400",
                "application/json",
                "The body or the subscription is refused: `errors` says why",
                GraphqlBadRequest,
            ),
            ("413", "application/json", "The body is over the size limit", GraphqlTooLarge),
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
