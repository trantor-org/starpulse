"""The MCP server the StarPulse service serves its agent sessions: the board tools, for a session holding a task the exit
tools of its lane, and the tools its worktree's `starpulse.toml` declares.

A lane's `tools` scope the harness's own tools (`lane_scope`); its exit tools are served here, generated from the lane's
exits in the policy `/api/v1/machines` serves. A call to any other tool is refused before anything runs, and an exit that
lands the task in a lane answers with that lane's bound skill. A session on no task is served every board tool and no
exit. FastMCP owns the protocol; `LaneTools` owns the lane.

One endpoint serves every session, over stateless streamable HTTP, so a restart of the service or a rebuilt worktree
venv leaves nothing for a session to reconnect. Each request names its caller in the headers `.mcp.json` fills from the
environment the board launched the session with (`Caller`): the task it holds, its worktree and its Claude session.

An exit, and a write whose tool takes a `request_key`, is sent under one. While no answer comes the key is kept, so the same call
made again carries it and the server applies the write once; after an answer the same call is a new write.
"""

import asyncio
import functools
import json
import logging
import os
import re
import subprocess
import threading
import urllib.parse
import uuid
from collections.abc import Awaitable, Callable, Hashable, Iterable, Mapping, Sequence
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple, cast

import anyio.to_thread
import httpx2
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_context, get_http_request
from fastmcp.server.http import StarletteWithLifespan
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.server.providers import Provider
from fastmcp.tools import Tool
from fastmcp.tools.base import ToolResult
from fastmcp.utilities.components import FastMCPComponent
from mcp.types import TextContent, ToolAnnotations, ToolListChangedNotification
from pydantic import BaseModel, Field, ValidationError
from pydantic.json_schema import SkipJsonSchema
from starlette.requests import Request

from starpulse.contracts.tool_arguments import OLD_LIST, InvalidArguments, Text, schema_of
lazy from starpulse.board.model.lane_surface import arguments_of, lanes_of
lazy from starpulse.cli import agent_commands, agent_wire, board_tools
lazy from starpulse.cli.agent_tasks import start_criteria
lazy from starpulse.cli.lane_api import ApiTool, api_tools, missed, send, writer_of
lazy from starpulse.cli.lane_scope import scope
lazy from starpulse.cli.project import Project, reserved
lazy from starpulse.contracts.stopping import STOPPING
lazy from starpulse.contracts.task_keys import native_keys
lazy from starpulse.event_log.served_tools import fingerprint

__all__ = [
    "Caller",
    "LaneTools",
    "LocalTool",
    "caller_of",
    "command_tools",
    "lane_server",
    "served_fingerprint",
    "served_lanes",
    "shared_server",
]

_SKILL = re.compile(r"^[A-Za-z0-9_-]+$")
# What a session is told while the board cannot be read: the incident parks its task on the fault's owner, released at its fix.
BOARD_DOWN = (
    "The board cannot be read, so only board_incident is served. Open the board-down incident now: board_incident with "
    "type `global`, a key such as `board-unreadable` and a `failure` naming the operation that failed and its error line. Your task is then parked on its owner task and released when "
    "that is fixed. End your turn and do not ask the operator."
)
_CWD = "the checkout to run in, as an absolute path (default: the session's worktree)"
#: Environment names only the service's own processes read, left out of a step's: its `PYTHONPATH` would have a step
#: import the service's release over the worktree's code.
_SERVICE_ONLY = (
    "STARPULSE_",
    "LISTEN_",
    "NOTIFY_SOCKET",
    "INVOCATION_ID",
    "JOURNAL_STREAM",
    "PYTHONPATH",
)
#: StarPulse's own tools that run a step as a process of its own, which a reload's exit of the server leaves running.
_STEPS = frozenset({"command_run", "deliver"})
# Claude Code aborts a tool call that sends nothing for 300 s, so a step that may be called again is answered first
ANSWER_WITHIN_S = 240.0


class LocalTool(NamedTuple):
    """A tool the server runs itself, in every lane: `call` takes the arguments `model` validated and answers with the
    reply document and whether it is an error, and `again` says whether a call that got no answer may be made again
    while its work runs."""

    description: str
    model: type[BaseModel]
    call: Callable[[dict[str, Any]], tuple[dict[str, Any], bool]]
    again: Callable[[dict[str, Any]], bool] = lambda arguments: False
    #: Whether the tool is listed with MCP's `readOnlyHint`.
    read_only: bool = False

    @property
    def schema(self) -> dict[str, Any]:
        return _local_schema(self.model)


# each session makes its own `LocalTool`s over the same models
_local_schema = functools.cache(schema_of)


