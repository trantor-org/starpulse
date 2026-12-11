"""The MCP server an agent session talks to: the board tools, and for a session holding a task the exit tools of its lane.

A lane's `tools` scope the harness's own tools (`lane_scope`); its exit tools are served here, generated from the lane's
exits in the policy `/api/machines` serves. A call to any other tool is refused before anything runs, and an exit that
lands the task in a lane answers with that lane's bound skill. A session on no task is served every board tool and no
exit. FastMCP owns the protocol; `LaneTools` owns the lane.

An exit, and a write whose tool takes a `request_key`, is sent under one. While no answer comes the key is kept, so the same call
made again carries it and the server applies the write once; after an answer the same call is a new write.
"""

import http.client
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, cast

import anyio.to_thread
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_context
from fastmcp.server.providers import Provider
from fastmcp.tools import Tool
from fastmcp.tools.base import ToolResult
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from mcp.types import TextContent, ToolListChangedNotification
from pydantic import Field

lazy from starpulse.board.model.lane_surface import lanes_of
lazy from starpulse.cli import agent_commands, agent_wire, board_tools, mcp_reexec
lazy from starpulse.cli.agent_tasks import start_criteria
lazy from starpulse.cli.lane_api import ApiTool, api_tools, send, writer_of
lazy from starpulse.cli.lane_scope import scope
lazy from starpulse.contracts.task_keys import native_keys

__all__ = [
    "LaneTools",
    "LocalTool",
    "command_tools",
    "install_stamp",
    "lane_server",
    "main",
    "unavailable_server",
    "served_lanes",
]

_REPLACED = (
    "this server runs starpulse code its .venv has since replaced and could not restart itself on the installed code; "
    "reconnect it with /mcp (or restart the session)"
)
_SKILL = re.compile(r"^[A-Za-z0-9_-]+$")


