"""The MCP server a session holding a task talks to: it lists only the exit tools of the lane the task is in.

A lane's `tools` scope the harness's own tools (`lane_scope`); its exit tools are served here, generated from the lane's
exits in the policy `/api/machines` serves. A call to any other tool is refused before anything runs, and an exit that
lands the task in a lane answers with that lane's bound skill. FastMCP owns the protocol; `LaneTools` owns the lane.
"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_context
from fastmcp.server.providers import Provider
from fastmcp.tools import Tool
from fastmcp.tools.base import ToolResult
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from mcp.types import TextContent, ToolListChangedNotification
from pydantic import Field

lazy from starpulse.cli import agent_cli, agent_wire
lazy from starpulse.cli.lane_api import ApiTool, api_tools, send
lazy from starpulse.cli.lane_scope import scope
lazy from starpulse.board.model.lane_surface import lanes_of
lazy from starpulse.board.model.policy_diff import policy_of
lazy from starpulse.contracts.task_keys import native_keys

__all__ = ["LaneTools", "lane_argv", "lane_server", "main", "unavailable_server", "served_lanes"]

_SKILL = re.compile(r"^[A-Za-z0-9_-]+$")


class LaneTools:
    def __init__(
        self,
        task: str,
        lanes: Callable[[], dict[str, Any]],
        lane_of: Callable[[], str | None],
        run: Callable[[list[str]], dict[str, Any]],
        skill_text: Callable[[str], str],
        scoped: Callable[[list[str]], None] = lambda tools: None,
        api: Callable[[str | None], list[ApiTool]] = lambda lane: [],
        send: Callable[[ApiTool, dict[str, Any]], tuple[int, Any]] = lambda tool, arguments: (501, "no server"),
    ) -> None:
        self._task, self._lanes, self._lane_of, self._run, self._skill_text = task, lanes, lane_of, run, skill_text
        self._scoped, self._api, self._send = scoped, api, send

    def start(self) -> str:
        """Scope the harness's tools to the lane the task is in, and say what the session is told on holding it."""
        lane = self._lane_of()
        self._scope(lane)
        return self._entered(lane)

    def listed(self) -> list[tuple[str, str, Mapping[str, Any]]]:
        """The name, description and input schema of each tool the held lane serves."""
        return [
            *((t["name"], f"Fire {t['event']}: the task moves to {t['to']}.", t["schema"]) for t in self._exits()),
            *((t.name, t.description, t.schema) for t in self._api(self._lane_of())),
        ]

    def _scope(self, lane: str | None) -> None:
        """Scope the harness's tools to `lane`; a lane that cannot be read leaves the scope as it was."""
        if lane:
            self._scoped(self._lanes().get(lane, {}).get("tools", []))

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
            held = ", ".join([t["name"] for t in self._exits()] + [t.name for t in api]) or "none"
            return f"{name} is not a tool of the lane {self._task} holds; its tools: {held}", True, False
        refusal = _refused(tool.schema, arguments)
        if refusal:
            return f"{name}: {refusal}", True, False
        status, body = self._send(tool, dict(arguments))  # type: ignore[arg-type]
        text = body if isinstance(body, str) else json.dumps(body)
        if status >= 400 or tool.method.lower() == "get" or not (moved := self._lane_of()) or moved == lane:
            return text, status >= 400, False
        self._scope(moved)
        return text, False, True

    def call(self, name: str, arguments: object) -> tuple[str, bool, bool]:
        """The reply text of one tool call, whether it is an error, and whether the call moved the task into a lane."""
        tool = next((tool for tool in self._exits() if tool["name"] == name), None)
        if tool is None:
            return self._call_api(name, arguments)
        refusal = _refused(tool["schema"], arguments)
        if refusal:
            return f"{name}: {refusal}", True, False
        document = self._run(lane_argv(tool, self._task, arguments))  # type: ignore[arg-type]
        if "error" in document or document.get("ok") is False:
            return json.dumps(document), True, False
        lane = self._lane_of()
        self._scope(lane)
        return self._entered(lane), False, True


