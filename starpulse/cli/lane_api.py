"""The board tools a lane allows, generated from the OpenAPI document the server serves.

Each tool is one operation of the document: its input schema is the operation's path and query parameters and its
JSON body's properties as one flat object, so the agent names every argument once and the call splits them again.
"""

import json
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal, NotRequired, TypedDict, cast

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr, TypeAdapter, ValidationError, with_config
from pydantic_core import ErrorDetails
lazy import httpx2

from starpulse.cli import agent_wire
lazy from starpulse.cli.lane_verbs import verb_tools

__all__ = ["ApiTool", "api_request", "api_tools", "send", "writer_of"]

#: The agent-facing operations as `operationId: (tool name, whether it writes)`. A read is served in every lane; a
#: write only in a lane a session works a task in, so a session holding a finished task reads the board and changes none of it,
#: and to a session on no task, which files, triages and documents. The tools of `board_tools` write no task through this
#: document and are served in every lane, as their CLI verbs ran in any.
OPERATIONS: dict[str, tuple[str, bool]] = {
    "get_api_tasks": ("board_tasks", False),
    "get_api_tasks_id": ("board_task", False),
    "get_api_scheduler": ("board_scheduler", False),
    "post_api_tasks": ("board_create", True),
    "post_api_tasks_batch": ("board_batch", True),
    "patch_api_tasks_id": ("board_edit", True),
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
#: The type a query argument has, by the one its served schema names.
_QUERY_TYPES = {"string": StrictStr, "integer": StrictInt, "boolean": StrictBool}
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
    #: What validates a call's arguments before it is sent; none where the server's request model alone does.
    model: type[BaseModel] | None = None


def missed(tool: ApiTool, arguments: object, old: bool) -> tuple[list[ErrorDetails], str, list[str]] | None:
    """The faults of a call of a `tool` with no model that only its caller's side can tell, with the refusing object's
    name and the arguments it takes: a required argument left out, a path argument that is no text and, from a caller
    that may hold an old tool list (`old`), one the served schema does not name. The server's request model refuses the
    rest of what is wrong."""
    properties = tool.schema.get("properties", {})
    required = tool.schema.get("required", [])
    fields: dict[str, Any] = dict.fromkeys(properties, Any)
    # a query or path argument reaches the server as text, so only here can its type still be told
    for name, where in tool.params.items():
        fields[name] = StrictStr if where == "path" else _QUERY_TYPES.get(properties[name].get("type"), Any)
    fields = {name: kind if name in required else NotRequired[kind] for name, kind in fields.items()}
    if faults := _faults(fields, arguments, "forbid" if old else "ignore"):
        return faults, tool.name, list(properties)
    if old:
        for key, value in cast(Mapping[str, Any], arguments).items():
            if nested := _unlisted(properties[key], value, (key,)):
                return nested
    return None


def _faults(fields: Mapping[str, Any], value: object, extra: Literal["forbid", "ignore"]) -> list[ErrorDetails]:
    """Pydantic's faults of `value` as an object of `fields`, each name its type."""
    shape = with_config(ConfigDict(extra=extra))(TypedDict("Arguments", dict(fields)))  # ty: ignore[invalid-argument-type]
    try:
        TypeAdapter(shape).validate_python(value)
    except ValidationError as error:
        return error.errors(include_url=False)
    return []


def _unlisted(
    schema: Mapping[str, Any], value: object, at: tuple[str, ...]
) -> tuple[list[ErrorDetails], str, list[str]] | None:
    """The first object within `value` naming an argument its closed `schema` does not, as `missed` answers."""
    if not (isinstance(value, Mapping) and (properties := schema.get("properties"))):
        return None
    if schema.get("additionalProperties") is False and (
        faults := _faults(dict.fromkeys(properties, NotRequired[Any]), value, "forbid")
    ):
        return [{**fault, "loc": (*at, *fault["loc"])} for fault in faults], ".".join(at), list(properties)
    for key, item in value.items():
        if key in properties and (found := _unlisted(properties[key], item, (*at, key))):
            return found
    return None


def api_tools(document: Mapping[str, Any], worked: bool, *, held: bool = True) -> list[ApiTool]:
    """The tools a task's lane allows, in the document's order, then the verb tools: the writes only when `worked`, the lane
    a session works in; every tool for a session that holds no task (`held` false). Each description ends on the line
    `HTTP: METHOD /path`, the route the tool calls."""
    tools = []
    for path, methods in document.get("paths", {}).items():
        for method, operation in methods.items():
            if not isinstance(operation, dict):
                continue
            name, writes = OPERATIONS.get(operation.get("operationId", ""), ("", False))
            if name and (not writes or not held or worked):
                tools.append(_tool(document, name, method.upper(), path, operation))
    tools += verb_tools(held) if worked or not held else []
    return [replace(tool, description=f"{tool.description}\nHTTP: {tool.method} {tool.path}") for tool in tools]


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


def api_request(base: str, tool: ApiTool, arguments: Mapping[str, Any], environ: Mapping[str, str]) -> httpx2.Request:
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
    for listed in ("ops", "creates", "patches"):  # a batch names its writer on each item
        if isinstance(rest.get(listed), list):
            item = tool.schema["properties"][listed].get("items", {})
            rest[listed] = [
                _signed(_op_schema(item, op), op, signed) if isinstance(op, dict) else op for op in rest[listed]
            ]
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
    return httpx2.Request(
        tool.method,
        url,
        content=json.dumps(body).encode() if tool.method not in {"GET", "DELETE"} or body else None,
        headers={"Content-Type": "application/json", **agent_wire.auth(base, environ), **identity},
    )


def send(base: str, tool: ApiTool, arguments: Mapping[str, Any], environ: Mapping[str, str]) -> tuple[int, Any]:
    """The status and JSON body the server answers `tool`'s call with; the text of a body that is no JSON."""
    timeout = _START_TIMEOUT_S if tool.name == _START else _TIMEOUT_S
    request = api_request(base, tool, arguments, environ)
    response = httpx2.request(
        request.method,
        request.url,
        content=request.content,
        headers=request.headers,
        timeout=timeout,
        follow_redirects=True,
    )
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, response.text
