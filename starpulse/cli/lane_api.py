"""The board tools a lane allows, generated from the OpenAPI document the server serves.

Each tool is one operation of the document: its input schema is the operation's path and query parameters and its
JSON body's properties as one flat object, so the agent names every argument once and the call splits them again.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from starpulse.cli import agent_wire
lazy from starpulse.cli.lane_verbs import verb_tools

__all__ = ["ApiTool", "api_request", "api_tools", "send", "writer_of"]

#: The agent-facing operations as `operationId: (tool name, whether it writes)`. A read is served in every lane; a
#: write only in a lane a session works a task in, so a session holding a finished task reads the board and changes none of it,
#: and to a session on no task, which files, triages and documents. The tools of `board_tools` write no task through this
#: document and are served in every lane, as their CLI verbs ran in any.
OPERATIONS: dict[str, tuple[str, bool]] = {
    "post_graphql": ("board_query", False),
    "post_api_tasks": ("board_create", True),
    "post_api_tasks_batch": ("board_batch", True),
    "patch_api_tasks_id": ("board_edit", True),
    "delete_api_tasks_id": ("board_archive", True),
    "get_api_docs_id": ("board_doc", False),
    "patch_api_docs_id": ("board_doc_edit", True),
    "post_api_docs": ("board_doc_create", True),
    "delete_api_docs_id": ("board_doc_archive", True),
    "get_api_milestones_id": ("board_milestone", False),
    "post_api_milestones": ("board_milestone_create", True),
    "patch_api_milestones_id": ("board_milestone_edit", True),
    "delete_api_milestones_id": ("board_milestone_archive", True),
    "get_api_milestones": ("board_milestones", False),
    "get_api_docs": ("board_docs", False),
    "get_api_machines": ("board_machines", False),
    "get_api_machines_name": ("board_machine", False),
    "get_api_jobs": ("board_runs", False),
    "post_api_tasks_id_start": ("board_start", True),
}
_BODY = "body"
_TIMEOUT_S = 10.0
#: `board_start` answers only once the session is open.
_START_TIMEOUT_S = 80.0
_START = "board_start"


#: The writer's body field and the variable naming it.
_WRITER = (("session", "STARPULSE_SESSION"), ("harness", "STARPULSE_HARNESS"))


def writer_of(environ: Mapping[str, str]) -> dict[str, str]:
    """The writer's body fields that `environ` names."""
    return {field: value for field, variable in _WRITER if (value := environ.get(variable))}


@dataclass(frozen=True)
class ApiTool:
    name: str
    method: str
    path: str
    description: str
    schema: dict[str, Any]
    #: Where each parameter goes: `path` or `query`. An argument that is neither is the JSON body.
    params: Mapping[str, str]
    #: The one argument that is the whole body, when the body is not an object with properties.
    whole: bool = False
    #: A verb tool's body for a call's arguments, `base` being the server it is sent to; the body names only what the
    #: tool writes, and a call of it is sent under a `request_key`.
    body: Callable[[Mapping[str, Any], str], dict[str, Any]] | None = None


def api_tools(document: Mapping[str, Any], worked: bool, *, held: bool = True) -> list[ApiTool]:
    """The tools a task's lane allows, in the document's order, then the verb tools: the writes only when `worked`, the lane
    a session works in; every tool for a session that holds no task (`held` false)."""
    tools = []
    for path, methods in document.get("paths", {}).items():
        for method, operation in methods.items():
            if not isinstance(operation, dict):
                continue
            name, writes = OPERATIONS.get(operation.get("operationId", ""), ("", False))
            if name and (not writes or not held or worked):
                tools.append(_tool(document, name, method.upper(), path, operation))
    return [*tools, *(verb_tools(held) if worked or not held else [])]


