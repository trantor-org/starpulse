"""The MCP server the StarPulse service serves its agent sessions: the board tools and, for a session holding a task, the
exit tools of its lane.

A lane's `tools` scope the harness's own tools (`native_scope`); its exit tools are served here, generated from the lane's
exits in the policy `/api/v1/machines` serves. A call to any other tool is refused before anything runs, and an exit that
lands the task in a lane answers with that lane's name. A session on no task is served every board tool and no
exit. FastMCP owns the protocol; `LaneTools` owns the lane.

One endpoint serves every session, over stateless streamable HTTP, so a restart of the service or a rebuilt worktree
venv leaves nothing for a session to reconnect. Each request names its caller in the headers `.mcp.json` fills from the
environment the board launched the session with (`Caller`): the task it holds, its worktree, its Claude session and the
settings folder it runs under, which tells its account. Its command steps run, and its worktree is scoped, on that
account's machine alone; a caller whose account is not known is refused both and told why.

An exit, and a write whose tool takes a `request_key`, is sent under one. While no answer comes the key is kept, so the same call
made again carries it and the server applies the write once; after an answer the same call is a new write.
"""

import asyncio
import contextlib
import functools
import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Hashable, Iterable, Mapping, Sequence
from concurrent.futures import Future
from contextvars import ContextVar
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple, NoReturn, cast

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

from starpulse.contracts.requests import agent_key
from starpulse.contracts.requests.tool_arguments import OLD_LIST, InvalidArguments, Text, schema_of
from starpulse.contracts.requests.writer import CLOUD
from starpulse.contracts.requests.writer import HEADER as WRITER_HEADER
from starpulse.contracts.sessions.harness import ANSWER_WITHIN_S, Harness
from starpulse.sessions import hook_rules
from starpulse.sessions.ports.harness import Account
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError
lazy from starpulse.agent_tools.board import board_tools
lazy from starpulse.agent_tools.board.task_writes import start_criteria
lazy from starpulse.agent_tools.client import api_client
lazy from starpulse.agent_tools.serving.native_scope import scope_through
lazy from starpulse.agent_tools.serving.openapi_tools import ApiTool, api_tools, missed, send, writer_of
lazy from starpulse.agent_tools.serving.stopping import STOPPING
lazy from starpulse.agent_tools.serving.task_replies import ReadMemory
lazy from starpulse.agent_tools.steps import command_steps
lazy from starpulse.agent_tools.steps.project import Project
lazy from starpulse.board.model.lane_surface import arguments_of, lanes_of
lazy from starpulse.contracts.tasks.keys import native_keys
lazy from starpulse.event_log.state.served_tools import fingerprint

__all__ = [
    "Caller",
    "LaneTools",
    "LocalTool",
    "caller_of",
    "command_tools",
    "served_fingerprint",
    "served_lanes",
    "shared_server",
]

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
#: The tool whose `session` argument names whose records to read, not the caller.
_READS_A_SESSION = "board_session_records"
#: The arguments of `board_batch` that list its writes, each naming its own writer.
_BATCHED = ("creates", "patches")
#: What an exit tool's description says beyond its move, for one an agent cannot call from the schema alone: when to
#: call it and a call that works.
_USES = {
    "board_park": (
        " Use it when the work cannot go on until a task or event, instead of ending the turn to wait or polling: the "
        "task resumes by itself once `until` is met. A question only the operator can answer is board_ask. To wait for "
        "a merged change to be live, name its deploy event with `commit`, never the merged task. Example: "
        '{"until": "PROJ-1", "reason": "waits on PROJ-1\'s fix", '
        '"checkpoint": {"state": "built; one test fails on the open bug", "next": "rerun that test", '
        '"tried": "nothing", "files": "test_map.py fails on the bug"}}'
    )
}
#: How long `board_ask` waits for the project's `ask-search` step before it answers without it.
ASK_SEARCH_SECONDS = 30.0
#: When the tool call being answered reached the server; unset for a call made with no server.
_CALLED_AT: ContextVar[float] = ContextVar("called_at")


