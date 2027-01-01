"""The board tools a lane allows, generated from the OpenAPI document the server serves.

Each tool is one operation of the document: its input schema is the operation's path and query parameters and its
JSON body's properties as one flat object, so the agent names every argument once and the call splits them again.
"""

import json
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal, NotRequired, TypedDict, cast

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr, TypeAdapter, ValidationError, with_config
from pydantic_core import ErrorDetails
lazy import httpx2

from starpulse.agent_tools.client import api_client
from starpulse.contracts.requests.writer import CLOUD
from starpulse.contracts.requests.writer import HEADER as WRITER_HEADER
from starpulse.scheduler.model.admission import needs_operator
lazy from starpulse.agent_tools.serving.task_replies import ReadMemory, written
lazy from starpulse.agent_tools.serving.task_verbs import verb_tools

__all__ = ["ApiTool", "api_request", "api_tools", "send", "writer_of"]

#: The agent-facing operations as `operationId: (tool name, whether it writes)`. A read is served in every lane; a
#: write only in a lane a session works a task in, so a session holding a finished task reads the board and changes none of it,
#: and to a session on no task, which files, triages and documents. The tools of `board_tools` write no task through this
#: document and are served in every lane, as their CLI verbs ran in any.
OPERATIONS: dict[str, tuple[str, bool]] = {
    "get_api_v1_tasks": ("board_tasks", False),
    "get_api_v1_tasks_id": ("board_task", False),
    "get_api_v1_scheduler": ("board_scheduler", False),
    "post_api_v1_tasks": ("board_create", True),
    "post_api_v1_tasks_batchCreate": ("board_batch", True),
    "post_api_v1_tasks_batchUpdate": ("board_batch", True),
    "patch_api_v1_tasks_id": ("board_edit", True),
    "get_api_v1_docs_id": ("board_doc", False),
    "patch_api_v1_docs_id": ("board_doc_edit", True),
    "post_api_v1_docs": ("board_doc_create", True),
    "delete_api_v1_docs_id": ("board_doc_archive", True),
    "get_api_v1_milestones_id": ("board_milestone", False),
    "post_api_v1_milestones": ("board_milestone_create", True),
    "patch_api_v1_milestones_id": ("board_milestone_edit", True),
    "delete_api_v1_milestones_id": ("board_milestone_archive", True),
    "get_api_v1_milestones": ("board_milestones", False),
    "get_api_v1_docs": ("board_docs", False),
    "get_api_v1_machines": ("board_machines", False),
    "get_api_v1_machines_name": ("board_machine", False),
    "get_api_v1_machines_name_transitions": ("board_moves", False),
    "post_api_v1_machines_name_transition": ("board_move", True),
    "get_api_v1_jobs": ("board_runs", False),
    "post_api_v1_tasks_id_start": ("board_start", True),
    "post_api_v1_tasks_id_take": ("board_take", True),
    "post_api_v1_sessions_id_changeProfile": ("board_change_profile", True),
}
#: The argument of `board_batch` whose items each batch operation's `requests` takes.
_PARTS = {"post_api_v1_tasks_batchCreate": "creates", "post_api_v1_tasks_batchUpdate": "patches"}
_BATCH = (
    "Create many tasks (`creates`), then edit many (`patches`, each naming its `task` and the `etag` read), each list all "
    "or nothing: the one item refused is named and nothing of its list lands. A refused edit leaves the creates made, "
    "which the reply names."
)
_ARCHIVED = {
    "type": "boolean",
    "description": "true archives a task that is not Done, recording `reason`, and an agent's archive only asks the "
    "task actor; false restores it. It goes alone, with `reason`.",
}
_ARCHIVE_REASON = "Why the task is archived: only beside `changes.archived: true`, recorded as its comment."
#: The arguments an edit of `changes.archived` may name.
_ARCHIVE_TAKES = {"id", "changes", "reason", "etag", "requestId", "actor", "session", "harness"}
#: The actor a tool call writes as, which the server otherwise takes from a session the call may not have; a comment
#: that quotes a person is written as another (`task_verbs`).
_AGENT = "agent"
_EDIT = "board_edit"
_TASK = "board_task"
#: The most comments one page of a task's comments read holds.
_COMMENT_PAGE = 250
#: How many of the comments nothing else keeps a `board_task` read returns: the newest ones.
_NEWEST_KEPT = 5
#: The argument of `board_task` that names who reads, which the session's hook fills.
_READER = "reader"
_VIEW = (
    "Leave it out: where StarPulse can name who reads, a read after your first of a task then answers only what changed "
    "since your last one, with the open criteria, and elsewhere each read answers all of it. `FULL` answers all of it, "
    "which you need once your history is summarized; `BASIC` answers the card alone."
)
_ALL_COMMENTS = "allComments"
_ALL_COMMENTS_SCHEMA = {
    "type": "boolean",
    "description": "true returns every comment. Left out, the `FULL` view returns those a person or a cloud session "
    f"wrote or that quote a person, the latest park note and the {_NEWEST_KEPT} newest of the rest, or all of a "
    "`decide` task's, and `commentsOmitted` counts the ones left out.",
}
_BODY = "body"
#: The type a query argument has, by the one its served schema names.
_QUERY_TYPES = {"string": StrictStr, "integer": StrictInt, "boolean": StrictBool}
_TIMEOUT_S = 10.0
_START = "board_start"
_CHANGE_PROFILE = "board_change_profile"
#: The tools that choose a session's model and effort, which an agent says its reason for.
_CHOOSES = (_START, _CHANGE_PROFILE)
_PROFILE_REASON = "Why this model or effort: kept on the session. Required when either is named."
_TAKE = "board_take"
#: The tools that answer late: a start only once the session is open, a take once the task actor has it.
_SLOW_S = {_START: 80.0, _TAKE: 15.0}
#: No harness tells a tool server which session calls it, so no agent is asked: StarPulse's hook or the request's own
#: header names it.
_NAMED_FOR_YOU = "Leave it out: StarPulse names the calling session itself. Never type one."
_UNNAMED = (
    "StarPulse cannot tell which session this is, so do not type an id. Its owner adds an HTTP hook before this tool "
    "that posts to StarPulse's `/api/v1/sessions:hook`, as `starpulse init` sets it up; or run "
    "`starpulse session take {task}` in this session's own shell."
)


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
    #: The writer header a call sends when no session names one; none when empty.
    unnamed: str = ""
    #: A verb tool's body for a call's arguments, `base` being the server it is sent to; the body names only what the
    #: tool writes, and a call of it is sent under a `request_key`.
    body: Callable[[Mapping[str, Any], str], dict[str, Any]] | None = None
    #: What validates a call's arguments before it is sent; none where the server's request model alone does.
    model: type[BaseModel] | None = None
    #: The tool each argument's list is sent as, for a tool that is several requests; `path` then only names theirs.
    parts: Mapping[str, ApiTool] = field(default_factory=dict)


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
    tools: list[ApiTool] = []
    parts: dict[str, ApiTool] = {}
    for path, methods in document.get("paths", {}).items():
        for method, operation in methods.items():
            if not isinstance(operation, dict):
                continue
            ident = operation.get("operationId", "")
            name, writes = OPERATIONS.get(ident, ("", False))
            if name and (not writes or not held or worked):
                tool = _tool(document, name, method.upper(), path, operation)
                if ident in _PARTS:
                    parts[_PARTS[ident]] = tool
                else:
                    tools.append(tool)
    if parts:
        tools.append(_batch(parts))
    tools += verb_tools(held) if worked or not held else []
    return [replace(tool, description=f"{tool.description}\nHTTP: {tool.method} {tool.path}") for tool in tools]


