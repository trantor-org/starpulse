"""What a route declares of itself: the models it takes and answers with, its parameters and its tag."""

import re
import types
import typing
from collections.abc import Iterable, Sequence
from typing import Annotated, Any, NamedTuple, Union

from pydantic import BaseModel, Field, RootModel
from pydantic.json_schema import GenerateJsonSchema, models_json_schema

from starpulse.contracts.api.dto.adapters import AdapterConfig, AdapterConfigs
from starpulse.contracts.api.dto.admin import Admin
from starpulse.contracts.api.dto.dag import JobBody, Jobs
from starpulse.contracts.api.dto.errors import REFUSED, ApiError, StaleEdit
from starpulse.contracts.api.dto.harnesses import Harnesses, HarnessSession, HarnessSessions
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.milestones import DocRecord, Docs, MilestoneRecord, Milestones
from starpulse.contracts.api.dto.pages import (
    MachinePage,
    MachineRow,
    MachineRowPage,
    MachineTaskPage,
    TaskMoves,
    TaskSpend,
)
from starpulse.contracts.api.dto.policy_definition import Policy, PolicyPage, PolicyRetired
from starpulse.contracts.api.dto.report import ContractReport, ReadyReport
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
    Restarted,
    Restored,
    Retired,
    Started,
    TasksBatched,
)
from starpulse.contracts.api.dto.snapshot import BoardRead, Snapshot
from starpulse.contracts.api.dto.task_detail import TaskDetail
from starpulse.contracts.api.dto.task_graph import (
    Health,
    SchedulerChange,
    SchedulerRead,
)
from starpulse.contracts.api.dto.task_list import TaskCount, TaskSummaryPage
from starpulse.contracts.api.dto.task_record import TaskRecordRead, TaskRecordV1
from starpulse.contracts.api.dto.transitions import Spend
from starpulse.contracts.api.dto.v1 import (
    AdapterConfigsV1,
    AdapterConfigV1,
    AdminV1,
    BoardReadV1,
    ErrorResponse,
    HarnessesV1,
    SchedulerChangeV1,
    SchedulerReadV1,
    SessionsV1,
    SessionV1,
    StarMapV1,
)
from starpulse.contracts.api.dto.v1_lists import TaskKindListV1
from starpulse.contracts.api.dto.v1_records import (
    AlertOwnerTaskListV1,
    DocRecordV1,
    DocSummaryV1,
    DocsV1,
    JobBodyV1,
    JobItemV1,
    JobsChangeV1,
    JobsV1,
    KeyedListV1,
    MachineRowCountsV1,
    MachineRowsV1,
    MachinesV1,
    MilestonesV1,
    MilestoneV1,
    PoliciesV1,
    PolicyV1,
)
from starpulse.contracts.api.dto.v1_tasks import (
    CommentsV1,
    MachineTaskPageV1,
    SpendListV1,
    TaskDetailV1,
    TaskLinkAnswerV1,
    TaskSpendListV1,
    TaskSpendV1,
    TaskSummaryV1,
    TasksV1,
    TasksWrittenV1,
    TaskWrittenV1,
)
from starpulse.contracts.writer import HEADER


def _one_of(name: str, models: Sequence[type[ApiError]]) -> type[BaseModel]:
    """The body that is one of `models`, told apart by `code`: a component of its own, which every route names instead of
    listing its causes again."""
    if len(models) == 1:
        return models[0]
    union = Union[*models]  # ty: ignore[invalid-type-form]
    return type(name, (RootModel[Annotated[union, Field(discriminator="code")]],), {})


#: The body of each refusal status, and of a read's `4XX`, which any 4xx cause may answer.
CAUSES = {status: _one_of(f"{models[0].__name__}Causes", models) for status, models in REFUSED.items()}
READ_CAUSES = _one_of("ReadCauses", [model for status, models in REFUSED.items() if status < 500 for model in models])

#: Where a document keeps the schema of the model named.
REF = "#/components/schemas/{model}"