def answer_within(harness: str) -> float:
    """Seconds a caller of `harness` is left waiting on a command step, counted from the call."""
    return ANSWER_WITHIN_S.get(harness, ANSWER_WITHIN_S[Harness.CLAUDE_CODE])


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
        scoped: Callable[[list[str]], None] = lambda tools: None,
        api: Callable[[str | None], list[ApiTool]] = lambda lane: [],
        send: Callable[[ApiTool, dict[str, Any]], tuple[int, Any]] = lambda tool, arguments: (501, "no server"),
        local: Mapping[str, LocalTool] | None = None,
        unread: bool = False,
        project: Callable[[], Project] = lambda: Project(),
        api_names: Callable[[], Iterable[str]] = tuple,
        ask_search: Callable[[str], str] = lambda question: "",
        keyed: str = "",
    ) -> None:
        self._keyed_session = keyed  # the session the caller's agent key names, "" with no key
        self.unread = unread  # the board could not be read, so these tools are a stopgap no caller keeps
        self._task, self._lanes, self._lane_of, self._write = task, lanes, lane_of, write
        self._scoped, self._api, self._send, self._local = scoped, api, send, local or {}
        self._project = project  # read on each request, so an edit of the worktree's config is heard
        self._api_names = api_names  # every API tool's name, whatever the lane and the caller
        self._ask_search = ask_search  # what an ask's reply adds, run once the ask is written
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
                "Park a task on another task with `board_edit` of `dependencies` as the only change, no `etag`."
            )
        return self._entered(*self._scope())

    def listed(self) -> list[tuple[str, str, Mapping[str, Any]]]:
        """The name, description and input schema of each tool the held lane serves."""
        lane = self._lane_of()
        return [
            *(
                (t["name"], f"Fire {t['event']}: the task moves to {t['to']}.{_USES.get(t['name'], '')}", t["schema"])
                for t in self._exits(lane)
            ),
            *((t.name, t.description, t.schema) for t in self._api(lane)),
            *((name, t.description, t.schema) for name, t in self._local.items()),
        ]

    def read_only(self) -> frozenset[str]:
        """The tools listed as changing nothing."""
        return frozenset(name for name, tool in self._local.items() if tool.read_only)

    def always_loaded(self) -> frozenset[str]:
        """The tools the project's config names to load up front. One name no session in any lane is served refuses the
        whole list, with a warning, as does a config that cannot be read.
        Lanes that cannot be read leave the list unchecked, so a passing fault of the board defers no tool."""
        try:
            project = self._project()
        except api_client.CliError as exc:
            logging.getLogger(__name__).warning("no tool is loaded up front: %s", exc)
            return frozenset()
        named = frozenset(project.always_load)
        unknown = named - self._local.keys()
        if unknown:
            unknown -= set(self._api_names())
            try:  # the lanes are read only for a name nothing else serves, which is an exit tool's or nobody's
                lanes = self._lanes() if unknown else {}
            except api_client.CliError:
                return named
            unknown -= {tool["name"] for lane in lanes.values() for tool in lane.get("exits", [])}
            if unknown:
                logging.getLogger(__name__).warning(
                    "no tool is loaded up front: config: project.always_load: %s: no tool of that name is served",
                    ", ".join(map(repr, sorted(unknown))),
                )
                return frozenset()
        return named

    def _scope(self) -> tuple[str | None, str]:
        """Scope the harness's tools to the task's lane: the lane, and what to tell the session when its scope was not
        written. A lane that cannot be read leaves the scope as it was."""
        # read inside the lock, so a call that read an earlier lane never writes its tools after a later one's
        with self._scoping:
            if lane := self._lane_of():
                try:
                    self._scoped(self._lanes().get(lane, {}).get("tools", []))
                except MultiplexerError as exc:
                    return lane, f" {self._task}'s tool scope was not written, so the tools are as they were: {exc}"
        return lane, ""

    def _entered(self, lane: str | None, unwritten: str) -> str:
        """What the session is told on holding `lane`: where its task is."""
        if not lane:
            return f"{self._task}'s lane could not be read, so this server lists no exit tools and leaves the tools as they were."
        return f"{self._task} is now in {lane}.{unwritten}"

    def _exits(self, lane: str | None) -> list[dict[str, Any]]:
        return self._lanes().get(lane, {}).get("exits", []) if lane else []

    def _call_api(self, name: str, arguments: object, lane: str | None) -> tuple[str | InvalidArguments, bool, bool]:
        """The reply to an API tool's call made while the task is in `lane`, whether it is an error, and whether the write
        it made moved the task to another lane, which rescopes the harness's tools."""
        api = self._api(lane)
        tool = next((tool for tool in api if tool.name == name), None)
        if tool is None:
            served = [t["name"] for t in self._exits(lane)] + [t.name for t in api]
            held = ", ".join([*served, *self._local]) or "none"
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
        except api_client.CliError as exc:
            return f"{name}: {exc}", True, False
        except (OSError, httpx2.HTTPError) as exc:
            landed = "" if tool.method.lower() == "get" else ", so the write may have landed"
            if "requestId" in sent:
                landed += "; send the same call again, it applies once"
            return f"{name}: no answer ({exc}){landed}", True, False
        if status == 422 and (
            faults := api_client.refusal_of(body).fields.get("detail")
        ):  # the request model refused it
            return self._invalid(name, faults, name, list(tool.schema.get("properties", {}))), True, False
        text = body if isinstance(body, str) else json.dumps(body)
        if name == "board_ask" and status < 400:
            text += self._ask_search(sent["question"])
        if status >= 400 or tool.method.lower() == "get" or (unwritten := self._moved_from(lane)) is None:
            return text, status >= 400, False
        return text + unwritten, False, True

    def _moved_from(self, lane: str | None) -> str | None:
        """None while the task does not read as in another lane than `lane`. A move rescopes the harness's tools and
        answers what `_scope` has to tell of it."""
        if not (now := self._lane_of()) or now == lane:
            return None
        return self._scope()[1]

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

    def _other_session(self, name: str, arguments: object) -> str:
        """A session the call of `name` writes as that the caller's key does not name, "" for none."""
        if not self._keyed_session or name == _READS_A_SESSION or not isinstance(arguments, Mapping):
            return ""
        listed = (arguments.get(part) for part in _BATCHED)
        writes = [arguments, *(write for batch in listed if isinstance(batch, list) for write in batch)]
        named = (write.get("session") for write in writes if isinstance(write, Mapping))
        return next((str(session) for session in named if session and session != self._keyed_session), "")

    def call(self, name: str, arguments: object) -> tuple[str | InvalidArguments, bool, bool]:
        """The reply to one tool call, its text or the refusal of its arguments, whether it is an error, and whether the
        call moved the task into a lane."""
        if other := self._other_session(name, arguments):
            reason = f"your agent key names this session, not {other}: leave `session` out"
            return json.dumps({"ok": False, "reason": reason, "skill": ""}), True, False
        if local := self._local.get(name):
            read = self._validated(name, local.model, arguments)
            if isinstance(read, InvalidArguments):
                return read, True, False
            document, error = local.call(read)
            return json.dumps(document), error, False
        lane = self._lane_of()  # read for each call: the task actor moves a task between two of them
        tool = next((tool for tool in self._exits(lane) if tool["name"] == name), None)
        if tool is None:
            return self._call_api(name, arguments, lane)
        read = self._validated(name, arguments_of(name), arguments)
        if isinstance(read, InvalidArguments):
            return read, True, False
        # exit tools are listed only for a held task
        try:
            body = exit_body(tool, cast(str, self._task), read)
            status, reply = self._keyed(name, body, lambda: self._write(body))
        except api_client.CliError as exc:
            return json.dumps({"ok": False, "reason": str(exc), "skill": ""}), True, False
        if status >= 300:
            reason = api_client.said(reply) or f"the server answered {status}"
            skill = api_client.refusal_of(reply).fields.get("skill", "")
            return json.dumps({"ok": False, "reason": reason, "skill": skill}), True, False
        if "event" in body and not reply.get(
            "occurredOn"
        ):  # the task actor makes the move later, so the lane still holds
            return f"Asked the task actor to move {self._task} to {body['to']}.", False, False
        return self._entered(*self._scope()), False, True