def _tool(document: Mapping[str, Any], name: str, method: str, path: str, operation: Mapping[str, Any]) -> ApiTool:
    properties: dict[str, Any] = {}
    required: list[str] = []
    params: dict[str, str] = {}
    for parameter in operation.get("parameters", []):
        key = parameter["name"]
        params[key] = parameter["in"]
        properties[key] = _resolved(document, parameter.get("schema", {}))
        if parameter.get("required"):
            required.append(key)
    body = _resolved(
        document, operation.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
    )
    whole = bool(body) and "properties" not in body
    if whole:
        properties[_BODY] = body
        required.append(_BODY)
    else:
        properties |= {key: value for key, value in body.get("properties", {}).items() if key not in params}
        required += [key for key in body.get("required", []) if key not in params]
    schema = {"type": "object", "properties": properties, **({"required": required} if required else {})}
    description = operation.get("description") or operation.get("summary") or f"{method} {path}"
    return ApiTool(name, method, path, description, schema, params, whole)


def _resolved(document: Mapping[str, Any], node: Any, seen: tuple[str, ...] = ()) -> Any:
    """`node` with each `$ref` replaced by what it names; a reference that leads back to itself is left as an open schema."""
    if isinstance(node, list):
        return [_resolved(document, item, seen) for item in node]
    if not isinstance(node, dict):
        return node
    if ref := node.get("$ref"):
        if ref in seen:
            return {}
        target: Any = document
        for part in ref.removeprefix("#/").split("/"):
            target = target[part]
        return _resolved(document, target, (*seen, ref))
    return {key: _resolved(document, value, seen) for key, value in node.items()}


def _signed(schema: Mapping[str, Any], body: Mapping[str, Any], writer: Mapping[str, str]) -> dict[str, Any]:
    """`body` with each writer field `schema` declares and the call left out; the server reads the writer from the body."""
    return {**{field: value for field, value in writer.items() if field in schema.get("properties", {})}, **body}


def _op_schema(items: Mapping[str, Any], op: Mapping[str, Any]) -> Mapping[str, Any]:
    """The branch of a batch's `oneOf` item that `op`'s `op` field selects; `items` itself when it has no branches."""
    for branch in items.get("oneOf", ()):
        if branch.get("properties", {}).get("op", {}).get("const") == op.get("op"):
            return branch
    return items


def api_request(
    base: str, tool: ApiTool, arguments: Mapping[str, Any], environ: Mapping[str, str]
) -> urllib.request.Request:
    """The request that runs `tool` with `arguments`, naming the calling session and harness as the writer."""
    path = tool.path
    query = []
    for key, where in tool.params.items():
        if key not in arguments:
            continue
        if where == "path":
            path = path.replace("{" + key + "}", urllib.parse.quote(str(arguments[key]), safe=""))
        else:
            query.append((key, arguments[key]))
    rest = {key: value for key, value in arguments.items() if key not in tool.params}
    writer = writer_of(environ)
    # a start's `harness` is the one to launch, which the server defaults, never the caller's own
    signed = {field: value for field, value in writer.items() if tool.name != _START or field != "harness"}
    if "ops" in rest:  # a batch names its writer on each op
        item = tool.schema["properties"]["ops"].get("items", {})
        rest["ops"] = [_signed(_op_schema(item, op), op, signed) for op in rest["ops"]]
    if tool.body:
        body = {
            **signed,
            **tool.body(arguments, base),
            **({"request_key": rest["request_key"]} if "request_key" in rest else {}),
        }
    else:
        body = rest.get(_BODY) if tool.whole else _signed(tool.schema, rest, signed)
    url = f"{base}{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
    identity = {f"X-StarPulse-{field.title()}": value for field, value in writer.items()}
    return urllib.request.Request(
        url,
        data=json.dumps(body).encode() if tool.method not in {"GET", "DELETE"} or body else None,
        headers={"Content-Type": "application/json", **agent_wire.auth(base), **identity},
        method=tool.method,
    )


def send(base: str, tool: ApiTool, arguments: Mapping[str, Any], environ: Mapping[str, str]) -> tuple[int, Any]:
    """The status and JSON body the server answers `tool`'s call with; the text of a body that is no JSON."""
    timeout = _START_TIMEOUT_S if tool.name == _START else _TIMEOUT_S
    try:
        with urllib.request.urlopen(api_request(base, tool, arguments, environ), timeout=timeout) as response:
            status, text = response.status, response.read().decode()
    except urllib.error.HTTPError as exc:  # before OSError, which it subclasses
        status, text = exc.code, exc.read().decode()
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text