#: Every body a route may send, by route: what `encode` validates a body against.
BODIES: dict[str, Any] = {
    "error": ApiError,
    "machines": MachinePage | ApiError,
    "machine": MachineRecord | ApiError,
    "machine_rows": MachineRowPage | ApiError,
    "machine_create": MachineAccepted | ApiError,
    "machine_put": MachineAccepted | ApiError,
    "machine_retire": MachineRetired | ApiError,
    "machine_batch": MachinesBatched | ApiError,
    "policies": PolicyPage | ApiError,
    "policy": Policy | ApiError,
    "policy_put": Policy | ApiError,
    "policy_retire": PolicyRetired | ApiError,
    "spend": Spend | ApiError,
    "harnesses": Harnesses | ApiError,
    "sessions": HarnessSessions | ApiError,
    "session_change": HarnessSession,
    "admin": Admin | ApiError,
    "adapters": AdapterConfigs | ApiError,
    "adapter": AdapterConfig | ApiError,
    "doctor": ContractReport,
    "ready": ReadyReport,
    "board_read": BoardRead,
    "v1_board": BoardReadV1,
    "v1_star_map": StarMapV1,
    "v1_admin": AdminV1,
    "v1_adapter": AdapterConfigV1,
    "v1_adapters": AdapterConfigsV1,
    "v1_incident": Accepted,
    "v1_harnesses": HarnessesV1,
    "v1_sessions": SessionsV1,
    "v1_session_change": SessionV1,
    "v1_scheduler": SchedulerReadV1,
    "v1_scheduler_change": SchedulerChangeV1,
    "v1_task_link": TaskLinkAnswerV1,
    "v1_task_start": TaskSummaryV1,
    "v1_task_restart": TaskSummaryV1,
    "v1_task_archive": TaskSummaryV1,
    "v1_tasks": TasksV1,
    "v1_task_written": TaskWrittenV1,
    "v1_tasks_written": TasksWrittenV1,
    "v1_task": TaskDetailV1 | TaskSummaryV1,
    "v1_task_rows": MachineTaskPageV1,
    "v1_task_comments": CommentsV1,
    "v1_task_spend": TaskSpendV1,
    "v1_task_record": TaskRecordV1,
    "v1_spend": SpendListV1,
    "v1_alert_owner_tasks": AlertOwnerTaskListV1,
    "v1_task_spend_list": TaskSpendListV1,
    "v1_docs": DocsV1,
    "v1_doc": DocRecordV1 | DocSummaryV1,
    "v1_doc_written": DocSummaryV1,
    "v1_milestones": MilestonesV1,
    "v1_milestone": MilestoneV1,
    "v1_machines": MachinesV1,
    "v1_machine": MachineRecord | MachineRow,
    "v1_machine_written": MachineRow,
    "v1_machine_rows": MachineRowsV1,
    "v1_machine_row_counts": MachineRowCountsV1,
    "v1_policies": PoliciesV1,
    "v1_policy": PolicyV1,
    "v1_roles": KeyedListV1,
    "v1_task_kinds": TaskKindListV1,
    "v1_task_types": KeyedListV1,
    "v1_jobs": JobsV1,
    "v1_job": JobBodyV1 | JobItemV1,
    "v1_jobs_change": JobsChangeV1,
    "scheduler": SchedulerRead | ApiError,
    "scheduler_change": SchedulerChange,
    "health_change": Health,
    "jobs": Jobs | ApiError,
    "job": JobBody | ApiError,
    "tasks": TaskSummaryPage | TaskCount | ApiError,
    "task_detail": TaskDetail | ApiError,
    "task_record": TaskRecordRead | ApiError,
    "task_rows": MachineTaskPage | ApiError,
    "task_moves": TaskMoves | ApiError,
    "task_spend": TaskSpend | ApiError,
    "start": Started | ApiError,
    "restart": Restarted | ApiError,
    "create": Created | ApiError,
    "task_batch": TasksBatched | ApiError,
    "task_patch": Edited
    | StaleEdit
    | Archived
    | Restored
    | Retired
    | Reopened
    | Completed
    | Parked
    | FreezeRequested
    | Dispatched
    | ApiError,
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
    "ingest": Accepted | ApiError,
}


class Op(NamedTuple):
    """One method of one route: what it does, the model of the request body (a media type for a body no model
    describes), the models of its answer and its query names (`repeated` those a request may name more than once); `headers` the request
    headers the route requires, `required` the query names it requires, `status` the codes the handler answers
    success with, `extra` the answers beside those, each a status, a media type and what the answer means,
    `description` what the route's document shows beyond its summary, `bare` the refusal a request naming nothing
    is answered on a board with no optional service, `writer` whether it takes the optional header naming who
    writes, and `deprecated` whether a later change may remove the operation."""

    summary: str
    body: Any = None
    request: Any = None
    query: tuple[str, ...] = ()
    repeated: tuple[str, ...] = ()
    headers: tuple[str, ...] = ()
    required: tuple[str, ...] = ()
    status: tuple[str, ...] = ("200",)
    extra: tuple[tuple[Any, ...], ...] = ()
    description: str = ""
    bare: type[ApiError] | None = None
    writer: bool = False
    deprecated: bool = False


#: Pydantic leaves a bound on a number union under its own name; JSON Schema names it like this.
_BOUNDS = {"gt": "exclusiveMinimum", "ge": "minimum", "lt": "exclusiveMaximum", "le": "maximum"}


def bounded(node: Any) -> Any:
    if isinstance(node, dict):
        return {_BOUNDS.get(key, key): bounded(value) for key, value in node.items()}
    if isinstance(node, list):
        return [bounded(item) for item in node]
    return node