class _LaneTool(Tool):
    """One tool of the held lane: FastMCP lists it and routes its call to `LaneTools`, which validates and refuses."""

    lane: Any = Field(exclude=True)
    upfront: bool = Field(False, exclude=True)

    def to_mcp_tool(self, **overrides: Any) -> Any:
        meta = {"anthropic/alwaysLoad": True} if self.upfront else None
        return super().to_mcp_tool(**{"title": None, "_meta": meta, **overrides})

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        # off the event loop: a command step can run for minutes while the session calls other tools
        if self.name in _STEPS and (stopping := _stopping()):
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
    except RuntimeError:  # a server answering in-process has no request and no stop to hear of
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
    board did not launch the session with is empty. `config_dir` is as `Registration` holds it. `harness` is what the
    caller writes as when no session row can say, empty but for a cloud session. `key` is the session's agent key, which
    names the session whether or not a header does."""

    task: str | None = None
    worktree: Path | None = None
    session: str = ""
    config_dir: str | None = None
    harness: str = ""
    key: str = ""


_CALLER_HEADERS = ("x-starpulse-task", "x-starpulse-worktree", "x-starpulse-session")
#: The callers whose tools a server keeps, each holding the unanswered keys of its writes; the oldest is dropped past this.
_CALLERS = 256


class _CallerEnviron(Mapping[str, str]):
    """One caller's writer environment: `STARPULSE_HARNESS` is the session row's name on each read, so a tool set kept
    from before the row existed still writes as that session."""

    def __init__(self, held: Mapping[str, str], harness: Callable[[], str]) -> None:
        self._held = dict(held)
        self._harness = harness

    def __getitem__(self, key: str) -> str:
        if key == "STARPULSE_HARNESS":
            return self._harness()
        return self._held[key]

    def __iter__(self):
        return iter(self._named())

    def __len__(self) -> int:
        return len(self._named())

    def items(self):
        return self._named().items()

    def _named(self) -> dict[str, str]:
        return {**self._held, "STARPULSE_HARNESS": self._harness()}


def caller_of(headers: Mapping[str, str]) -> Caller:
    """The caller `headers` name: the ones `.mcp.json` fills from the environment the board launched the session with.
    Cursor sends `${env:NAME}` as written when the variable is unset, which names nothing.

    The writer header naming the cloud harness on a request with no agent key is a cloud session's, forwarded by the
    remote listener: it holds no task and no worktree, and its command steps run on the account of the default settings folder."""
    key = (headers.get(agent_key.HEADER.lower()) or "").strip()
    key = "" if key.startswith("${env:") else key
    if not key and headers.get(WRITER_HEADER.lower()) == CLOUD:
        return Caller(config_dir="", harness=CLOUD)
    sent = ((headers.get(name) or "").strip() for name in _CALLER_HEADERS)
    task, worktree, session = ("" if value.startswith("${env:") else value for value in sent)
    config_dir = headers.get(hook_rules.CONFIG_DIR_HEADER.lower())
    if config_dir is not None:
        config_dir = None if config_dir.startswith("${env:") else config_dir.strip()
    return Caller(task or None, Path(worktree) if worktree else None, session or key_session(key), config_dir, key=key)


def key_session(key: str) -> str:
    """The session `key` names, "" for no key or one this server did not sign."""
    try:
        writer = agent_key.named_by(key) if key else ""
    except agent_key.Forged:
        return ""
    return writer.rpartition(":")[2]


class _Entered(Middleware):
    """Tells each session, on its handshake, where its task is: its caller's `start()`."""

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


