"""The `[project]` config table: the project's own command line for each step a shipped skill names, and the typed tools
it declares.

A `commands` name maps to an argv, run with no shell, behind the argv `prefix` names when it names one. An element may hold `{task}`, `{worktree}` or `{NAME}` (filled from the
caller), and the whole element `{args}` splices the caller's trailing arguments. No table: no step is mapped, and a skill
does the step as the project's AGENTS.md says.

A `tools` entry is a tool the MCP server serves the project's sessions: its description, the file holding the JSON
Schema of its arguments and an argv whose one `{input}` placeholder takes those arguments as JSON.

`always_load` names the tools, StarPulse's own or declared, the MCP server marks for a harness that defers tools to
load up front.
"""

import re
import string
from collections.abc import Mapping
from dataclasses import dataclass, field

__all__ = ["DeclaredTool", "Project", "ProjectError", "parse_project", "reserved"]

_KEYS = {"always_load", "commands", "pending", "prefix", "tools"}
_NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
_TOOL_KEYS = ("argv", "description", "schema")
_TOOL_NAME = re.compile(r"[a-z][a-z0-9]*([_-][a-z0-9]+)*")
#: A model API takes a tool name of at most 64 characters, and a harness puts `mcp__<server>__` before it.
_TOOL_NAME_LENGTH = 48


class ProjectError(ValueError):
    """The table cannot be read; the message names the entry to fix."""


@dataclass(frozen=True)
class DeclaredTool:
    description: str
    schema: str
    """The file holding the JSON Schema of the arguments, relative to the config's directory."""
    argv: tuple[str, ...]


@dataclass(frozen=True)
class Project:
    commands: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """Each configured step's argv, by name."""
    pending: Mapping[str, int] = field(default_factory=dict)
    """The exit code a step ends on while its work is still running, by name; any other non-zero exit is a failure.
    Such a step is safe to call again while it runs: the call joins the run in flight."""
    prefix: tuple[str, ...] = ()
    """The argv every step and declared tool runs behind, in the checkout it runs in (a loader of the project's
    environment); none: a bare step."""
    tools: Mapping[str, DeclaredTool] = field(default_factory=dict)
    """Each declared tool, by the name it is served under."""
    always_load: tuple[str, ...] = ()
    """The tools marked to load up front, by served name."""


def reserved(name: str) -> bool:
    """Whether `name` is one StarPulse's own tools may take, so no project declares it: the `board_` and `machine_`
    prefixes hold the board's tools and a lane's exits, whatever events the project's own machine names."""
    return name in {"command_run", "command_show", "deliver"} or name.startswith(("board_", "machine_"))


def _argv(name: str, raw: object, who: str | None = None) -> tuple[str, ...]:
    who = who or f"project.commands.{name}"
    if not isinstance(raw, list) or not all(isinstance(element, str) for element in raw):
        raise ProjectError(f"{who}: an argv is a list of strings")
    if not raw:
        raise ProjectError(f"{who}: an argv names at least a program")
    for index, element in enumerate(raw):
        if not element:
            raise ProjectError(f"{who}: element {index} is empty")
        try:
            fields = [field for _, field, _, _ in string.Formatter().parse(element) if field is not None]
        except ValueError as exc:
            raise ProjectError(f"{who}: element {index} has an unbalanced brace") from exc
        if "args" in fields and element != "{args}":
            raise ProjectError(f"{who}: {{args}} must be a whole element")
    return tuple(raw)


def _tool(name: str, raw: object) -> DeclaredTool:
    if not _TOOL_NAME.fullmatch(name) or len(name) > _TOOL_NAME_LENGTH:
        raise ProjectError(
            f"project.tools: name {name!r} is not at most {_TOOL_NAME_LENGTH} characters of lowercase words "
            "joined by underscores or hyphens"
        )
    who = f"project.tools.{name}"
    if reserved(name):
        raise ProjectError(f"{who}: {name!r} is a StarPulse tool's name")
    if not isinstance(raw, dict):
        raise ProjectError(f"{who}: must be a table")
    if unknown := sorted(raw.keys() - set(_TOOL_KEYS)):
        raise ProjectError(f"{who}: unknown key(s) {', '.join(unknown)}; known: {', '.join(_TOOL_KEYS)}")
    for key in ("description", "schema"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ProjectError(f"{who}.{key}: must be a string that is not blank")
    argv = _argv(name, raw.get("argv"), f"{who}.argv")
    parsed = [part[1:] for element in argv for part in string.Formatter().parse(element) if part[1] is not None]
    if parsed != [("input", "", None)]:
        raise ProjectError(f"{who}.argv: holds one bare {{input}} placeholder and no other")
    return DeclaredTool(raw["description"], raw["schema"], argv)


def parse_project(raw: object, *, ignore_unknown: bool = False) -> Project:
    """The `[project]` table a config has; the caller passes none for a config without one. `ignore_unknown` skips
    a key of the table itself that this release does not know; a tool's own entry stays strict."""
    if not isinstance(raw, dict):
        raise ProjectError("project: must be a table")
    if not ignore_unknown and (unknown := sorted(raw.keys() - _KEYS)):
        raise ProjectError(f"project: unknown key(s) {', '.join(unknown)}; known: {', '.join(sorted(_KEYS))}")
    table = raw.get("commands", {})
    if not isinstance(table, dict):
        raise ProjectError("project.commands: must be a table")
    for name in table:
        if not _NAME.fullmatch(name):
            raise ProjectError(f"project.commands: name {name!r} is not lowercase words joined by hyphens")
    pending = raw.get("pending", {})
    if not isinstance(pending, dict):
        raise ProjectError("project.pending: must be a table")
    for name, code in pending.items():
        if name not in table:
            raise ProjectError(f"project.pending: {name!r} is not a [project.commands] step")
        if not isinstance(code, int) or isinstance(code, bool) or not 1 <= code <= 255:
            raise ProjectError(f"project.pending.{name}: an exit code is an integer from 1 to 255")
    prefix = _argv("prefix", raw["prefix"], "project.prefix") if "prefix" in raw else ()
    tools = raw.get("tools", {})
    if not isinstance(tools, dict):
        raise ProjectError("project.tools: must be a table")
    always_load = raw.get("always_load", [])
    if not isinstance(always_load, list) or not all(isinstance(name, str) for name in always_load):
        raise ProjectError("project.always_load: a list of tool names")
    return Project(
        {name: _argv(name, argv) for name, argv in table.items()},
        pending,
        prefix,
        {name: _tool(name, declared) for name, declared in tools.items()},
        tuple(always_load),
    )