def _tool(document: Mapping[str, Any], name: str, method: str, path: str, operation: Mapping[str, Any]) -> ApiTool:
    properties: dict[str, Any] = {}
    required: list[str] = []
    params: dict[str, str] = {}
    for parameter in operation.get("parameters", []):
        if parameter["in"] == "header":  # the writer, which `api_client.auth` names
            continue
        key = parameter["name"]
        params[key] = parameter["in"]
        described = {"description": parameter["description"]} if "description" in parameter else {}
        properties[key] = _resolved(document, parameter.get("schema", {})) | described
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
    if name == _EDIT and "changes" in properties:
        properties["changes"]["properties"]["archived"] = _ARCHIVED
        properties["reason"] = {"type": "string", "description": _ARCHIVE_REASON}
    if name in _CHOOSES and "reason" in properties:
        properties["reason"] = {"type": "string", "description": _PROFILE_REASON}
        if name == _CHANGE_PROFILE:
            required.append("reason")
    if name == _TASK:
        properties[_ALL_COMMENTS] = _ALL_COMMENTS_SCHEMA
        properties[_READER] = {"type": "string", "description": _NAMED_FOR_YOU}
        if view := properties.get("view"):  # a default is one a caller may fill in, which asks for the whole task
            properties["view"] = {key: value for key, value in view.items() if key != "default"}
            properties["view"]["description"] = _VIEW
    if name == _TAKE:
        required.remove("session")
        properties["session"] = {"type": "string", "description": _NAMED_FOR_YOU}
    schema = {"type": "object", "properties": properties, **({"required": required} if required else {})}
    description = operation.get("description") or operation.get("summary") or f"{method} {path}"
    return ApiTool(name, method, path, description, schema, params, whole)