class _Timed(Middleware):
    """Notes when a tool call reached the server: its caller's limit counts from then, the building of its tools
    included."""

    async def on_call_tool(self, context: MiddlewareContext, call_next: CallNext) -> Any:
        _CALLED_AT.set(time.monotonic())  # each request runs in its own context, which its worker thread copies
        return await call_next(context)


class _NoExtensions(Middleware):
    """FastMCP advertises its MCP Apps UI extension on every server; neither handshake of this one carries it."""

    async def on_initialize(self, context: MiddlewareContext, call_next: CallNext) -> Any:
        return _without_extensions(await call_next(context))

    async def on_discover(self, context: MiddlewareContext, call_next: CallNext) -> Any:
        return _without_extensions(await call_next(context))


def _without_extensions(result: Any) -> Any:
    result.capabilities.extensions = None
    return result


def _server(provider: _LaneProvider) -> FastMCP:
    """A server of `provider`'s tools: FastMCP's extras (prompts, resources, logging, schema rewrites) are left off the
    wire."""
    server = FastMCP("starpulse-lane", version="1", providers=[provider], dereference_schemas=False)
    for method in ("prompts/list", "resources/list", "logging/setLevel"):
        server._mcp_server._request_handlers.pop(method, None)  # an advertised capability follows its handler
    server.add_middleware(_NoExtensions())
    server.add_middleware(_Timed())
    return server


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

    server = _server(_LaneProvider(resolve))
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
    worktree: str | SkipJsonSchema[None] = Field(None, description="the checkout to deliver (default: `cwd`)")
    task: str | SkipJsonSchema[None] = Field(None, description="the task (default: the task the session holds)")
    cwd: str | SkipJsonSchema[None] = Field(None, description=_CWD)