class _LaneTool(Tool):
    """One tool of the held lane: FastMCP lists it and routes its call to `LaneTools`, which validates and refuses."""

    lane: Any = Field(exclude=True)

    def to_mcp_tool(self, **overrides: Any) -> Any:
        return super().to_mcp_tool(**{"title": None, "_meta": None, **overrides})

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        text, error, entered = self.lane.call(self.name, arguments)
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
        case "type":
            return f"{argument} must be text" if argument else "arguments must be an object"
        case _:
            return error.message


def lane_argv(tool: Mapping[str, Any], task: str, arguments: Mapping[str, Any]) -> list[str]:
    match tool["name"]:
        case "board_park":
            until = arguments.get("until", "")
            flag = "--until-task" if _task_ref(task, until) else "--until"
            return ["task", "park", task, f"--comment={arguments['reason']}", *([f"{flag}={until}"] if until else [])]
        case "board_defer":
            return ["task", "park", task, f"--operator={arguments['question']}"]
        case _:
            return ["task", "move", task, tool["to"]]


def _task_ref(task: str, until: str) -> bool:
    """Whether `until` is a task of `task`'s board, whole or one of its criteria (`<key>#<n>`): it names the prefix `task` does."""
    return re.fullmatch(rf"{re.escape(task.rpartition('-')[0])}-\d+(\.\d+)*(#\d+)?", until) is not None


def lane_of(task: str) -> str | None:
    """The lane `task show` reports for `task`, None when it reports none."""
    return _in_process(["task", "show", task]).get("lane")


def _in_process(argv: list[str]) -> dict[str, Any]:
    """One agent CLI verb run here, and the JSON document it printed."""

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        status = agent_cli.main(argv)
    lines = out.getvalue().strip().splitlines()
    try:
        document = json.loads(lines[-1]) if lines else {}
    except ValueError:
        document = {}
    if not isinstance(document, dict):
        document = {}
    return document if status == 0 else {**document, "error": document.get("error", out.getvalue())}


def _skill_text(root: Path, name: str) -> str:
    """The body of the project's skill `name` (`plugin:skill` reads `skill`), else the instruction to invoke it."""
    leaf = name.rsplit(":", 1)[-1]
    for directory in (".claude/skills", ".agents/skills") if _SKILL.match(leaf) else ():
        path = root / directory / leaf / "SKILL.md"
        if path.is_file():
            return path.read_text()
    return f"Invoke the skill `{name}`."


def served_lanes(base: str) -> dict[str, Any]:
    """Each lane's surface, read off the Board's policy rows the server at `base` serves."""
    _, body = agent_wire.get(base, "/api/machines/board")
    return lanes_of(policy_of(body.get("policies", {})))


def _unavailable(reason: str) -> int:
    print(f"starpulse mcp: {reason}", file=sys.stderr)
    unavailable_server(reason).run(transport="stdio", show_banner=False, log_level="warning")
    return 0


def main(argv: list[str]) -> int:
    """Serve the lane tools of the task the current branch is for over stdio, or no tool and the reason when it cannot start."""

    root = Path.cwd()
    branch = subprocess.run(  # noqa: S603 - a fixed argv
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        cwd=root,
        check=False,  # noqa: S607
    ).stdout.strip()
    base = agent_wire.server_url(None, os.environ)
    try:
        prefix = agent_wire.graphql(base, "{ board { taskPrefix } }", {})["board"]["taskPrefix"]
    except agent_wire.CliError as refused:
        return _unavailable(f"the board's task prefix is unread: {refused}")
    keys = native_keys(prefix)
    task = os.environ.get("STARPULSE_TASK") or keys.for_branch(branch)
    if task is None or not keys.matches(task):
        return _unavailable(f"{task or branch!r} names no task; set STARPULSE_TASK to {prefix}-<n>")
    task = keys.canonical(task)

    document: dict[str, Any] = {}

    def lane_api(lane: str | None) -> list[ApiTool]:
        if not document:
            document.update(agent_wire.get(base, "/api/openapi")[1] or {})
        return api_tools(document, lane)

    tools = LaneTools(
        task,
        lambda: served_lanes(base),
        lambda: lane_of(task),
        _in_process,
        lambda name: _skill_text(root, name),
        lambda allowed: scope(root, allowed),
        lane_api,
        lambda tool, arguments: send(base, tool, arguments, os.environ),
    )
    lane_server(tools, tools.start()).run(transport="stdio", show_banner=False, log_level="warning")
    return 0
