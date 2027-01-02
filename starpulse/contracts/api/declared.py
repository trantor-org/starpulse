"""What a route declares of itself: the models it takes and answers with, its parameters and its tag."""

import re
import types
import typing
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from pydantic import BaseModel
from pydantic.json_schema import GenerateJsonSchema, models_json_schema

from starpulse.contracts.api._base import REQUEST_ID_MAX, REQUEST_ID_MEANING
from starpulse.contracts.api.dto.errors import ApiError
from starpulse.contracts.api.dto.machine_definition import MachineDrawing, MachineRecord
from starpulse.contracts.api.dto.pages import (
    MachineRow,
)
from starpulse.contracts.api.dto.report import ContractReport, ReadyReport
from starpulse.contracts.api.dto.results import (
    Accepted,
)
from starpulse.contracts.api.dto.snapshot import Snapshot
from starpulse.contracts.api.dto.task.graph import (
    Health,
    SchedulerChange,
)
from starpulse.contracts.api.dto.task.record import TaskRecordV1
from starpulse.contracts.api.dto.v1.accounts import AccountsV1, AccountV1
from starpulse.contracts.api.dto.v1.actor_history import ActorHistoryV1
from starpulse.contracts.api.dto.v1.documents import DocumentRecordV1, DocumentSummaryV1, DocumentsV1
from starpulse.contracts.api.dto.v1.judge import TaskVerdictV1
from starpulse.contracts.api.dto.v1.lists import TaskKindListV1
from starpulse.contracts.api.dto.v1.records import (
    DocRecordV1,
    DocSummaryV1,
    DocsV1,
    JobBodyV1,
    JobItemV1,
    JobsChangeV1,
    JobsV1,
    MachineHistoryV1,
    MachineStateCountsV1,
    MachinesV1,
    MilestonesV1,
    MilestoneV1,
    PoliciesV1,
    PolicyV1,
    RoleListV1,
    TaskTypeListV1,
)
from starpulse.contracts.api.dto.v1.sessions import SessionHookAnswerV1, SessionMessagesV1
from starpulse.contracts.api.dto.v1.shared import (
    AccountPickV1,
    AdapterConfigsV1,
    AdapterConfigV1,
    AdminV1,
    BoardReadV1,
    ErrorResponse,
    HarnessesV1,
    HarnessModelsV1,
    SchedulerChangeV1,
    SchedulerReadV1,
    SessionsV1,
    SessionV1,
)
from starpulse.contracts.api.dto.v1.tasks import (
    CheckResultsV1,
    CommentsV1,
    TaskDetailV1,
    TaskLinkAnswerV1,
    TaskRelationsV1,
    TaskSpendRecordListV1,
    TaskSummaryV1,
    TasksV1,
    TasksWrittenV1,
    TaskWrittenV1,
    View,
)
from starpulse.contracts.api.dto.v1.transitions import AllowedTransitionsV1, TransitionV1
from starpulse.contracts.api.dto.v1.workspace import WorkspaceV1
from starpulse.contracts.requests.filters import Takes, described
from starpulse.contracts.requests.writer import HEADER

#: Where a document keeps the schema of the model named.
REF = "#/components/schemas/{model}"