def _batch(parts: Mapping[str, ApiTool]) -> ApiTool:
    """The batch operations as one tool, each one's `requests` under its argument in `parts`."""
    properties = {name: tool.schema["properties"]["requests"] for name, tool in parts.items()}
    properties["requestId"] = next(iter(parts.values())).schema["properties"]["requestId"]
    schema = {"type": "object", "properties": properties}
    routes = ", ".join(tool.path for tool in parts.values())
    return ApiTool("board_batch", "POST", routes, _BATCH, schema, {}, parts=parts)


def _resolved(document: Mapping[str, Any], node: Any, seen: tuple[str, ...] = ()) -> Any:
    """`node` with each `$ref` replaced by what it names; a reference that leads back to itself is left as an open
    schema."""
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
    """`body` with each writer field `schema` declares and the call left out, and `actor`, which a tool call never chooses,
    set to `agent`; the server reads the writer from the body. A cloud session's `harness` is never the call's to
    choose either."""
    declared = schema.get("properties", {})
    filled = {field: value for field, value in writer.items() if field in declared}
    fixed = {"actor": _AGENT} if "actor" in declared else {}
    if filled.get("harness") == CLOUD:
        fixed["harness"] = CLOUD
    return {**filled, **body, **fixed}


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
    if isinstance(rest.get("requests"), list):  # a batch names its writer on each item
        item = tool.schema["properties"]["requests"].get("items", {})
        rest["requests"] = [
            _signed(item, each, signed) if isinstance(each, dict) else each for each in rest["requests"]
        ]
    if tool.body:
        body = {
            **signed,
            "actor": _AGENT,  # which a verb's own body may replace; no argument of a call reaches it unnamed
            **tool.body(arguments, base),
            **({"requestId": rest["requestId"]} if "requestId" in rest else {}),
        }
    else:
        body = rest.get(_BODY) if tool.whole else _signed(tool.schema, rest, signed)
    if tool.name == _TAKE and not (body or {}).get("session"):
        raise api_client.CliError("usage", _UNNAMED.format(task=arguments.get("id")))
    url = f"{base}{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
    identity = {f"X-StarPulse-{field.title()}": value for field, value in writer.items()}
    return httpx2.Request(
        tool.method,
        url,
        content=json.dumps(body).encode() if tool.method not in {"GET", "DELETE"} or body else None,
        headers={
            "Content-Type": "application/json",
            **({WRITER_HEADER: tool.unnamed} if tool.unnamed else {}),
            **api_client.auth(base, environ),
            **identity,
        },
    )


def send(
    base: str,
    tool: ApiTool,
    arguments: Mapping[str, Any],
    environ: Mapping[str, str],
    memory: ReadMemory | None = None,
) -> tuple[int, Any]:
    """The status and JSON body the server answers `tool`'s call with, a task write's and read's as `task_replies` cuts
    them; the text of a body that is no JSON. With no `memory`, every read of a task is answered whole."""
    chooses = tool.name == _CHANGE_PROFILE or arguments.get("model") or arguments.get("effort")
    if tool.name in _CHOOSES and chooses and not str(arguments.get("reason") or "").strip():
        # refused here, before any write
        raise api_client.CliError("usage", "`reason` says why this model or effort, and is not blank")
    if tool.parts:
        return _send_batch(base, tool, arguments, environ)
    changes = arguments.get("changes")
    if tool.name == _EDIT and isinstance(changes, Mapping) and "archived" in changes:
        return _send_archive(base, tool, arguments, environ)
    if tool.name == _TASK:
        return _read_task(base, tool, arguments, environ, memory)
    return _exchange(base, tool, arguments, environ)


def _read_task(
    base: str, tool: ApiTool, arguments: Mapping[str, Any], environ: Mapping[str, str], memory: ReadMemory | None
) -> tuple[int, Any]:
    """The task `arguments` name. A reader's later read answers what is new or changed since its last one, every such
    comment among it. A first read, and one naming a `view` or all the comments, answers that view, the `FULL` one with
    the comments worth reading or all of them when asked."""
    asked = {name: value for name, value in arguments.items() if name not in (_ALL_COMMENTS, _READER)}
    status, task = _exchange(base, tool, asked, environ)
    if status != 200 or asked.get("view", "FULL") != "FULL":
        return status, task
    status, full = _with_comments(base, tool, task, environ)
    if status != 200:
        return status, full
    # against every comment, so one the trim below would drop is still news to a reader who has not had it
    since = memory.since(reader, full) if memory and (reader := arguments.get(_READER)) else None
    if arguments.get(_ALL_COMMENTS):
        return status, full
    if since is not None and "view" not in asked:
        return status, since
    kept = worth_reading(task, full["comments"])
    return status, {**full, "comments": kept, "commentsOmitted": len(full["comments"]) - len(kept)}


