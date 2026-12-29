"""The example each JSON body and each path or query parameter of the OpenAPI document shows, a `filter` several by name.
A body's is held by the name of its schema, so every operation that sends or takes a model shows the same record."""

from typing import Any

from starpulse.contracts.api.examples import records, runtime, samples, tasks
from starpulse.contracts.values.store_values import ActionOutcome

__all__ = ["add_examples"]

_BODIES: dict[str, Any] = tasks.BODIES | records.BODIES | runtime.BODIES
#: The bodies of a read whose two views differ, by schema name (a union's first) and then by view.
_VIEWS: dict[str, dict[str, Any]] = tasks.VIEWS | records.VIEWS | runtime.VIEWS
#: The bodies that differ from their schema's, by operation and by where the operation holds them.
_OWN: dict[tuple[str, str], Any] = tasks.OWN | records.OWN | runtime.OWN

#: A path parameter's value, by the collection it names one of.
_IDS = {
    "tasks": samples.TASK,
    "milestones": samples.MILESTONE,
    "docs": samples.DOC,
    "sessions": samples.SESSION,
    "accounts": "primary",
    "adapters": "github",
    "machines": samples.MACHINE,
    "policies": samples.POLICY,
    "jobs": samples.JOB,
}

_SINCE = "2026-01-01T00:00:00Z"
_SPENT = (
    ("farOverNorm", "Tasks that cost at least three times the norm", "normRatio>=3"),
    ("since", "Tasks finished since a time", f"completedOn>={_SINCE}"),
    ("month", "Tasks finished in one month", f"completedOn>={_SINCE} AND completedOn<2026-02-01T00:00:00Z"),
)
#: The filters the docs page offers for each list, by path: each a name, what it keeps and the `filter`.
_FILTERS = {
    "/api/v1/tasks": (
        ("inLanes", "Tasks in two lanes", "state=READY OR state=WAITING"),
        ("openWithLabel", "Unfinished tasks with a label", "ended=false AND labels:api"),
        ("search", "Search the key, title and labels", "q:orders"),
        ("finishedSince", "Finished since a time", f"completedOn>={_SINCE}"),
        ("milestone", "Tasks of a milestone", f"milestoneId={samples.MILESTONE}"),
    ),
    "/api/v1/tasks/{id}/rows": (
        ("machine", "Rows on one machine", f"machine={samples.MACHINE}"),
        ("activeSince", "Rows active since a time", f"activeOn>={_SINCE}"),
    ),
    "/api/v1/tasks/{id}/comments": (
        ("operator", "Comments the operator wrote", "actor=operator"),
        ("others", "Comments anyone else wrote", "actor!=operator"),
    ),
    "/api/v1/taskRelations": (
        ("openWaits", "Waits that are not over", "done=false"),
        ("ofTask", "What one task waits on or follows", f"taskId={samples.TASK}"),
        ("onTask", "What waits on or follows one task", f"relatedTaskId={samples.TASK}"),
    ),
    "/api/v1/spend": (*_SPENT, ("ofTask", "What one task spent, open or finished", f"taskId={samples.TASK}")),
    "/api/v1/taskSpend": (
        ("overNorm", "Tasks that cost over half more than the norm", "normRatio>1.5"),
        ("since", "Tasks finished since a time", f"completedOn>={_SINCE}"),
    ),
    "/api/v1/tasks/-/spend": _SPENT,
    "/api/v1/actor/history": (
        ("failed", "Actions that failed", f"outcome={ActionOutcome.FAILED}"),
        ("ofPolicy", "What one policy did", f"policy={samples.POLICY}"),
        ("ofTask", "What was done for one task", f"taskId={samples.TASK}"),
        ("launches", "Session launches", "action=launch"),
        ("startedSince", "Actions started since a time", f"startedOn>={_SINCE}"),
    ),
    "/api/v1/actionRuns": (
        ("failed", "Runs that failed", f"outcome={ActionOutcome.FAILED}"),
        ("ofPolicy", "Runs of one policy", f"policy={samples.POLICY}"),
        ("startedSince", "Runs started since a time", f"startedOn>={_SINCE}"),
    ),
    "/api/v1/sessions": (
        ("working", "Sessions at work on one harness", "harness=claude-code AND state=working"),
        ("quietSince", "Sessions with no turn since a time", f"lastTurnOn<{_SINCE}"),
    ),
    "/api/v1/machines": (
        ("named", "One machine", f"name={samples.MACHINE}"),
        ("archived", "Archived machines", "archived=true"),
    ),
    "/api/v1/machines/{name}/history": (
        ("ofTask", "What happened to one task", f"taskId={samples.TASK}"),
        ("now", "Where one task is now", f"taskId={samples.TASK} AND latest=true"),
        ("since", "What happened since a time", f"occurredOn>={_SINCE}"),
        ("merged", "Pull requests that merged, with `pull-request` as the path's name", "event=PR_MERGED"),
    ),
    "/api/v1/machines/{name}/rows": (
        ("open", "Rows of open tasks", "open=true"),
        ("onMachine", "Rows on one machine, with `-` as the path's name", f"machine={samples.MACHINE}"),
    ),
    "/api/v1/policies": (
        ("on", "Policies that are on", "on=true"),
        ("archived", "Archived policies", "archived=true"),
    ),
    "/api/v1/docs": (
        ("specifications", "Specifications", "type=specification"),
        ("everyGuide", "Guides, archived ones too", "type=guide AND archived=true OR archived=false"),
    ),
    "/api/v1/milestones": (
        ("open", "Open milestones", "closed=false"),
        ("archived", "Archived milestones", "archived=true"),
    ),
    "/api/v1/jobs": (("every", "Every job", ""),),
}