class LaneTools:
    def __init__(
        self,
        task: str | None,
        lanes: Callable[[], dict[str, Any]],
        lane_of: Callable[[], str | None],
        write: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]],
        skill_text: Callable[[str], str],
        scoped: Callable[[list[str]], None] = lambda tools: None,
        api: Callable[[str | None], list[ApiTool]] = lambda lane: [],
        send: Callable[[ApiTool, dict[str, Any]], tuple[int, Any]] = lambda tool, arguments: (501, "no server"),
        local: Mapping[str, LocalTool] | None = None,
        unread: bool = False,
        declared: Callable[[], Mapping[str, agent_commands.ServedTool]] = dict,
        project: Callable[[], Project] = lambda: Project(),
        api_names: Callable[[], Iterable[str]] = tuple,
        etag: Callable[[str], str] = lambda lane: "",
        announce: Callable[[], None] = lambda: None,
    ) -> None:
        self.unread = unread  # the board could not be read, so these tools are a stopgap no caller keeps
        self._task, self._lanes, self._lane_of, self._write, self._skill_text = task, lanes, lane_of, write, skill_text
        self._scoped, self._api, self._send, self._local = scoped, api, send, local or {}
        self._declared = (
            declared  # read on each request, so an edit of the worktree's config is served as `command_run` reads it
        )
        self._project = project
        self._api_names = api_names  # every API tool's name, whatever the lane and the caller
        self._etag = etag  # the held task's `etag` now, refused once it left the lane named
        self._announce = announce  # tells the listening sessions to list their tools again
        self._scoping = threading.Lock()  # calls run in threads, and a scope is a read, change and write of one file
        self._keying = threading.Lock()  # a call's key is read, set and cleared by overlapping calls
        self._unanswered: dict[str, str] = {}  # the `requestId` of each write sent and not answered, by its call

    def start(self) -> str:
        """Scope the harness's tools to the lane the task is in, and say what the session is told on holding it."""
        if self.unread:
            return BOARD_DOWN
        if self._task is None:
            return (
                "This session holds no task: it is served the board's reads and writes, and no lane's exit tools. "
                "Park a task on another task with `board_edit` of `dependencies` as the only change, no `etag` or `moveTo`."
            )
        return self._entered(self._scope())

    def listed(self) -> list[tuple[str, str, Mapping[str, Any]]]:
        """The name, description and input schema of each tool the held lane serves."""
        lane = self._lane_of()
        declared, fault = self._declarations()
        if fault:
            logging.getLogger(__name__).warning("the declared tools are not served: %s", fault)
        return [
            *((t["name"], f"Fire {t['event']}: the task moves to {t['to']}.", t["schema"]) for t in self._exits(lane)),
            *((t.name, t.description, t.schema) for t in self._api(lane)),
            *((name, t.description, t.schema) for name, t in self._local.items()),
            *((name, t.description, t.schema) for name, t in declared.items()),
        ]

    def _declarations(self) -> tuple[Mapping[str, agent_commands.ServedTool], str]:
        """The declared tools, or none and why they cannot be served: a faulty config takes no other tool away."""
        try:
            return self._declared(), ""
        except agent_wire.CliError as exc:
            return {}, str(exc)

    def read_only(self) -> frozenset[str]:
        """The tools listed as changing nothing."""
        return frozenset(name for name, tool in self._local.items() if tool.read_only)

    def always_loaded(self) -> frozenset[str]:
        """The tools the project's config names to load up front. One name no session in any lane is served refuses the
        whole list, with a warning; a config that cannot be read names none, and its declared tools' reading warns.
        Lanes that cannot be read leave the list unchecked, so a passing fault of the board defers no tool."""
        try:
            project = self._project()
        except agent_wire.CliError:
            return frozenset()
        named = frozenset(project.always_load)
        unknown = named - project.tools.keys() - self._local.keys()
        if unknown:
            unknown -= set(self._api_names())
            try:  # the lanes are read only for a name nothing else serves, which is an exit tool's or nobody's
                lanes = self._lanes() if unknown else {}
            except agent_wire.CliError:
                return named
            unknown -= {tool["name"] for lane in lanes.values() for tool in lane.get("exits", [])}
            if unknown:
                logging.getLogger(__name__).warning(
                    "no tool is loaded up front: config: project.always_load: %s: no tool of that name is served",
                    ", ".join(map(repr, sorted(unknown))),
                )
                return frozenset()
        return named

    def runs_step(self, name: str) -> bool:
        """Whether a call of `name` may run a step as a process of its own, which a reload's exit of the server leaves
        running: a name that is neither a local tool's nor one StarPulse's take is a declared tool's, or answers at once."""
        return name in _STEPS or (name not in self._local and not reserved(name))

    def _scope(self) -> str | None:
        """Scope the harness's tools to the task's lane and return it; a lane that cannot be read leaves the scope as it was."""
        # read inside the lock, so a call that read an earlier lane never writes its tools after a later one's
        with self._scoping:
            if lane := self._lane_of():
                self._scoped(self._lanes().get(lane, {}).get("tools", []))
        return lane

    def _entered(self, lane: str | None) -> str:
        """What the session is told on holding `lane`: where its task is and the lane's bound skill."""
        if not lane:
            return f"{self._task}'s lane could not be read, so this server lists no exit tools and leaves the tools as they were."
        skill = self._lanes().get(lane, {}).get("skill")
        text = f"{self._task} is now in {lane}."
        if skill:
            text += f"\n\nThe skill bound to {lane}, {skill}:\n\n{self._skill_text(skill)}"
        return text

    def _exits(self, lane: str | None) -> list[dict[str, Any]]:
        return self._lanes().get(lane, {}).get("exits", []) if lane else []

    def _call_api(self, name: str, arguments: object, lane: str | None) -> tuple[str | InvalidArguments, bool, bool]:
        """The reply to an API tool's call made while the task is in `lane`, whether it is an error, and whether the write
        it made moved the task to another lane, which rescopes the harness's tools."""
        api = self._api(lane)
        tool = next((tool for tool in api if tool.name == name), None)
        if tool is None:
            served = [t["name"] for t in self._exits(lane)] + [t.name for t in api]
            held = ", ".join([*served, *self._local, *self._declarations()[0]]) or "none"
            holder = f"of the lane {self._task} holds" if self._task else "served to a session on no task"
            gone = f"{name} is not a tool {holder}; its tools: {held}"
            if self.unread:
                return f"{gone}. {BOARD_DOWN}", True, False
            return f"{gone}. {OLD_LIST}" if self._listed_before() else gone, True, False
        if tool.model:
            sent = self._validated(name, tool.model, arguments)
            if isinstance(sent, InvalidArguments):
                return sent, True, False
        else:
            if refused := missed(tool, arguments, self._listed_before()):
                return self._invalid(name, *refused), True, False
            sent = dict(cast(Mapping[str, Any], arguments))
        if self._task and "task" in tool.params:
            sent.setdefault("task", self._task)  # a verb tool of a held task is for it
        try:
            status, body = self._api_send(tool, sent)
        except agent_wire.CliError as exc:
            return f"{name}: {exc}", True, False
        except (OSError, httpx2.HTTPError) as exc:
            landed = "" if tool.method.lower() == "get" else ", so the write may have landed"
            if "requestId" in sent:
                landed += "; send the same call again, it applies once"
            return f"{name}: no answer ({exc}){landed}", True, False
        if status == 422 and (
            faults := agent_wire.refusal_of(body).fields.get("detail")
        ):  # the request model refused it
            return self._invalid(name, faults, name, list(tool.schema.get("properties", {}))), True, False
        text = body if isinstance(body, str) else json.dumps(body)
        if status >= 400 or tool.method.lower() == "get" or not self._moved_from(lane):
            return text, status >= 400, False
        return text, False, True

    def _moved_from(self, lane: str | None) -> bool:
        """Whether the task now reads as in another lane than `lane`, which rescopes the harness's tools."""
        if not (now := self._lane_of()) or now == lane:
            return False
        self._scope()
        return True

    def _api_send(self, tool: ApiTool, sent: dict[str, Any]) -> tuple[int, Any]:
        """`send`, keyed when `tool` takes a `requestId` and the caller named none."""
        if not ("requestId" in tool.schema.get("properties", {}) or tool.body) or sent.get("requestId"):
            return self._send(tool, sent)
        return self._keyed(tool.name, sent, lambda: self._send(tool, sent))

    def _keyed(self, name: str, sent: dict[str, Any], send: Callable[[], tuple[int, Any]]) -> tuple[int, Any]:
        """`send` after giving `sent` a `requestId`: the key of the same call still unanswered, else a new one."""
        call = json.dumps([name, sent], sort_keys=True)
        with self._keying:
            key = sent["requestId"] = self._unanswered.setdefault(call, uuid.uuid4().hex)
        status, body = send()
        if status < 500:  # a 5xx, a busy 503 among them, says nothing of what an earlier send of the key did
            with self._keying:
                if self._unanswered.get(call) == key:  # an overlapping call may have answered it and begun a new one
                    del self._unanswered[call]
        return status, body

    def _listed_before(self) -> bool:
        """Whether the caller may hold a list from before a tool change: a session on no task, on a board that was read."""
        return self._task is None and not self.unread

    def _validated(self, name: str, model: type[BaseModel], arguments: object) -> dict[str, Any] | InvalidArguments:
        """The arguments `model` reads from `arguments`, or their refusal. A caller that may hold an old list is also
        refused an argument `model` does not name."""
        try:
            read = model.model_validate(arguments, strict=True, extra="forbid" if self._listed_before() else None)
        except ValidationError as error:
            return self._invalid(name, error.errors(include_url=False), name, list(model.model_fields))
        return read.model_dump(exclude_unset=True, exclude_none=True)

    def _invalid(self, name: str, detail: Sequence[Any], where: str, takes: list[str]) -> InvalidArguments:
        """The refusal of the call of `name` with the faults `detail`; a caller that may hold an old list is told the
        arguments `takes` that the refusing object `where` takes now."""
        if not self._listed_before():
            return InvalidArguments(tool=name, detail=detail)
        return InvalidArguments(tool=name, detail=detail, where=where, takes=takes)

    def unanswered(self, name: str, arguments: dict[str, Any]) -> str:
        """What a caller is told when the server stops before its step `name` answered."""
        local = self._local.get(name)
        if local and local.again(arguments):
            return (
                f"StarPulse began stopping before this step answered. Its work carries on: call `{name}` again with "
                "the same arguments, now, and it answers with the outcome."
            )
        return (
            "StarPulse began stopping before this step answered, so its outcome is unknown: "
            "check what it changed before calling it again."
        )

    def _call_declared(
        self, name: str, tool: agent_commands.ServedTool, arguments: object
    ) -> tuple[str | InvalidArguments, bool, bool]:
        """`call` of a declared tool. Its step may move the task, as `start` does, even one that then fails."""
        before = self._lane_of()
        try:
            if faults := agent_commands.faults(name, tool, arguments):
                return InvalidArguments(tool=name, detail=faults), True, False
            document = tool.call(arguments)
            text, error = json.dumps(document), not document["ok"]
        except agent_wire.CliError as exc:
            text, error = json.dumps({"error": str(exc), "code": exc.code}), True
        if not (before and self._moved_from(before)):
            return text, error, False
        # a client that listens for a changed list is told on its stream, which a notice sent in this request is not on
        self._announce()
        return text, error, True

    def call(self, name: str, arguments: object) -> tuple[str | InvalidArguments, bool, bool]:
        """The reply to one tool call, its text or the refusal of its arguments, whether it is an error, and whether the
        call moved the task into a lane."""
        if local := self._local.get(name):
            read = self._validated(name, local.model, arguments)
            if isinstance(read, InvalidArguments):
                return read, True, False
            document, error = local.call(read)
            return json.dumps(document), error, False
        if not reserved(name):  # no StarPulse tool's name, so a declared one or none
            declared, fault = self._declarations()
            if tool := declared.get(name):
                return self._call_declared(name, tool, arguments)
            if fault:
                return f"{name}: {fault}", True, False
        lane = self._lane_of()  # read for each call: the task actor moves a task between two of them
        tool = next((tool for tool in self._exits(lane) if tool["name"] == name), None)
        if tool is None:
            return self._call_api(name, arguments, lane)
        read = self._validated(name, arguments_of(name), arguments)
        if isinstance(read, InvalidArguments):
            return read, True, False
        # exit tools are listed only for a held task
        try:
            body = exit_body(tool, cast(str, self._task), read, partial(self._etag, cast(str, lane)))
            status, reply = self._keyed(name, body, lambda: self._write(body))
        except agent_wire.CliError as exc:
            return json.dumps({"ok": False, "reason": str(exc), "skill": ""}), True, False
        if status >= 300:
            reason = agent_wire.said(reply) or f"the server answered {status}"
            skill = agent_wire.refusal_of(reply).fields.get("skill", "")
            return json.dumps({"ok": False, "reason": reason, "skill": skill}), True, False
        if "moveTo" in body:  # the task actor makes the move later, so the lane read now is the one it leaves
            return f"Asked the task actor to move {self._task} to {body['moveTo']}.", False, False
        return self._entered(self._scope()), False, True