def worth_reading(task: Mapping[str, Any], said: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The comments of `said` a whole read of `task` returns unasked, in order. Those with a person's words are kept at any
    age: a person's own, one a session marks `quotesPerson`, a cloud session's, which relays them, and every one of a
    task that asks a person to decide."""
    if needs_operator(task):
        return said
    park = max((each["n"] for each in said if each["parkNote"]), default=0)
    rest = [
        each["n"] for each in said if each["n"] != park and each["harness"] != CLOUD and not _by_a_person(each["actor"])
    ]
    older = set(rest[:-_NEWEST_KEPT])
    return [each for each in said if each["n"] not in older]


def _by_a_person(actor: str) -> bool:
    """Whether `actor` holds a person's words: it is neither a session's own (`agent`) nor a program's, which is named
    `<instance>/<name>`."""
    return actor != _AGENT and "/" not in actor


def _with_comments(base: str, tool: ApiTool, task: dict[str, Any], environ: Mapping[str, str]) -> tuple[int, Any]:
    """`task`, the `FULL` view `tool` read, with its comments from their own read; that read's refusal when it has one,
    so a task is never answered as if nothing was said on it."""
    params = {"id": "path", "pageSize": "query", "pageToken": "query"}
    call = replace(tool, path=f"{tool.path}/comments", params=params, schema={})
    said: list[Any] = []
    token = ""
    while True:
        asked = {"id": task["id"], "pageSize": _COMMENT_PAGE, **({"pageToken": token} if token else {})}
        status, page = _exchange(base, call, asked, environ)
        if status != 200:
            return status, page
        said += page["comments"]
        if not (token := page["nextPageToken"]):
            return 200, {**task, "comments": said}


def _send_batch(base: str, tool: ApiTool, arguments: Mapping[str, Any], environ: Mapping[str, str]) -> tuple[int, Any]:
    """Each list `arguments` names, sent to its own route in turn until one is refused: the highest status and the tasks
    of each list, else the refusal beside the tasks of the lists that landed."""
    if not any(arguments.get(name) for name in tool.parts):
        raise api_client.CliError("usage", "a batch names at least one of `creates` and `patches`")
    made: dict[str, Any] = {}
    answered = 200
    key = {"requestId": arguments["requestId"]} if "requestId" in arguments else {}
    for name, part in tool.parts.items():
        if not arguments.get(name):
            continue
        status, reply = _exchange(base, part, {"requests": arguments[name], **key}, environ)
        if status >= 400 or not isinstance(reply, dict):
            return status, _listed(reply, name) | made
        answered = max(answered, status)
        made[name] = reply["tasks"]
    return answered, made


def _listed(reply: Any, name: str) -> dict[str, Any]:
    """The refusal `reply`, its item named by the list the caller sent it in."""
    error = reply.get("error") if isinstance(reply, dict) else None
    if not isinstance(error, dict):
        return {"error": reply}
    return {**reply, "error": {**error, "message": str(error.get("message")).replace("requests[", f"{name}[")}}


def _send_archive(
    base: str, tool: ApiTool, arguments: Mapping[str, Any], environ: Mapping[str, str]
) -> tuple[int, Any]:
    """An edit of `changes.archived`: `/api/v1` archives by DELETE and restores by `:undelete`."""
    archived = arguments["changes"]["archived"]
    if arguments["changes"].keys() != {"archived"} or arguments.keys() - _ARCHIVE_TAKES or type(archived) is not bool:
        raise api_client.CliError("usage", "`changes.archived` is true or false and goes alone, with `reason`")
    if archived:
        # a DELETE has no body to name the actor in, and a header naming none is recorded anonymous
        call = replace(tool, method="DELETE", params={"id": "path", "reason": "query"}, schema={}, unnamed=_AGENT)
        kept = ("id", "reason")
    else:
        call = replace(tool, method="POST", path=f"{tool.path}:undelete", schema={})
        kept = ("id",)
    return _exchange(base, call, {name: arguments[name] for name in kept if name in arguments}, environ)


def _exchange(base: str, tool: ApiTool, arguments: Mapping[str, Any], environ: Mapping[str, str]) -> tuple[int, Any]:
    """One request of `tool` and its answer."""
    timeout = _SLOW_S.get(tool.name, _TIMEOUT_S)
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
        status, reply = response.status_code, response.json()
    except ValueError:
        return response.status_code, response.text
    # the tool's own path: the request's also holds whatever path the server's address does
    if status < 400 and tool.method != "GET" and tool.path.startswith("/api/v1/tasks"):
        reply = written(request, reply)
    return status, reply