_QUERIES: dict[str, Any] = {
    "accounts": "true",
    "from": str(samples.POSITION),
    "harness": "claude-code",
    "key": samples.ROW["key"],
    "pageSize": "50",
    "pageToken": "cGFnZS0y",
    "reason": samples.ARCHIVE_REASON,
    "requestId": "3b9f6a0e-58c4-4f1b-a2d7-9e1c0b7a6f42",
    "sessions": "true",
    "shape": "1.78",
    "stream": "true",
    "view": "FULL",
    "workflow": samples.JOB,
}


def add_examples(document: dict[str, Any]) -> None:
    """Show an example on every JSON body and every path or query parameter of `document`, several on a `filter`."""
    for path, item in document["paths"].items():
        for method, operation in item.items():
            if method == "servers":
                continue
            default = None
            for parameter in operation.get("parameters", []):
                if parameter["name"] == "view":
                    default = parameter["schema"]["default"]
                if parameter["name"] == "filter" and path in _FILTERS:
                    parameter["examples"] = {
                        name: {"summary": keeps, "value": text} for name, keeps, text in _FILTERS[path]
                    }
                elif (shown := _parameter(path, parameter)) is not None:
                    parameter["example"] = shown
            bodies = [("request", operation.get("requestBody", {})), *operation["responses"].items()]
            for where, body in bodies:
                for media, content in body.get("content", {}).items():
                    if not media.endswith("json"):
                        continue
                    if default and (views := _VIEWS.get(_model(content))):
                        first = {default: views[default]}  # the docs page opens on the first
                        content["examples"] = {view: {"value": shown} for view, shown in (first | views).items()}
                    elif (shown := _body(operation["operationId"], where, content)) is not None:
                        content["example"] = shown


def _parameter(path: str, parameter: dict[str, Any]) -> Any:
    name = parameter["name"]
    if parameter["in"] == "path":
        return _IDS.get(path.split("/{")[0].rsplit("/", 1)[-1])
    if parameter["in"] != "query":
        return None
    return _QUERIES.get(name)


def _model(content: dict[str, Any]) -> str:
    """The name of the schema of `content`; a union's is its first, fuller shape."""
    schema = content["schema"]
    return schema.get("anyOf", [schema])[0].get("$ref", "").rsplit("/", 1)[-1]


def _body(operation: str, where: str, content: dict[str, Any]) -> Any:
    if (operation, where) in _OWN:
        return _OWN[operation, where]
    if where in runtime.REFUSALS:
        return runtime.REFUSALS[where]
    return _BODIES.get(_model(content))
