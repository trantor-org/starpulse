"""The `[project]` config table: the project's own command line for each step a shipped skill names.

A `commands` name maps to an argv, run with no shell, behind the argv `prefix` names when it names one. An element may hold `{task}`, `{worktree}` or `{NAME}` (filled from the
caller), and the whole element `{args}` splices the caller's trailing arguments. No table: no step is mapped, and a skill
does the step as the project's AGENTS.md says.

`always_load` names the tools of StarPulse's the MCP server marks for a harness that defers tools to load up front.
"""

import re
import string
from collections.abc import Mapping
from dataclasses import dataclass, field

__all__ = ["Project", "ProjectError", "parse_project"]

_KEYS = {"always_load", "commands", "pending", "prefix"}
_NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")


class ProjectError(ValueError):
    """The table cannot be read; the message names the entry to fix."""


@dataclass(frozen=True)
class Project:
    commands: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """Each configured step's argv, by name."""
    pending: Mapping[str, int] = field(default_factory=dict)
    """The exit code a step ends on while its work is still running, by name; any other non-zero exit is a failure.
    Such a step is safe to call again while it runs: the call joins the run in flight."""
    prefix: tuple[str, ...] = ()
    """The argv every step runs behind, in the checkout it runs in (a loader of the project's environment); none: a bare
    step."""
    always_load: tuple[str, ...] = ()
    """The tools marked to load up front, by served name."""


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


def parse_project(raw: object, *, ignore_unknown: bool = False) -> Project:
    """The `[project]` table a config has; the caller passes none for a config without one. `ignore_unknown` skips
    a key of the table itself that this release does not know."""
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
    always_load = raw.get("always_load", [])
    if not isinstance(always_load, list) or not all(isinstance(name, str) for name in always_load):
        raise ProjectError("project.always_load: a list of tool names")
    return Project(
        {name: _argv(name, argv) for name, argv in table.items()},
        pending,
        prefix,
        tuple(always_load),
    )