#: Every body a route may send, by route: what `encode` validates a body against.
BODIES: dict[str, Any] = {
    "error": ApiError,
    "machine": MachineRecord | ApiError,
    "doctor": ContractReport,
    "ready": ReadyReport,
    "v1_board": BoardReadV1,
    "v1_admin": AdminV1,
    "v1_account_pick": AccountPickV1,
    "v1_adapter": AdapterConfigV1,
    "v1_adapters": AdapterConfigsV1,
    "v1_incident": Accepted,
    "v1_harnesses": HarnessesV1,
    "v1_harness_models": HarnessModelsV1,
    "v1_accounts": AccountsV1,
    "v1_account": AccountV1,
    "v1_sessions": SessionsV1,
    "v1_session": SessionV1,
    "v1_session_change": SessionV1,
    "v1_session_messages": SessionMessagesV1,
    "v1_harness_hook": SessionHookAnswerV1,
    "v1_scheduler": SchedulerReadV1,
    "v1_scheduler_change": SchedulerChangeV1,
    "v1_task_link": TaskLinkAnswerV1,
    "v1_task_take": SessionV1,
    "v1_task_start": TaskSummaryV1,
    "v1_task_restart": TaskSummaryV1,
    "v1_task_switch_account": SessionV1,
    "v1_session_change_profile": SessionV1,
    "v1_task_finish_phase": TaskSummaryV1,
    "v1_task_archive": TaskSummaryV1,
    "v1_tasks": TasksV1,
    "v1_task_relations": TaskRelationsV1,
    "v1_task_written": TaskWrittenV1,
    "v1_tasks_written": TasksWrittenV1,
    "v1_task_verdict": TaskVerdictV1,
    "v1_task": TaskDetailV1 | TaskSummaryV1,
    "v1_task_comments": CommentsV1,
    "v1_task_check_results": CheckResultsV1,
    "v1_task_record": TaskRecordV1,
    "v1_task_workspace": WorkspaceV1,
    "v1_task_spend_records": TaskSpendRecordListV1,
    "v1_actor_history": ActorHistoryV1,
    "v1_documents": DocumentsV1,
    "v1_document": DocumentRecordV1 | DocumentSummaryV1,
    "v1_document_written": DocumentSummaryV1,
    "v1_docs": DocsV1,
    "v1_doc": DocRecordV1 | DocSummaryV1,
    "v1_doc_written": DocSummaryV1,
    "v1_milestones": MilestonesV1,
    "v1_milestone": MilestoneV1,
    "v1_machines": MachinesV1,
    "v1_machine": MachineRecord | MachineRow,
    "v1_machine_written": MachineRow,
    "v1_machine_drawing": MachineDrawing,
    "v1_machine_history": MachineHistoryV1,
    "v1_machine_state_counts": MachineStateCountsV1,
    "v1_machine_transition": TransitionV1,
    "v1_machine_transitions": AllowedTransitionsV1,
    "v1_policies": PoliciesV1,
    "v1_policy": PolicyV1,
    "v1_roles": RoleListV1,
    "v1_task_kinds": TaskKindListV1,
    "v1_task_types": TaskTypeListV1,
    "v1_jobs": JobsV1,
    "v1_job": JobBodyV1 | JobItemV1,
    "v1_jobs_change": JobsChangeV1,
    "health_change": Health,
    "ingest": Accepted | ApiError,
}


class Op(NamedTuple):
    """One method of one route: what it does, the model of the request body (a media type for a body no model
    describes), the models of its answer and its query names (`repeated` those a request may name more than once); `headers` the request
    headers the route requires, `required` the query names it requires, `status` the codes the handler answers
    success with, `extra` the answers beside those, each a status, a media type and what the answer means,
    `description` what the route's document shows beyond its summary, `bare` the refusal a request naming nothing
    is answered on a board with no optional service, `writer` whether it takes the optional header naming who
    writes, `deprecated` whether a later change may remove the operation, and `optional_headers` the request headers
    the route takes without requiring. A list names what its `filter` `takes` by field, the `rule` its filter keeps
    beyond them, and `most`, the records a page holds at most, of each view where the views differ. `singleton` marks a
    read that answers one resource though its path ends on no id."""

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
    optional_headers: tuple[str, ...] = ()
    takes: Mapping[str, Takes] | None = None
    rule: str = ""
    most: int | Mapping[str, int] = 0
    singleton: bool = False


#: How many records a page of a list holds when `pageSize` names none.
PAGE_SIZE = 50


def _page_size(most: int | Mapping[str, int]) -> str:
    """What `pageSize` takes on a list whose page holds at most `most` records."""
    sizes = {most} if isinstance(most, int) else set(most.values())
    if isinstance(most, int) or len(sizes) == 1:
        limit = f"at most {sizes.pop()}"
    else:
        limit = " and ".join(f"at most {size} in `{view}`" for view, size in most.items())
    return f"How many records a page holds: {PAGE_SIZE} when left out, {limit}. A larger number is cut to that."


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


#: The sidebar's groups in order, each holding its resources in order. A resource is its own tag, a route's first path
#: segment after `/api/v1`, with the name the sidebar shows and what the tag holds.
TAGS = {
    "Work": {
        "tasks": ("Tasks", "One task and every write that moves or edits tasks"),
        "taskRelations": ("Task relations", "How tasks wait on and follow each other"),
        "incidents": ("Incidents", "Incident tasks, opened through the task actor"),
        "milestones": ("Milestones", "Milestones"),
        "taskDocuments": ("Task documents", "The documents of one task"),
        "milestoneDocuments": ("Milestone documents", "The documents of one milestone"),
        "docs": ("Docs", "Docs"),
    },
    "Lifecycle": {
        "machines": ("Machines", "The declared lifecycle machines"),
        "machineStateCounts": ("Machine state counts", "How many things are in each state of each machine"),
        "policies": ("Policies", "Policies, each a named, versioned list of bindings"),
        "roles": ("Roles", "The owner's role list, which machine states name"),
        "taskKinds": ("Task kinds", "The owner's task kinds, each with its path of phases and time budgets"),
        "taskTypes": ("Task types", "The owner's task types"),
    },
    "Sessions": {
        "sessions": ("Sessions", "Each harness's sessions and their states"),
        "harnesses": ("Harnesses", "The harnesses and their windows"),
        "accounts": ("Accounts", "The harness accounts and their reconnection"),
        "accountPick": ("Account pick", "Which account takes the next session"),
        "scheduler": ("Scheduler", "The scheduler's status"),
    },
    "Activity and cost": {
        "board": ("Board", "The board's task prefix and state roles"),
        "stream": ("Stream", "The health, Task changes and sessions a page follows, on one connection"),
        "jobs": ("Jobs", "Workflows and their runs"),
        "actor": ("Actor", "What the task actor did"),
        "spend": ("Spend", "What each task spent beside its norm"),
    },
    "Operations": {
        "admin": ("Admin", "Admin's settings (the scheduler, display and theme)"),
        "doctor": ("Doctor", "The diagnostics of the server"),
        "health": ("Health", "Whether the server is ready"),
        "intake": ("Intake", "Events and webhooks that feed the board"),
    },
}