class _LaneTool(Tool):
    """One tool of the held lane: FastMCP lists it and routes its call to `LaneTools`, which validates and refuses."""

    lane: Any = Field(exclude=True)
    upfront: bool = Field(False, exclude=True)

    def to_mcp_tool(self, **overrides: Any) -> Any:
        meta = {"anthropic/alwaysLoad": True} if self.upfront else None
        return super().to_mcp_tool(**{"title": None, "_meta": meta, **overrides})

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        # off the event loop: a command step can run for minutes while the session calls other tools
        if self.lane.runs_step(self.name) and (stopping := _stopping()):
            call, unanswered = self.lane.call, self.lane.unanswered
            text, error, entered = await _unless(
                stopping, partial(call, self.name, arguments), partial(unanswered, self.name, arguments)
            )
        else:
            text, error, entered = await anyio.to_thread.run_sync(self.lane.call, self.name, arguments)
        if entered:
            await get_context().send_notification(ToolListChangedNotification())
        refused = None
        if isinstance(text, InvalidArguments):
            refused, text = text.model_dump(mode="json", exclude_none=True), text.error
        return ToolResult(content=[TextContent(type="text", text=text)], structured_content=refused, is_error=error)


def _stopping() -> asyncio.Event | None:
    try:
        return get_http_request().scope.get(STOPPING)
    except RuntimeError:  # `lane_server` answers in-process, with no request and no stop to hear of
        return None