class LocalTool(NamedTuple):
    """A tool the server runs itself, in every lane: `call` answers with the reply document and whether it is an error."""

    description: str
    schema: dict[str, Any]
    call: Callable[[dict[str, Any]], tuple[dict[str, Any], bool]]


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
        replaced: Callable[[], bool] = lambda: False,
    ) -> None:
        self._task, self._lanes, self._lane_of, self._write, self._skill_text = task, lanes, lane_of, write, skill_text
        self._scoped, self._api, self._send, self._local = scoped, api, send, local or {}
        self._replaced = replaced
        self._scoping = threading.Lock()  # calls run in threads, and a scope is a read, change and write of one file
        self._keying = threading.Lock()  # a call's key is read, set and cleared by overlapping calls
        self._unanswered: dict[str, str] = {}  # the `request_key` of each write sent and not answered, by its call

    def start(self) -> str:
        """Scope the harness's tools to the lane the task is in, and say what the session is told on holding it."""
        if self._task is None:
            return "This session holds no task: it is served the board's reads and writes, and no lane's exit tools."
        return self._entered(self._scope())

    def listed(self) -> list[tuple[str, str, Mapping[str, Any]]]:
        """The name, description and input schema of each tool the held lane serves."""
        return [
            *((t["name"], f"Fire {t['event']}: the task moves to {t['to']}.", t["schema"]) for t in self._exits()),
            *((t.name, t.description, t.schema) for t in self._api(self._lane_of())),
            *((name, t.description, t.schema) for name, t in self._local.items()),
        ]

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

    def _exits(self) -> list[dict[str, Any]]:
        lane = self._lane_of()
        return self._lanes().get(lane, {}).get("exits", []) if lane else []

    def _call_api(self, name: str, arguments: object) -> tuple[str, bool, bool]:
        """The reply to an API tool's call, whether it is an error, and whether the write it made moved the task to
        another lane, which rescopes the harness's tools."""
        lane = self._lane_of()
        api = self._api(lane)
        tool = next((tool for tool in api if tool.name == name), None)
        if tool is None:
            held = ", ".join([t["name"] for t in self._exits()] + [t.name for t in api] + list(self._local)) or "none"
            holder = f"of the lane {self._task} holds" if self._task else "served to a session on no task"
            return f"{name} is not a tool {holder}; its tools: {held}", True, False
        refusal = _refused(tool.schema, arguments)
        if refusal:
            return f"{name}: {refusal}", True, False
        sent = dict(cast(Mapping[str, Any], arguments))
        if self._task and "task" in tool.params:
            sent.setdefault("task", self._task)  # a verb tool of a held task is for it
        try:
            status, body = self._api_send(tool, sent)
        except agent_wire.CliError as exc:
            return f"{name}: {exc}", True, False
        except (OSError, http.client.HTTPException) as exc:
            landed = "" if tool.method.lower() == "get" else ", so the write may have landed"
            if "request_key" in sent:
                landed += "; send the same call again, it applies once"
            return f"{name}: no answer ({exc}){landed}", True, False
        text = body if isinstance(body, str) else json.dumps(body)
        if status >= 400 or tool.method.lower() == "get" or not (moved := self._lane_of()) or moved == lane:
            return text, status >= 400, False
        self._scope()
        return text, False, True

    def _api_send(self, tool: ApiTool, sent: dict[str, Any]) -> tuple[int, Any]:
        """`send`, keyed when `tool` takes a `request_key` and the caller named none."""
        if not ("request_key" in tool.schema.get("properties", {}) or tool.body) or sent.get("request_key"):
            return self._send(tool, sent)
        return self._keyed(tool.name, sent, lambda: self._send(tool, sent))

    def _keyed(self, name: str, sent: dict[str, Any], send: Callable[[], tuple[int, Any]]) -> tuple[int, Any]:
        """`send` after giving `sent` a `request_key`: the key of the same call still unanswered, else a new one."""
        call = json.dumps([name, sent], sort_keys=True)
        with self._keying:
            key = sent["request_key"] = self._unanswered.setdefault(call, uuid.uuid4().hex)
        status, body = send()
        if status < 500:  # a 5xx, a busy 503 among them, says nothing of what an earlier send of the key did
            with self._keying:
                if self._unanswered.get(call) == key:  # an overlapping call may have answered it and begun a new one
                    del self._unanswered[call]
        return status, body

    def call(self, name: str, arguments: object) -> tuple[str, bool, bool]:
        """The reply text of one tool call, whether it is an error, and whether the call moved the task into a lane."""
        if self._replaced():
            return _REPLACED, True, False
        if local := self._local.get(name):
            refusal = _refused(local.schema, arguments)
            if refusal:
                return f"{name}: {refusal}", True, False
            document, error = local.call(dict(cast(Mapping[str, Any], arguments)))
            return json.dumps(document), error, False
        tool = next((tool for tool in self._exits() if tool["name"] == name), None)
        if tool is None:
            return self._call_api(name, arguments)
        refusal = _refused(tool["schema"], arguments)
        if refusal:
            return f"{name}: {refusal}", True, False
        # exit tools are listed only for a held task, and their schema admits an object alone
        try:
            body = exit_body(tool, cast(str, self._task), self._lane_of(), cast(Mapping[str, Any], arguments))
            status, reply = self._keyed(name, body, lambda: self._write(body))
        except agent_wire.CliError as exc:
            return json.dumps({"ok": False, "reason": str(exc), "skill": ""}), True, False
        if status != 200:
            reason = reply.get("error") or f"the server answered {status}"
            return json.dumps({"ok": False, "reason": reason, "skill": reply.get("skill", "")}), True, False
        return self._entered(self._scope()), False, True