_ACTIONS = ":actions"


def tag(path: str) -> str:
    """The resource of `path`, or the tag of that resource's actions when `path` ends in a custom method. A parent's
    documents are a resource of their own, `taskDocuments` or `milestoneDocuments`."""
    resource = path.removeprefix("/api/v1").split("/")[1].split(":")[0]  # `tasks:batchCreate` is tasks
    if found := re.match(r"/api/v1/(task|milestone)s/\{\w+\}/documents\b", path):
        resource = f"{found[1]}Documents"
    return resource + _ACTIONS if re.search(r":\w+$", path) else resource


def listed_tags(paths: Iterable[str]) -> list[dict[str, str]]:
    """The document's tags: each group, its resources nested under it, and under a resource its actions when `paths`
    holds one."""
    used = {tag(path) for path in paths}
    listed = []
    for group, resources in TAGS.items():
        parent = f"group:{group}"  # a tag's name is unique, and `sessions` is a resource's
        listed.append({"name": parent, "x-displayName": group, "description": f"{group} resources"})
        for name, (shown, text) in resources.items():
            listed.append({"name": name, "x-displayName": shown, "description": text, "parent": parent})
            if (actions := name + _ACTIONS) in used:
                nested = {"name": actions, "summary": "Actions", "parent": name}
                listed.append({**nested, "description": f"The custom methods of `{name}`"})
    return listed


_ITEM_PARAM = (
    "The record's UUID, its canonical identifier and the one to send. A key or an alias it carries is also accepted, "
    "as a temporary lookup convenience."
)
_ITEM_PATHS = ("/api/v1/tasks/", "/api/v1/docs/", "/api/v1/milestones/")
_WRITER_PARAMETER: dict[str, Any] = {
    "name": HEADER,
    "in": "header",
    "required": False,
    "description": "Who makes the write, `operator`, `<harness>:<session>` or `agent`, stored as the record's "
    "`createdBy` and `updatedBy`; a write with no `X-StarPulse-Agent-Key` that sends none is the operator's.",
    "schema": {"type": "string"},
}


def path_parameter(name: str, path: str) -> dict[str, Any]:
    parameter: dict[str, Any] = {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
    if path.startswith(_ITEM_PATHS):
        parameter["description"] = _ITEM_PARAM
    elif path == "/api/v1/machines/{name}/history":
        parameter["description"] = "A machine's name, or `-` for every machine, the Board included (AIP-159)."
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
    if name == "requestId":
        parameter["schema"] = {"type": "string", "minLength": 1, "maxLength": REQUEST_ID_MAX}
        parameter["description"] = REQUEST_ID_MEANING
    if name == "filter" and op.takes is not None:
        parameter["description"] = described(op.takes, op.rule)
    if name == "pageSize" and op.most:
        parameter["description"] = _page_size(op.most)
    if name == "pageToken" and op.most:
        same = ", sent with the same `filter`" if "filter" in op.query else ""
        parameter["description"] = (
            f"Where the page starts: the `nextPageToken` of the page before{same}. Leave it out for the first page."
        )
    if name == "view":
        default = "BASIC" if "pageSize" in op.query else "FULL"  # a list's default, then a single read's
        parameter["schema"] = {"type": "string", "enum": list(typing.get_args(View)), "default": default}
    return parameter


def parameters(path: str, op: Op) -> list[dict[str, Any]]:
    """`path`'s parameters as the document lists them: those the path names, then `op`'s query names and headers."""
    return (
        [path_parameter(name, path) for name in re.findall(r"\{(\w+)\}", path)]
        + [_query_parameter(n, op) for n in op.query]
        + [
            {"name": n, "in": "header", "required": n in op.headers, "schema": {"type": "string"}}
            for n in (*op.headers, *op.optional_headers)
        ]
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
    answered: set[type[BaseModel]] = {*_STREAMED, ErrorResponse}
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