async def _unless(
    stopping: asyncio.Event,
    call: Callable[[], tuple[str | InvalidArguments, bool, bool]],
    unanswered: Callable[[], str],
) -> tuple[str | InvalidArguments, bool, bool]:
    # a step can outlast the stop's drain, so its caller is answered as the stop begins and the step is left running
    if stopping.is_set():
        return "StarPulse is stopping and ran nothing: call again.", True, False
    step = asyncio.ensure_future(anyio.to_thread.run_sync(call, abandon_on_cancel=True))
    stopped = asyncio.ensure_future(stopping.wait())
    try:
        await asyncio.wait((step, stopped), return_when=asyncio.FIRST_COMPLETED)
        if step.done():
            return step.result()
    finally:
        stopped.cancel()
        step.cancel()
    return unanswered(), True, False


class _LaneProvider(Provider):
    """Builds the held lane's tools on each request, so a lane the task moved into lists its own; `resolve` names the
    `LaneTools` of the request's caller."""

    def __init__(self, resolve: Callable[[], Awaitable[LaneTools]]) -> None:
        super().__init__()
        self._resolve = resolve

    def _tool(
        self,
        lane: LaneTools,
        name: str,
        description: str,
        schema: Mapping[str, Any],
        upfront: bool = False,
        read_only: bool = False,
    ) -> _LaneTool:
        hints = ToolAnnotations(read_only_hint=True) if read_only else None
        return _LaneTool(
            name=name, description=description, parameters=dict(schema), lane=lane, upfront=upfront, annotations=hints
        )

    async def _list_tools(self) -> Sequence[Tool]:
        lane = await self._resolve()
        # off the event loop: listing reads the board, which this very loop serves when the server is the service's
        listed, upfront = await anyio.to_thread.run_sync(lambda: (lane.listed(), lane.always_loaded()))
        reads = lane.read_only()
        return [self._tool(lane, *tool, upfront=tool[0] in upfront, read_only=tool[0] in reads) for tool in listed]

    async def get_tasks(self) -> Sequence[FastMCPComponent]:
        """No tool runs as a background task, and a startup has no request to name a caller."""
        return []

    async def _get_tool(self, name: str, version: Any = None) -> Tool | None:
        """Any name: a call outside the held lane reaches `LaneTools`, which refuses it naming the lane's tools."""
        return self._tool(await self._resolve(), name, "", {"type": "object"})


