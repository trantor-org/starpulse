"""The example each JSON body and each path or query parameter of the OpenAPI document shows. A body's is held by the
name of its schema, so every operation that sends or takes a model shows the same record."""

from typing import Any

from starpulse.contracts.api.examples import records, runtime, samples, tasks

__all__ = ["add_examples"]

_BODIES: dict[str, Any] = tasks.BODIES | records.BODIES | runtime.BODIES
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

#: The `filter` of each list, by path.
_FILTERS = {
    "/api/v1/tasks": f'state="{samples.WORKING}" AND labels:api',
    "/api/v1/tasks/{id}/rows": "open=true",
    "/api/v1/tasks/{id}/comments": "actor=operator",
    "/api/v1/taskRelations": "done=false",
    "/api/v1/spend": "completedOn>=2026-01-01T00:00:00Z",
    "/api/v1/taskSpend": "normRatio>1.5",
    "/api/v1/actionRuns": "outcome=failed",
    "/api/v1/sessions": "harness=claude-code AND state=working",
    "/api/v1/machines": f"name={samples.MACHINE}",
    "/api/v1/machines/{name}/rows": "open=true",
    "/api/v1/policies": "on=true",
    "/api/v1/docs": "type=specification",
    "/api/v1/milestones": "closed=false",
    "/api/v1/jobs": "",  # the Jobs list has no filter field
}

_QUERIES: dict[str, Any] = {
    "accounts": "true",
    "from": str(samples.POSITION),
    "harness": "claude-code",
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
    """Show an example on every JSON body and every path or query parameter of `document`."""
    for path, item in document["paths"].items():
        for method, operation in item.items():
            if method == "servers":
                continue
            for parameter in operation.get("parameters", []):
                if (shown := _parameter(path, parameter)) is not None:
                    parameter["example"] = shown
            bodies = [("request", operation.get("requestBody", {})), *operation["responses"].items()]
            for where, body in bodies:
                for media, content in body.get("content", {}).items():
                    if (
                        media.endswith("json")
                        and (shown := _body(operation["operationId"], where, content)) is not None
                    ):
                        content["example"] = shown


def _parameter(path: str, parameter: dict[str, Any]) -> Any:
    name = parameter["name"]
    if parameter["in"] == "path":
        return _IDS.get(path.split("/{")[0].rsplit("/", 1)[-1])
    if parameter["in"] != "query":
        return None
    return _FILTERS.get(path) if name == "filter" else _QUERIES.get(name)


def _body(operation: str, where: str, content: dict[str, Any]) -> Any:
    if (operation, where) in _OWN:
        return _OWN[operation, where]
    if where in runtime.REFUSALS:
        return runtime.REFUSALS[where]
    schema = content["schema"]
    first = schema.get("anyOf", [schema])[0]  # a union shows its first, fuller shape
    return _BODIES.get(first.get("$ref", "").rsplit("/", 1)[-1])