class _LaneTool(Tool):
    """One tool of the held lane: FastMCP lists it and routes its call to `LaneTools`, which validates and refuses."""

    lane: Any = Field(exclude=True)

    def to_mcp_tool(self, **overrides: Any) -> Any:
        return super().to_mcp_tool(**{"title": None, "_meta": None, **overrides})

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        # off the event loop: a command step can run for minutes while the session calls other tools
        text, error, entered = await anyio.to_thread.run_sync(self.lane.call, self.name, arguments)
        if entered:
            await get_context().send_notification(ToolListChangedNotification())
        return ToolResult(content=[TextContent(type="text", text=text)], is_error=error)


class _LaneProvider(Provider):
    """Builds the held lane's tools on each request, so a lane the task moved into lists its own."""

    def __init__(self, lane: LaneTools) -> None:
        super().__init__()
        self._lane = lane

    def _tool(self, name: str, description: str, schema: Mapping[str, Any]) -> _LaneTool:
        return _LaneTool(name=name, description=description, parameters=dict(schema), lane=self._lane)

    async def _list_tools(self) -> Sequence[Tool]:
        return [self._tool(*listed) for listed in self._lane.listed()]

    async def _get_tool(self, name: str, version: Any = None) -> Tool | None:
        """Any name: a call outside the held lane reaches `LaneTools`, which refuses it naming the lane's tools."""
        return self._tool(name, "", {"type": "object"})


def lane_server(tools: LaneTools, instructions: str) -> FastMCP:
    """The server for `tools`: FastMCP's extras (prompts, resources, logging, schema rewrites) are left off the wire."""
    server = FastMCP(
        "starpulse-lane",
        instructions=instructions,
        version="1",
        providers=[_LaneProvider(tools)],
        dereference_schemas=False,
    )
    for method in ("prompts/list", "resources/list", "logging/setLevel"):
        server._mcp_server._request_handlers.pop(method, None)  # an advertised capability follows its handler
    return server


def unavailable_server(reason: str) -> FastMCP:
    """A server with no tool that tells the session why, so a refused start never reaches it as a bare closed connection."""
    return FastMCP("starpulse-lane", instructions=f"The starpulse tools are unavailable: {reason}", version="1")


def _refused(schema: Mapping[str, Any], arguments: object) -> str | None:
    error = best_match(Draft202012Validator(schema).iter_errors(arguments))
    if error is None:
        return None
    argument = ".".join(str(key) for key in error.path)
    match error.validator:
        case "pattern":
            return f"{argument} must not be blank"
        case "type" if not argument:
            return "arguments must be an object"
        case "type":
            return f"{argument} must be text" if error.validator_value == "string" else f"{argument}: {error.message}"
        case _:
            return error.message