class Caller(NamedTuple):
    """Who a request is for: the task its session holds, the worktree it works in and its Claude session; a field the
    board did not launch the session with is empty."""

    task: str | None = None
    worktree: Path | None = None
    session: str = ""


_CALLER_HEADERS = ("x-starpulse-task", "x-starpulse-worktree", "x-starpulse-session")
#: The callers whose tools a server keeps, each holding the unanswered keys of its writes; the oldest is dropped past this.
_CALLERS = 256


def caller_of(headers: Mapping[str, str]) -> Caller:
    """The caller `headers` name: the ones `.mcp.json` fills from the environment the board launched the session with."""
    task, worktree, session = ((headers.get(name) or "").strip() for name in _CALLER_HEADERS)
    return Caller(task or None, Path(worktree) if worktree else None, session)


class _Entered(Middleware):
    """Tells each session, on its handshake, where its task is and the skill its lane binds: its caller's `start()`."""

    def __init__(self, resolve: Callable[[], Awaitable[LaneTools]]) -> None:
        self._resolve = resolve

    async def _told(self, result: Any) -> Any:
        if isinstance(result, dict):  # `server/discover` may answer a mapping
            return {**result, "instructions": await anyio.to_thread.run_sync((await self._resolve()).start)}
        if result is not None:
            result.instructions = await anyio.to_thread.run_sync((await self._resolve()).start)
        return result

    async def on_initialize(self, context: Any, call_next: Any) -> Any:
        return await self._told(await call_next(context))

    async def on_discover(self, context: Any, call_next: Any) -> Any:
        return await self._told(await call_next(context))


class _NoExtensions(Middleware):
    """FastMCP advertises its MCP Apps UI extension on every server; neither handshake of this one carries it."""

    async def on_initialize(self, context: MiddlewareContext, call_next: CallNext) -> Any:
        return _without_extensions(await call_next(context))

    async def on_discover(self, context: MiddlewareContext, call_next: CallNext) -> Any:
        return _without_extensions(await call_next(context))


def _without_extensions(result: Any) -> Any:
    result.capabilities.extensions = None
    return result


def _server(provider: _LaneProvider, instructions: str | None) -> FastMCP:
    server = FastMCP(
        "starpulse-lane", instructions=instructions, version="1", providers=[provider], dereference_schemas=False
    )
    for method in ("prompts/list", "resources/list", "logging/setLevel"):
        server._mcp_server._request_handlers.pop(method, None)  # an advertised capability follows its handler
    server.add_middleware(_NoExtensions())
    return server


def lane_server(tools: LaneTools, instructions: str) -> FastMCP:
    """The server for `tools`: FastMCP's extras (prompts, resources, logging, schema rewrites) are left off the wire."""

    async def resolve() -> LaneTools:
        return tools

    return _server(_LaneProvider(resolve), instructions)


def shared_server(make: Callable[[Caller, str], LaneTools]) -> FastMCP:
    """The one server of every session: each request's tools are `make(caller, base)`, kept for the caller's next request,
    where `base` is the address the service answers on, from the request's own scheme and socket."""
    held: dict[tuple[Caller, str], LaneTools] = {}
    keeping = threading.Lock()

    async def resolve() -> LaneTools:
        request: Request = get_http_request()
        host, port = request.scope.get("server") or ("127.0.0.1", 8766)
        key = (caller_of(request.headers), f"{request.scope['scheme']}://{host}:{port}")
        with keeping:
            if key in held:
                return held[key]
        # off the event loop: `make` reads the board, which this very loop serves, so on the loop it waits out its timeout
        made = await anyio.to_thread.run_sync(make, *key)
        if made.unread:
            return made
        with keeping:
            while key not in held and len(held) >= _CALLERS:
                del held[next(iter(held))]
            return held.setdefault(key, made)

    server = _server(_LaneProvider(resolve), None)
    server.add_middleware(_Entered(resolve))
    return server


class _Step(BaseModel):
    name: str = Field(description="the step's name (`deliver`)")
    cwd: str | SkipJsonSchema[None] = Field(None, description=_CWD)