#: Answers the adapter of a session's account and the variables its steps are run with there; `MultiplexerError` says why
#: nothing reaches the session's machine.
Reach = Callable[[], tuple[Multiplexer, Mapping[str, str]]]


def command_tools(
    root: Path | None,
    task: str | None,
    reach: Reach,
    refused: Callable[[], str] = lambda: "",
    harness: Callable[[], str] = lambda: "claude-code",
) -> dict[str, LocalTool]:
    """`command_run`, `command_show` and `deliver` for `root`, the session's folder, and its repository when it is in one;
    `task` fills `{task}` when a call names none. `root` and each `cwd` are folders of the machine `reach` answers, where
    a step runs with `reach`'s variables added, its `WORKSPACE` the checkout it runs in. A caller nothing reaches is
    refused with the reason, as is every step while `refused` gives one."""

    def reached() -> tuple[Multiplexer, Mapping[str, str]]:
        try:
            return reach()
        except MultiplexerError as exc:
            raise api_client.CliError("refused", f"nothing ran: {exc}") from exc

    def deadline() -> float:
        """When the caller of the call being answered stops waiting, which each read of its folders must beat."""
        return _CALLED_AT.get(time.monotonic()) + answer_within(harness())

    def session_root(route: Multiplexer, by: float) -> Path | None:
        """`root`, checked at each call, so a route that is down fails it by its reason."""
        return root if root and _is_session_folder(root, route, by) else None

    def answered(
        arguments: dict[str, Any], step: Callable[[Path, Multiplexer, Mapping[str, str]], dict[str, Any]]
    ) -> tuple[dict[str, Any], bool]:
        try:
            if why := refused():
                raise api_client.CliError("refused", why)
            route, environ = reached()
            by = deadline()
            mine = session_root(route, by)
            if not (named := arguments.get("cwd") or mine):
                raise api_client.CliError("refused", "this session has no worktree: name the checkout in `cwd`")
            directory = Path(named)
            # the session's own folder passes; any other must be a git checkout, of the same repository
            if directory != mine and (
                not directory.is_absolute()
                or not _repository(directory, route, by)
                or mine
                and not _same_repository(directory, mine, route, by)
            ):
                raise api_client.CliError("refused", f"cwd {directory} is no checkout of the repository at {mine}")
            document = step(directory, route, environ)
        except api_client.CliError as exc:
            return {"error": str(exc), "code": exc.code, **exc.extra}, True
        return document, document.get("ok") is False and not document["pending"]

    def again(arguments: dict[str, Any], name: str = "") -> bool:
        try:
            route, _ = reached()
            by = deadline()
            directory = arguments.get("cwd") or session_root(route, by)
            return bool(directory) and command_steps.may_call_again(
                Path(directory), name or arguments["name"], route, by
            )
        except api_client.CliError:
            return False

    def run(arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        started = _CALLED_AT.get(None)
        return answered(
            arguments,
            lambda directory, route, environ: command_steps.run(
                directory,
                arguments["name"],
                task=arguments.get("task") or task,
                values={k: v if isinstance(v, str) else json.dumps(v) for k, v in arguments.get("args", {}).items()},
                extra=arguments.get("extra", []),
                env={**environ, "WORKSPACE": str(directory)},
                answer_within=answer_within(harness()),
                started=started,
                route=route,
            ),
        )

    def show(arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        return answered(
            arguments,
            lambda directory, route, _: command_steps.show(
                directory, arguments["name"], route, arguments.get("cwd"), deadline()
            ),
        )

    def deliver(arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        named = {key: arguments[key] for key in ("message", "body", "worktree") if key in arguments}
        return run({**{k: v for k, v in arguments.items() if k in ("task", "cwd")}, "name": "deliver", "args": named})

    template = None
    # a caller nothing reaches is named none here; each step says why
    with contextlib.suppress(api_client.CliError):
        route, by = reached()[0], deadline()
        if (mine := session_root(route, by)) and (found := command_steps.pr_template(mine, route, _left(by))):
            template = found.relative_to(mine).as_posix()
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


def _left(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())


def _git(directory: Path, *args: str, route: Multiplexer, by: float) -> str:
    """What `git -C directory` prints on `route`'s machine, empty when it fails; one still running at `by` is refused."""
    # an adapter merges standard error into the output, so it is dropped there
    command = ["sh", "-c", 'exec "$@" 2>/dev/null', "sh", "git", "-C", str(directory), *args]
    ran = command_steps.asked(route, command, timeout=_left(by))
    return "" if ran.exit_code else ran.output.strip()


def _is_session_folder(directory: Path, route: Multiplexer, by: float) -> bool:
    """Whether a header's `directory` can be its session's root: a folder holding a settings file, or the top of a git
    checkout, on `route`'s machine. Any other path is no root."""
    return command_steps.holds_project(directory, route, _left(by)) or (
        _git(directory, "rev-parse", "--show-toplevel", route=route, by=by) == str(directory)
    )


def _repository(directory: Path, route: Multiplexer, by: float) -> str:
    """The git directory every worktree of `directory`'s repository shares; empty when it is in none."""
    return _git(directory, "rev-parse", "--path-format=absolute", "--git-common-dir", route=route, by=by)


def _same_repository(directory: Path, root: Path, route: Multiplexer, by: float) -> bool:
    """Whether two checkouts are of one repository: worktrees share a git directory, clones the URL `origin` resolves
    to, as a clone made from a rewritten URL stores it."""
    if _repository(directory, route, by) == _repository(root, route, by):
        return True
    origin = _git(directory, "remote", "get-url", "origin", route=route, by=by)
    return bool(origin) and origin == _git(root, "remote", "get-url", "origin", route=route, by=by)


def _unreached(caller: Caller | None = None) -> NoReturn:
    raise MultiplexerError("no account's machine is reached")


def exit_body(tool: Mapping[str, Any], task: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The body that fires the exit `tool` for `task`: a park's edit names what it waits on, and any other exit is the
    `event` `POST /api/v1/machines/board:transition` takes, a resume with the comment its request needs."""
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
        case name:
            why = {"comment": "Asked to resume."} if name == "board_resume" else {}
            return {"key": task, "event": tool["event"], "to": tool["to"], **why}


def _task_ref(task: str, until: str) -> str | None:
    """`until` as the key of a task of `task`'s board, whole or one of its criteria (`<key>#<n>`), in the case the prefix is
    written in; None when it names no such task."""
    prefix = task.rpartition("-")[0]
    named = re.fullmatch(rf"{re.escape(prefix)}-(\d+(?:\.\d+)*(?:#\d+)?)", until, re.IGNORECASE)
    return f"{prefix}-{named[1]}" if named else None


def lane_of(lane_in: Callable[[str], str | None], task: str, cut_off: threading.Event) -> str | None:
    """The lane `lane_in` finds `task` in; None when it holds none or cannot be read, which warns and sets `cut_off`, so
    the next board read tells the session its tools changed."""
    try:
        return lane_in(task)
    except Exception as exc:  # the session keeps its unworked tools, `board_incident` among them
        logging.getLogger(__name__).warning(
            "the lane of %s could not be read, so its tools are the unworked list: %s", task, exc
        )
        cut_off.set()
        return None


def served_lanes(base: str) -> dict[str, Any]:
    """Each lane's surface, read off the Board machine the server at `base` serves."""
    _, body = api_client.get(base, "/api/v1/machines/board")
    return lanes_of(body)


def step_environment(caller: Caller, base: str, service: Mapping[str, str], harness: str) -> dict[str, str]:
    """The environment of a session's command step: the service's own, less what only the service's processes read,
    naming the caller's session as the writer of the step's board writes, as an agent shell does."""
    env = {k: v for k, v in service.items() if not k.startswith(_SERVICE_ONLY)}
    env |= {"STARPULSE_URL": base, "STARPULSE_HARNESS": harness}
    if caller.session:
        env |= {"STARPULSE_SESSION": caller.session, "CLAUDE_CODE_SESSION_ID": caller.session}
    if caller.task:
        env["STARPULSE_TASK"] = caller.task
    if caller.key:
        env[agent_key.VARIABLE] = caller.key
    return env


class Reads:
    """What every session of one server reads or builds alike, done once however many ask together and, unless asked not
    to, kept until the service restarts. The Board machine changes without one, so what is read off it is kept under
    `activation`'s value, which moves at each activation of it. Callers that ask while a read is under way share its
    outcome; one that fails or comes back empty is not kept, so the next caller reads again. `memory` is what every
    reader of the server has read of each task."""

    def __init__(self, activation: Callable[[], Hashable] | None = None) -> None:
        self._kept: dict[Hashable, Future[Any]] = {}
        self._finding = threading.Lock()
        self.cut_off = threading.Event()  # a session was served the stopgap tools since the board was last read
        self.activation = activation  # None: an activation goes unnoticed, so the Board machine's lanes are not kept
        self.memory = ReadMemory()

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
    kept = {**command_tools(None, None, _unreached), **board}
    return fingerprint([*every, *((name, t.description, t.schema) for name, t in kept.items())])


def session_tools(
    base: str,
    caller: Caller,
    service: Mapping[str, str] = os.environ,
    served: Callable[[str], None] = lambda fingerprint: None,
    reads: Reads | None = None,
    retell: Callable[[str], None] = lambda fingerprint: None,
    *,
    document: Callable[[], Mapping[str, Any]],
    search_url: str | None = None,
    lane_in: Callable[[str], str | None],
    account_of: Callable[[Caller], tuple[Account, Multiplexer]] = _unreached,
    machine_of: Callable[[str], tuple[Account, Multiplexer] | None] = lambda session: None,
    refused_of: Callable[[Caller], str] = lambda caller: "",
    harness_of: Callable[[str], str | None] = lambda session: None,
) -> LaneTools:
    """The tools of `caller`'s session against the service at `base`: the lane of the task it holds, and none of a lane's
    exits when it holds none. The board that cannot be read serves `board_incident` alone, which publishes straight to NATS.
    `served` is told the fingerprint of every tool the service can serve (any caller's, whatever its lane) once the board's
    API document is read, so a change to it is a change a session started before must restart to see. `retell` is told
    that fingerprint, for every listening session to list its tools again, at the first read of a board after a caller was
    served the stopgap. `reads` holds what the server's other sessions already read, the task prefix, that document and
    the tools built from it; the lane and the checkout are the caller's own, read for it alone. `lane_in` answers a task's lane inside the
    server's own process. `account_of` answers the caller's account and its adapter, which its worktree is scoped and its
    command steps run through, or raises `MultiplexerError` saying why it has none; it is asked at each use, as a claim
    can give a session its account. `machine_of` is
    `board_tools.records_of_session`'s. `harness_of` answers the harness of the calling session's row; a caller that
    names its own `harness` writes as that, and one with neither as `claude-code`."""
    reads = reads or Reads()

    def harness() -> str:
        return caller.harness or (harness_of(caller.session) if caller.session else None) or "claude-code"

    environ = _CallerEnviron(step_environment(caller, base, service, harness()), harness)
    server = api_client.server_url(base, environ)
    folder = caller.worktree if caller.worktree and caller.worktree.is_absolute() else None
    task = caller.task
    keyed = key_session(caller.key)
    try:
        prefix = reads.once("prefix", lambda: api_client.read_json(server, "/api/v1/board")["taskPrefix"])
    except api_client.CliError:
        reads.cut_off.set()
        local = {"board_incident": board_tools.tools(server, environ)["board_incident"]}
        return LaneTools(None, dict, lambda: None, lambda body: (501, {}), local=local, unread=True, keyed=keyed)
    if task is not None and not (keys := native_keys(prefix)).matches(task):
        task = None  # a header that names no task of this board is a session on none
    elif task is not None:
        task = keys.canonical(task)
    board = board_tools.tools(server, environ, search_url, machine_of=machine_of)

    def reach() -> tuple[Multiplexer, Mapping[str, str]]:
        account, route = account_of(caller)
        # that machine has its own environment, so none of the service's goes with a step
        step_env = _CallerEnviron(step_environment(caller, account.starpulse_url or base, {}, harness()), harness)
        if not account.starpulse_url:  # a step's variables beat the machine's, which name its way back
            step_env = {name: value for name, value in step_env.items() if name not in route.exports}
        return route, step_env

    local = {**command_tools(folder, task, reach, partial(refused_of, caller), harness), **board}

    def read_document() -> Mapping[str, Any]:
        api = document()
        served(served_fingerprint(api, board))
        return api

    if reads.cut_off.is_set():
        retell(served_fingerprint(reads.once("document", read_document), board))
        reads.cut_off.clear()  # only once told: a failed read leaves the next caller to tell

    def lanes() -> dict[str, Any]:
        moved = reads.activation() if reads.activation else None  # before the read: one activated during it reads again
        return reads.once(("lanes", moved), lambda: served_lanes(server), keep=reads.activation is not None)

    def built(worked: bool, held: bool) -> list[ApiTool]:
        api = reads.once("document", read_document)
        return reads.once((worked, held), lambda: api_tools(api, worked, held=held))

    def lane_api(lane: str | None) -> list[ApiTool]:
        return built(lane is not None and lanes().get(lane, {}).get("worked", True), task is not None)

    def exited(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if "event" in body:
            return api_client.post(server, "/api/v1/machines/board:transition", body, environ=environ)
        return api_client.patch(server, f"/api/v1/tasks/{task}", {**body, "actor": "agent", **writer_of(environ)})

    def scoped(allowed: list[str]) -> None:
        if folder:
            scope_through(reach()[0], PurePosixPath(folder), allowed)

    def project() -> Project:
        if not folder:
            return Project()
        try:
            return command_steps.load_project(folder, reach()[0])
        except MultiplexerError as exc:
            raise api_client.CliError("refused", str(exc)) from exc

    def ask_search(question: str) -> str:
        if not folder:
            return ""
        try:
            route, step_env = reach()
        except MultiplexerError as exc:
            return f"\n\n{command_steps.ASK_SEARCH} did not run: {exc}"
        return command_steps.ask_search(folder, question, step_env, ASK_SEARCH_SECONDS, route)

    return LaneTools(
        task,
        lanes,
        lambda: lane_of(lane_in, task, reads.cut_off) if task else None,
        # only an exit tool writes through this, and a session on no task is listed none
        exited,
        scoped,
        lane_api,
        lambda tool, arguments: send(server, tool, arguments, environ, reads.memory),
        local,
        project=project,
        api_names=lambda: (tool.name for tool in built(True, False)),
        ask_search=ask_search,
        keyed=keyed,
    )


def mcp_app(
    document: Callable[[], Mapping[str, Any]],
    served: Callable[[str], None] = lambda fingerprint: None,
    retell: Callable[[str], None] = lambda fingerprint: None,
    activation: Callable[[], Hashable] | None = None,
    search_url: str | None = None,
    *,
    lane_in: Callable[[str], str | None],
    account_of: Callable[[Caller], tuple[Account, Multiplexer]] = _unreached,
    machine_of: Callable[[str], tuple[Account, Multiplexer] | None] = lambda session: None,
    refused_of: Callable[[Caller], str] = lambda caller: "",
    harness_of: Callable[[str], str | None] = lambda session: None,
) -> StarletteWithLifespan:
    """The ASGI app of the shared server, answering at `/mcp`: stateless, so each request stands alone and a restart of
    the service leaves a session nothing to reconnect. `document` is the OpenAPI document of the app it is mounted on,
    which its API tools are built from; `served` is told the fingerprint of the tools it serves, `retell` again when the
    listening sessions must list them again; `activation` moves at each activation of the Board machine; `search_url`
    is the task search `board_search` asks; `lane_in` is the feed's own lane lookup; `account_of`, `machine_of`, `refused_of` and `harness_of` are `session_tools`'s."""
    reads = Reads(activation)
    make = partial(
        session_tools,
        served=served,
        reads=reads,
        retell=retell,
        document=document,
        search_url=search_url,
        lane_in=lane_in,
        account_of=account_of,
        machine_of=machine_of,
        refused_of=refused_of,
        harness_of=harness_of,
    )
    return shared_server(lambda caller, base: make(base, caller)).http_app(
        path="/mcp", stateless_http=True, host_origin_protection=False
    )