def command_tools(root: Path, task: str | None) -> dict[str, LocalTool]:
    """`command_run`, `command_show` and `deliver` for the repository `root` is a checkout of; `task` fills `{task}` when a call names none."""

    def answered(arguments: dict[str, Any], step: Callable[[Path], dict[str, Any]]) -> tuple[dict[str, Any], bool]:
        directory = Path(arguments.get("cwd") or root)
        try:
            # the server's own directory needs no repository; any other must share its one
            if directory.resolve() != root.resolve() and not (
                (shared := _repository(directory)) and shared == _repository(root)
            ):
                raise agent_wire.CliError("refused", f"cwd {directory} is no checkout of the repository at {root}")
            document = step(directory)
        except agent_wire.CliError as exc:
            return {"error": str(exc), "code": exc.code, **exc.extra}, True
        return document, document.get("ok") is False and not document["pending"]

    def run(arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        return answered(
            arguments,
            lambda directory: agent_commands.run(
                directory,
                arguments["name"],
                task=arguments.get("task") or task,
                values=arguments.get("args", {}),
                extra=arguments.get("extra", []),
            ),
        )

    def show(arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        return answered(
            arguments, lambda directory: agent_commands.show(directory, arguments["name"], arguments.get("cwd"))
        )

    def deliver(arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        named = {key: arguments[key] for key in ("message", "body", "worktree") if key in arguments}
        return run({**{k: v for k, v in arguments.items() if k in ("task", "cwd")}, "name": "deliver", "args": named})

    template = found.relative_to(root).as_posix() if (found := agent_commands.pr_template(root)) else None
    text = {"type": "string"}
    file = {"type": "string", "pattern": r"\S"}
    step = {
        "name": {"type": "string", "description": "the step's name (`deliver`)"},
        "cwd": {"type": "string", "description": "the checkout to run in, as an absolute path (default: the server's)"},
    }
    return {
        "command_run": LocalTool(
            "Run the argv `[project.commands]` maps `name` to, with no shell, and answer with its exit and the end of "
            "its output; `pending` true is the step still waiting, and an unknown name answers with a `fallback`.",
            {
                "type": "object",
                "required": ["name"],
                "properties": {
                    **step,
                    "task": {"type": "string", "description": "fills {task} (default: the task the session holds)"},
                    "args": {"type": "object", "additionalProperties": text, "description": "fills each {NAME}"},
                    "extra": {"type": "array", "items": text, "description": "spliced where the argv has {args}"},
                },
            },
            run,
        ),
        "deliver": LocalTool(
            "Commit the staged change, push it, open the task's PR or update the open one, wait for its checks and answer "
            "as `command_run` of `deliver` does: `pending` true is a required check still running. `message` is the "
            "commit message file, `body` the PR body file"
            + (f", which keeps the sections of `{template}` in order." if template else "."),
            {
                "type": "object",
                "required": ["message", "body"],
                "properties": {
                    "message": {**file, "description": "the commit message file; relative to `worktree`"},
                    "body": {**file, "description": "the PR body file; relative to `worktree`"},
                    "worktree": {
                        "type": "string",
                        "description": "the checkout to deliver (default: the git toplevel of `cwd`)",
                    },
                    "task": {"type": "string", "description": "the task (default: the task the session holds)"},
                    "cwd": step["cwd"],
                },
            },
            deliver,
        ),
        "command_show": LocalTool(
            "What `command_run` of `name` needs before you write its files: the `args` its argv holds and, for a step "
            "with a `{body}`, the project's pull request template.",
            {"type": "object", "required": ["name"], "properties": step},
            show,
        ),
    }


def install_stamp() -> tuple[int, int] | None:
    """The identity of the installed starpulse build: its RECORD file is written anew by every install."""
    try:
        record = importlib.metadata.distribution("starpulse").locate_file(
            "starpulse-" + importlib.metadata.version("starpulse") + ".dist-info/RECORD"
        )
        stat = Path(str(record)).stat()
    except importlib.metadata.PackageNotFoundError, OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns


_LOADED = install_stamp()  # taken as the code loads, before the startup requests a replacing install could land in


def _repository(directory: Path) -> str:
    """The git directory every worktree of `directory`'s repository shares; empty when it is in none."""
    done = subprocess.run(
        ["git", "-C", str(directory), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip()


def exit_body(tool: Mapping[str, Any], task: str, lane: str | None, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The `PATCH /api/tasks/{id}` body that fires the exit `tool` for `task`, which is in `lane`: a park names what it
    waits on, a defer the operator's question, and any other exit the status it moves from and to."""
    match tool["name"]:
        case "board_park":
            until = arguments["until"].strip()
            ref = _task_ref(task, until)
            waits = {"dependencies": [ref]} if ref else {"startCriteria": start_criteria([until])}
            return {"changes": waits, "comment": arguments["reason"]}
        case "board_defer":
            return {"changes": {"needsAttention": arguments["question"]}}
        case _:
            return {"base": {"status": lane or ""}, "changes": {"status": tool["to"]}}


def _task_ref(task: str, until: str) -> str | None:
    """`until` as the key of a task of `task`'s board, whole or one of its criteria (`<key>#<n>`), in the case the prefix is
    written in; None when it names no such task."""
    prefix = task.rpartition("-")[0]
    named = re.fullmatch(rf"{re.escape(prefix)}-(\d+(?:\.\d+)*(?:#\d+)?)", until, re.IGNORECASE)
    return f"{prefix}-{named[1]}" if named else None


_LANE = "query Lane($ids: [ID!]) { tasks(filter: {ids: $ids}) { items { state } } }"


_UNWORKED = "{ board { roles { initial final done } } }"


def _unworked(base: str) -> set[str]:
    """The lanes no session works a task in: where it starts, where its work is done and where it is settled."""
    try:
        roles = agent_wire.graphql(base, _UNWORKED, {})["board"]["roles"]
    except agent_wire.CliError:
        return set()
    return {roles["initial"], roles["final"], roles["done"]} - {None}


def lane_of(base: str, task: str) -> str | None:
    """The lane the board holds `task` in, archived (a finished one) or not; None when it holds none or cannot be asked."""
    try:
        items = agent_wire.graphql(base, _LANE, {"ids": [task]})["tasks"]["items"]
    except agent_wire.CliError:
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
    _, body = agent_wire.get(base, "/api/machines/Board")
    return lanes_of(body)


def _unavailable(reason: str) -> int:
    print(f"starpulse mcp: {reason}", file=sys.stderr)
    unavailable_server(reason).run(transport="stdio", show_banner=False, log_level="warning")
    return 0


def _incident_only(base: str, reason: str) -> int:
    """Serve `board_incident` alone, so a board that cannot be read still takes its board-down incident, which publishes
    straight to NATS."""
    print(f"starpulse mcp: {reason}", file=sys.stderr)
    local = {"board_incident": board_tools.tools(base, os.environ)["board_incident"]}
    tools = LaneTools(None, dict, lambda: None, lambda body: (501, {}), lambda name: "", local=local)
    instructions = f"The starpulse tools are unavailable: {reason}. Only board_incident is served."
    lane_server(tools, instructions).run(transport="stdio", show_banner=False, log_level="warning")
    return 0


def main(argv: list[str]) -> int:
    """Serve the tools of the task the current branch is for over stdio, every board tool when it is for none, only
    `board_incident` when the board cannot be read, or no tool and the reason when it cannot start."""

    root = Path.cwd()
    branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        cwd=root,
        check=False,
    ).stdout.strip()
    base = agent_wire.server_url(None, os.environ)
    try:
        prefix = agent_wire.graphql(base, "{ board { taskPrefix } }", {})["board"]["taskPrefix"]
    except agent_wire.CliError as refused:
        return _incident_only(base, f"the board's task prefix is unread: {refused}")
    keys = native_keys(prefix)
    task = os.environ.get("STARPULSE_TASK") or keys.for_branch(branch)
    if task is not None:
        if not keys.matches(task):
            return _unavailable(f"STARPULSE_TASK {task!r} names no task; set it to {prefix}-<n>")
        task = keys.canonical(task)

    document: dict[str, Any] = {}

    def lane_api(lane: str | None) -> list[ApiTool]:
        if not document:
            document.update(agent_wire.get(base, "/api/openapi")[1] or {})
        return api_tools(document, lane is not None and lane not in _unworked(base), held=task is not None)

    writer = {"actor": "agent", **writer_of(os.environ)}
    reexec = mcp_reexec.keep_session()
    tools = LaneTools(
        task,
        lambda: served_lanes(base),
        lambda: lane_of(base, task) if task else None,
        # only an exit tool writes through this, and a session on no task is listed none
        lambda body: agent_wire.patch(base, f"/api/tasks/{task}", {**body, **writer}),
        lambda name: _skill_text(root, name),
        lambda allowed: scope(root, allowed),
        lane_api,
        lambda tool, arguments: send(base, tool, arguments, os.environ),
        {**command_tools(root, task), **board_tools.tools(base, os.environ)},
        lambda: install_stamp() != _LOADED and not reexec(),  # a re-exec that took never returns
    )
    lane_server(tools, tools.start()).run(transport="stdio", show_banner=False, log_level="warning")
    return 0