class _Run(_Step):
    task: str | SkipJsonSchema[None] = Field(None, description="fills {task} (default: the task the session holds)")
    args: dict[str, str | int | float | bool] | SkipJsonSchema[None] = Field(None, description="fills each {NAME}")
    extra: list[str] | SkipJsonSchema[None] = Field(None, description="spliced where the argv has {args}")


class _Deliver(BaseModel):
    message: Text = Field(description="the commit message file; relative to `worktree`")
    body: Text = Field(description="the PR body file; relative to `worktree`")
    worktree: str | SkipJsonSchema[None] = Field(
        None, description="the checkout to deliver (default: the git toplevel of `cwd`)"
    )
    task: str | SkipJsonSchema[None] = Field(None, description="the task (default: the task the session holds)")
    cwd: str | SkipJsonSchema[None] = Field(None, description=_CWD)


def command_tools(
    root: Path | None, task: str | None, environ: Mapping[str, str] | None = None
) -> dict[str, LocalTool]:
    """`command_run`, `command_show` and `deliver` for the repository `root`, the session's worktree, is a checkout of;
    `task` fills `{task}` when a call names none. A step runs in `environ`, its `WORKSPACE` the checkout it runs in."""

    def answered(arguments: dict[str, Any], step: Callable[[Path], dict[str, Any]]) -> tuple[dict[str, Any], bool]:
        try:
            if not (named := arguments.get("cwd") or root):
                raise agent_wire.CliError("refused", "this session has no worktree: name the checkout in `cwd`")
            directory = Path(named)
            # the session's own worktree is a checkout; any other must be one, of the same repository
            if not (root and directory.resolve() == root.resolve()) and (
                not _repository(directory) or root and not _same_repository(directory, root)
            ):
                raise agent_wire.CliError("refused", f"cwd {directory} is no checkout of the repository at {root}")
            document = step(directory)
        except agent_wire.CliError as exc:
            return {"error": str(exc), "code": exc.code, **exc.extra}, True
        return document, document.get("ok") is False and not document["pending"]

    def again(arguments: dict[str, Any], name: str = "") -> bool:
        directory = arguments.get("cwd") or root
        try:
            return bool(directory) and agent_commands.may_call_again(Path(directory), name or arguments["name"])
        except agent_wire.CliError:
            return False

    def run(arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        return answered(
            arguments,
            lambda directory: agent_commands.run(
                directory,
                arguments["name"],
                task=arguments.get("task") or task,
                values={k: v if isinstance(v, str) else json.dumps(v) for k, v in arguments.get("args", {}).items()},
                extra=arguments.get("extra", []),
                env={**(os.environ if environ is None else environ), "WORKSPACE": str(directory)},
                answer_within=ANSWER_WITHIN_S,
            ),
        )

    def show(arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        return answered(
            arguments, lambda directory: agent_commands.show(directory, arguments["name"], arguments.get("cwd"))
        )

    def deliver(arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        named = {key: arguments[key] for key in ("message", "body", "worktree") if key in arguments}
        return run({**{k: v for k, v in arguments.items() if k in ("task", "cwd")}, "name": "deliver", "args": named})

    template = found.relative_to(root).as_posix() if root and (found := agent_commands.pr_template(root)) else None
    return {
        "command_run": LocalTool(
            "Run the argv `[project.commands]` maps `name` to, with no shell, and answer with its exit and the end of "
            "its output; `pending` true is the step still waiting, or with a null `exit` still running, and an unknown name answers with a `fallback`.",
            _Run,
            run,
            again,
        ),
        "deliver": LocalTool(
            "Commit the staged change, push it, open the task's PR or update the open one, wait for its checks and answer "
            "as `command_run` of `deliver` does: `pending` true is a required check still running, or with a null `exit` the delivery itself. `message` is the "
            "commit message file, `body` the PR body file"
            + (f", which keeps the sections of `{template}` in order." if template else "."),
            _Deliver,
            deliver,
            partial(again, name="deliver"),
        ),
        "command_show": LocalTool(
            "What `command_run` of `name` needs before you write its files: the `args` its argv holds and, for a step "
            "with a `{body}`, the project's pull request template.",
            _Step,
            show,
        ),
    }


def _git(directory: Path, *args: str) -> str:
    """What `git -C directory` prints, empty when it fails."""
    done = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, check=False)
    return done.stdout.strip()


def _is_checkout(directory: Path) -> bool:
    """Whether `directory` is the top of a git checkout: a header names the worktree, so a path that is none is no root."""
    return directory.is_absolute() and _git(directory, "rev-parse", "--show-toplevel") == str(directory.resolve())


def _repository(directory: Path) -> str:
    """The git directory every worktree of `directory`'s repository shares; empty when it is in none."""
    return _git(directory, "rev-parse", "--path-format=absolute", "--git-common-dir")


def _same_repository(directory: Path, root: Path) -> bool:
    """Whether two checkouts are of one repository: worktrees share a git directory, clones the URL `origin` resolves
    to, as a clone made from a rewritten URL stores it."""
    if _repository(directory) == _repository(root):
        return True
    origin = _git(directory, "remote", "get-url", "origin")
    return bool(origin) and origin == _git(root, "remote", "get-url", "origin")


def exit_body(
    tool: Mapping[str, Any], task: str, arguments: Mapping[str, Any], etag: Callable[[], str]
) -> dict[str, Any]:
    """The `PATCH /api/v1/tasks/{id}` body that fires the exit `tool` for `task`: a park names what it waits on, a resume
    asks the task actor for its move, and any other exit names the status it moves to over the `etag` read now."""
    match tool["name"]:
        case "board_park":
            until = arguments["until"].strip()
            ref = _task_ref(task, until)
            commit = arguments.get("commit")
            added = {"commit": commit.strip()} if commit else {}
            waits = (
                {"dependencies": [ref]}
                if ref
                else {"startCriteria": [{**each, **added} for each in start_criteria([until])]}
            )
            return {"changes": {**waits, "parkNote": arguments["checkpoint"]}, "comment": arguments["reason"]}
        case "board_resume":
            return {"moveTo": tool["to"], "comment": "Asked to resume."}
        case _:
            return {"etag": etag(), "changes": {"status": tool["to"]}}


def _task_ref(task: str, until: str) -> str | None:
    """`until` as the key of a task of `task`'s board, whole or one of its criteria (`<key>#<n>`), in the case the prefix is
    written in; None when it names no such task."""
    prefix = task.rpartition("-")[0]
    named = re.fullmatch(rf"{re.escape(prefix)}-(\d+(?:\.\d+)*(?:#\d+)?)", until, re.IGNORECASE)
    return f"{prefix}-{named[1]}" if named else None


def lane_of(base: str, task: str, cut_off: threading.Event | None = None) -> str | None:
    """The lane the board holds `task` in, archived (a finished one) or not; None when it holds none or cannot be asked,
    which warns and sets `cut_off`, so the next board read tells the session its tools changed."""
    try:
        query = urllib.parse.urlencode({"filter": f"id={task}", "pageSize": 1})
        items = agent_wire.read_json(base, f"/api/v1/tasks?{query}")["tasks"]
    except agent_wire.CliError as exc:
        logging.getLogger(__name__).warning(
            "the lane of %s could not be read, so its tools are the unworked list: %s", task, exc
        )
        if cut_off:
            cut_off.set()
        return None
    return items[0]["state"] if items else None


def _skill_text(root: Path, name: str) -> str:
    """The body of the project's skill `name` (`plugin:skill` reads `skill`), else the instruction to invoke it."""
    leaf = name.rsplit(":", 1)[-1]
    for directory in (".claude/skills", ".agents/skills") if _SKILL.match(leaf) else ():
        path = root / directory / leaf / "SKILL.md"
        if path.is_file():
            return path.read_text()
    return f"Invoke the skill `{name}`."


def served_lanes(base: str) -> dict[str, Any]:
    """Each lane's surface, read off the Board machine the server at `base` serves."""
    _, body = agent_wire.get(base, "/api/v1/machines/board")
    return lanes_of(body)


def step_environment(caller: Caller, base: str, service: Mapping[str, str]) -> dict[str, str]:
    """The environment of a session's command step: the service's own, less what only the service's processes read,
    naming the caller's session as the writer of the step's board writes, as an agent shell does."""
    env = {k: v for k, v in service.items() if not k.startswith(_SERVICE_ONLY)}
    env |= {"STARPULSE_URL": base, "STARPULSE_HARNESS": "claude-code"}
    if caller.session:
        env |= {"STARPULSE_SESSION": caller.session, "CLAUDE_CODE_SESSION_ID": caller.session}
    if caller.task:
        env["STARPULSE_TASK"] = caller.task
    return env


class Reads:
    """What every session of one server reads or builds alike, done once however many ask together and, unless asked not
    to, kept until the service restarts. The Board machine changes without one, so what is read off it is kept under
    `activation`'s value, which moves at each activation of it. Callers that ask while a read is under way share its
    outcome; one that fails or comes back empty is not kept, so the next caller reads again."""

    def __init__(self, activation: Callable[[], Hashable] | None = None) -> None:
        self._kept: dict[Hashable, Future[Any]] = {}
        self._finding = threading.Lock()
        self.cut_off = threading.Event()  # a session was served the stopgap tools since the board was last read
        self.activation = activation  # None: an activation goes unnoticed, so the Board machine's lanes are not kept

    def once[T](self, key: Hashable, read: Callable[[], T], *, keep: bool = True) -> T:
        with self._finding:
            pending = self._kept.get(key)
            if first := pending is None:
                pending = self._kept[key] = Future()
        if first:
            try:
                pending.set_result(read())
            except BaseException as exc:  # every waiter is told, or it would wait for good
                pending.set_exception(exc)
            if not keep or pending.exception() or not pending.result():
                with self._finding:
                    del self._kept[key]
        return pending.result()


def served_fingerprint(document: Mapping[str, Any], board: Mapping[str, LocalTool]) -> str:
    """The digest of every tool the service can serve over the API `document`, whatever the caller, with `board`'s own."""
    every = [(t.name, t.description, t.schema) for t in api_tools(document, True, held=False)]
    # the checkout's own text (`deliver` names its pull request template) is no change to what is served
    kept = {**command_tools(None, None), **board}
    return fingerprint([*every, *((name, t.description, t.schema) for name, t in kept.items())])


def session_tools(
    base: str,
    caller: Caller,
    service: Mapping[str, str] = os.environ,
    served: Callable[[str], None] = lambda fingerprint: None,
    reads: Reads | None = None,
    retell: Callable[[str, str], None] = lambda fingerprint, session: None,
    *,
    document: Callable[[], Mapping[str, Any]],
    search_url: str | None = None,
) -> LaneTools:
    """The tools of `caller`'s session against the service at `base`: the lane of the task it holds, and none of a lane's
    exits when it holds none. The board that cannot be read serves `board_incident` alone, which publishes straight to NATS.
    `served` is told the fingerprint of every tool the service can serve (any caller's, whatever its lane) once the board's
    API document is read, so a change to it is a change a session started before must restart to see. `retell` is told
    that fingerprint and a session to list its tools again: every listening session (none named) at the first read of a
    board after a caller was served the stopgap, and the caller's own after a declared tool moved its task to another
    lane (every one for a caller that names no session). `reads` holds what the server's other sessions already read, the task prefix, that document and the tools built
    from it; the lane and the checkout are the caller's own, read for it alone."""
    reads = reads or Reads()
    if caller.worktree and not _is_checkout(caller.worktree):
        caller = caller._replace(worktree=None)
    environ = step_environment(caller, base, service)
    server = agent_wire.server_url(base, environ)
    root, task = caller.worktree, caller.task
    try:
        prefix = reads.once("prefix", lambda: agent_wire.read_json(server, "/api/v1/board")["taskPrefix"])
    except agent_wire.CliError:
        reads.cut_off.set()
        local = {"board_incident": board_tools.tools(server, environ)["board_incident"]}
        return LaneTools(None, dict, lambda: None, lambda body: (501, {}), lambda name: "", local=local, unread=True)
    if task is not None and not (keys := native_keys(prefix)).matches(task):
        task = None  # a header that names no task of this board is a session on none
    elif task is not None:
        task = keys.canonical(task)
    board = board_tools.tools(server, environ, search_url)
    local = {**command_tools(root, task, environ), **board}

    def read_document() -> Mapping[str, Any]:
        api = document()
        served(served_fingerprint(api, board))
        return api

    def list_again(session: str = "") -> None:
        retell(served_fingerprint(reads.once("document", read_document), board), session)

    if reads.cut_off.is_set():
        list_again()
        reads.cut_off.clear()  # only once told: a failed read leaves the next caller to tell

    def lanes() -> dict[str, Any]:
        moved = reads.activation() if reads.activation else None  # before the read: one activated during it reads again
        return reads.once(("lanes", moved), lambda: served_lanes(server), keep=reads.activation is not None)

    def built(worked: bool, held: bool) -> list[ApiTool]:
        api = reads.once("document", read_document)
        return reads.once((worked, held), lambda: api_tools(api, worked, held=held))

    def lane_api(lane: str | None) -> list[ApiTool]:
        return built(lane is not None and lanes().get(lane, {}).get("worked", True), task is not None)

    def etag_in(lane: str) -> str:
        found = agent_wire.get_task(server, cast(str, task)) or {}
        if found.get("state") != lane:  # the exit was chosen from that lane's tools, so another lane refuses it
            raise agent_wire.CliError("refused", f"{task} left {lane} before this exit was sent: read it again")
        return found["etag"]

    writer = {"actor": "agent", **writer_of(environ)}
    return LaneTools(
        task,
        lanes,
        lambda: lane_of(server, task, reads.cut_off) if task else None,
        # only an exit tool writes through this, and a session on no task is listed none
        lambda body: agent_wire.patch(server, f"/api/v1/tasks/{task}", {**body, **writer}),
        lambda name: _skill_text(root, name) if root else f"Invoke the skill `{name}`.",
        (lambda allowed: scope(root, allowed)) if root else (lambda allowed: None),
        lane_api,
        lambda tool, arguments: send(server, tool, arguments, environ),
        local,
        declared=partial(agent_commands.declared_tools, root, environ) if root else dict,
        project=partial(agent_commands.load_project, root) if root else Project,
        api_names=lambda: (tool.name for tool in built(True, False)),
        etag=etag_in,
        announce=partial(list_again, caller.session),
    )


def mcp_app(
    document: Callable[[], Mapping[str, Any]],
    served: Callable[[str], None] = lambda fingerprint: None,
    retell: Callable[[str, str], None] = lambda fingerprint, session: None,
    activation: Callable[[], Hashable] | None = None,
    search_url: str | None = None,
) -> StarletteWithLifespan:
    """The ASGI app of the shared server, answering at `/mcp`: stateless, so each request stands alone and a restart of
    the service leaves a session nothing to reconnect. `document` is the OpenAPI document of the app it is mounted on,
    which its API tools are built from; `served` is told the fingerprint of the tools it serves, `retell` again when the
    listening sessions must list them again; `activation` moves at each activation of the Board machine; `search_url`
    is the task search `board_search` asks."""
    reads = Reads(activation)
    make = partial(session_tools, served=served, reads=reads, retell=retell, document=document, search_url=search_url)
    return shared_server(lambda caller, base: make(base, caller)).http_app(
        path="/mcp", stateless_http=True, host_origin_protection=False
    )