def models_of(annotation: Any) -> list[type[BaseModel]]:
    """The models an annotation names, through unions."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    if isinstance(annotation, types.UnionType) or typing.get_origin(annotation) is typing.Union:
        return [model for arg in typing.get_args(annotation) for model in models_of(arg)]
    return []


#: The REST resources, each its own tag: a route's first path segment after `/api` or `/api/v1`, and what the tag groups.
TAGS = {
    "tasks": "One task and every write that moves or edits tasks",
    "incidents": "Incident tasks, opened through the task actor",
    "machines": "The declared lifecycle machines",
    "machineRowCounts": "How many rows sit in each state of each machine",
    "spend": "What completed tasks spent",
    "alertOwnerTasks": "The open tasks that answer an alert",
    "taskSpend": "Each completed task's spend against the norm",
    "board": "The board's task prefix and state roles",
    "starMap": "What the Star Map's first draw shows",
    "scheduler": "The scheduler's status",
    "harnesses": "The harnesses and their windows",
    "sessions": "Each harness's sessions and their states",
    "stream": "The health, Task changes and sessions a page follows, on one connection",
    "policies": "Policies, each a named, versioned list of bindings",
    "roles": "The owner's role list, which machine states name",
    "taskKinds": "The owner's task kinds, each with its path of phases",
    "taskTypes": "The owner's task types",
    "milestones": "Milestones",
    "docs": "Docs",
    "jobs": "Workflows and their runs",
    "admin": "Admin's settings (the scheduler, display and theme)",
    "intake": "Events and webhooks that feed the board",
    "doctor": "The diagnostics of the server",
    "health": "Whether the server is ready",
}


def tag(path: str) -> str:
    return path.removeprefix("/api").removeprefix("/v1").split("/")[1].split(":")[0]  # `tasks:batchCreate` is tasks


_TASK_PARAM = "The task's key, an alias it carries or its UUID."
_WRITER_PARAMETER: dict[str, Any] = {
    "name": HEADER,
    "in": "header",
    "required": False,
    "description": "Who makes the write, `operator` or `<harness>:<session>`, stored as the record's `createdBy` and "
    "`updatedBy`; a write that sends none is recorded `anonymous`. A task's DELETE also takes `agent`.",
    "schema": {"type": "string"},
}


def path_parameter(name: str, path: str) -> dict[str, Any]:
    parameter: dict[str, Any] = {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
    if path.startswith(("/api/tasks/", "/api/v1/tasks/")):
        parameter["description"] = _TASK_PARAM
    elif path == "/api/machines/{name}/rows":
        parameter["description"] = "A machine's name, or `-` for every machine but the Board's (AIP-159)."
    return parameter


def _query_parameter(name: str, op: Op) -> dict[str, Any]:
    parameter: dict[str, Any] = {
        "name": name,
        "in": "query",
        "required": name in op.required,
        "schema": {"type": "string"},
    }
    if name in op.repeated:
        parameter |= {"schema": {"type": "array", "items": {"type": "string"}}, "style": "form", "explode": True}
    return parameter


def parameters(path: str, op: Op) -> list[dict[str, Any]]:
    """`path`'s parameters as the document lists them: those the path names, then `op`'s query names and headers."""
    return (
        [path_parameter(name, path) for name in re.findall(r"\{(\w+)\}", path)]
        + [_query_parameter(n, op) for n in op.query]
        + [{"name": n, "in": "header", "required": True, "schema": {"type": "string"}} for n in op.headers]
        + ([_WRITER_PARAMETER] if op.writer else [])
    )


class _Generator(GenerateJsonSchema):
    """Titles only models: a field's title only repeats its name."""

    def field_title_should_be_set(self, schema: Any) -> bool:
        return False


#: The bodies only a stream sends, which no operation's schema names: the document holds them for the page's types.
_STREAMED = (Snapshot, Health, SchedulerChange)


def components(operations: Iterable[Op]) -> dict[str, Any]:
    """The component schemas of a document of `operations`, and of the stream
    bodies: a model a request takes as validation reads it, one only answered as it serializes."""
    requests: set[type[BaseModel]] = set()
    answered: set[type[BaseModel]] = {*_STREAMED, *CAUSES.values(), READ_CAUSES, ErrorResponse}
    for op in operations:
        requests.update(() if isinstance(op.request, str) else models_of(op.request))
        answered.update(models_of(op.body), (m for e in op.extra for m in e[3:]))
    _, defs = models_json_schema(
        [(m, "validation") for m in requests] + [(m, "serialization") for m in answered - requests],
        by_alias=True,
        ref_template=REF,
        schema_generator=_Generator,
    )
    return bounded(dict(sorted(defs.get("$defs", {}).items())))
