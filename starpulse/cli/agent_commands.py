"""A project's `[project.commands]` steps, run with no shell: the `command_run` and `command_show` tools and verbs."""

import argparse
import json
import os
import shlex
import string
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO, Any

from starpulse.cli.agent_wire import CliError
from starpulse.cli.project import Project
from starpulse.runtime.config import ConfigError, discover, load

#: What a caller does for a step the project has not mapped.
FALLBACK = "AGENTS.md"

#: Where a repository keeps its pull request template, in the order GitHub looks.
PR_TEMPLATES = (
    ".github/pull_request_template.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    "docs/pull_request_template.md",
    "pull_request_template.md",
)
#: Filled by the run itself (`task`, the git toplevel, the extra arguments), so a caller names none of them.
_FILLED = {"task", "worktree", "args"}
#: How much of a step's output a reply keeps, from its end: a verdict is printed last.
_OUTPUT_TAIL = 20_000


class _Values(dict[str, str]):
    """The placeholders' values; `{worktree}` is the git toplevel of `directory`, looked up only when an argv uses it."""

    def __init__(self, directory: Path, values: Mapping[str, str], passed_as: Callable[[str], str]) -> None:
        super().__init__(values)
        self._directory = directory
        self._passed_as = passed_as

    def __missing__(self, key: str) -> str:
        if key != "worktree":
            raise CliError("usage", f"{{{key}}} has no value; pass it as {self._passed_as(key)}")
        done = subprocess.run(  # noqa: S603 - a fixed argv
            ["git", "-C", str(self._directory), "rev-parse", "--show-toplevel"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode:
            raise CliError("usage", f"{{worktree}} needs a git checkout; {self._directory} is in none")
        return self.setdefault(key, done.stdout.strip())


def _fill(element: str, values: _Values) -> str:
    try:
        return element.format_map(values)
    except (ValueError, IndexError, KeyError, AttributeError, TypeError) as exc:
        message = f"{element!r} has a brace that is not a placeholder; write a literal one as {{{{ or }}}}"
        raise CliError("usage", message) from exc


def _argv(template: tuple[str, ...], values: _Values, extra: Sequence[str]) -> list[str]:
    argv: list[str] = []
    for element in template:
        argv.extend(extra if element == "{args}" else [_fill(element, values)])
    return argv


def _superproject(directory: Path, name: str) -> Path | None:
    """The nearest checkout enclosing `directory` whose config maps `name`, where a child worktree's step runs."""
    for parent in directory.resolve().parents:
        candidate = (parent / "starpulse.toml").resolve()
        try:
            if candidate.is_file() and name in load(candidate).project.commands:
                return parent
        except ConfigError, OSError, ValueError:
            continue
    return None


def _project(config: Path | None, directory: Path, name: str, rerun: Callable[[Path, Path], str]) -> Project:
    """The project `config` declares, which maps `name`; `rerun` words how to run it from an enclosing checkout."""
    try:
        project = load(config).project
    except (ConfigError, OSError, ValueError) as exc:
        raise CliError("refused", f"config: {exc}") from exc
    if name not in project.commands:
        parent = _superproject(directory, name)
        where = f"; run it {rerun(parent, directory.resolve())}" if parent else ""
        message = f"no [project.commands] entry {name}{where}; do the step as {FALLBACK} says"
        raise CliError("not_found", message, fallback=FALLBACK)
    return project


def _tool_project(directory: Path, name: str) -> Project:
    """The project of `directory`'s `starpulse.toml`; a linked one reads the files it names beside its target."""
    path = directory / "starpulse.toml"
    return _project(
        path.resolve() if path.is_file() else None,
        directory,
        name,
        lambda parent, child: f'with cwd {parent} and args {{"worktree": "{child}"}}',
    )


def _verb_project(args: argparse.Namespace) -> Project:
    path = discover(args.config)
    return _project(
        path,
        (path or Path.cwd() / "starpulse.toml").resolve().parent,
        args.name,
        lambda parent, child: f"from the superproject {parent} with --arg worktree={child}",
    )


def _ran(project: Project, name: str, argv: list[str], **streams: Any) -> dict[str, Any]:
    """Run `argv` as the step `name` and report it."""
    started = time.monotonic()
    try:
        done = subprocess.run(argv, check=False, **streams)  # noqa: S603 - the argv the project's config maps, no shell
    except OSError as exc:
        raise CliError("unavailable", f"{argv[0]} cannot run: {exc.strerror or exc}") from exc
    return {
        "name": name,
        "argv": argv,
        "exit": done.returncode,
        "seconds": round(time.monotonic() - started, 3),
        "ok": done.returncode == 0,
        "pending": done.returncode == project.pending.get(name),
    }


def _tail(written: IO[bytes]) -> str:
    size = written.seek(0, os.SEEK_END)
    written.seek(max(0, size - 4 * _OUTPUT_TAIL))  # UTF-8 spends at most four bytes on a character
    return written.read().decode(errors="replace")[-_OUTPUT_TAIL:]


def run(
    directory: Path,
    name: str,
    *,
    task: str | None = None,
    values: Mapping[str, str] | None = None,
    extra: Sequence[str] = (),
) -> dict[str, Any]:
    """Run the step `name` in `directory` and report its exit, with the end of what it wrote."""
    project = _tool_project(directory, name)
    named = {**({"task": task} if task else {}), **(values or {})}
    filled = _Values(directory, named, lambda key: "task" if key == "task" else f"args.{key}")
    argv = _argv(project.commands[name], filled, extra)
    # a file, not a pipe: a pipe is read until every child the step left behind has closed it
    with tempfile.TemporaryFile() as written:
        report = _ran(
            project,
            name,
            argv,
            cwd=directory,
            stdin=subprocess.DEVNULL,  # the server's stdin is the protocol's
            stdout=written,
            stderr=subprocess.STDOUT,
        )
        return {**report, "output": _tail(written)}


def run_verb(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """`starpulse command run NAME`: the child's output streams to stderr and the document is its report."""
    project = _verb_project(args)
    named = {"task": args.task} if args.task is not None else {}
    for pair in args.arg:
        key, sep, value = pair.partition("=")
        if not sep:
            raise CliError("usage", f"--arg {pair!r} is not NAME=VALUE")
        named[key] = value
    filled = _Values(Path.cwd(), named, lambda key: f"--arg {key}=VALUE" + (" or --task" if key == "task" else ""))
    return _ran(project, args.name, _argv(project.commands[args.name], filled, args.args), stdout=2)


def _shown(
    directory: Path, name: str, argv: Sequence[str], invoked: Callable[[bool, list[str]], str]
) -> dict[str, Any]:
    """What running `name` needs; `invoked` words the call from whether it takes a task and the values it needs."""
    fields = [f for element in argv for _, f, _, _ in string.Formatter().parse(element) if f]
    needed = list(dict.fromkeys(f for f in fields if f not in _FILLED))
    found = next((directory / rel for rel in PR_TEMPLATES if "body" in fields and (directory / rel).is_file()), None)
    template = {"path": found.relative_to(directory).as_posix(), "text": found.read_text()} if found else None
    return {
        "name": name,
        "argv": list(argv),
        "args": needed,
        "invocation": invoked("task" in fields, needed),
        "pr_body_template": template,
    }


def show(directory: Path, name: str, cwd: str | None = None) -> dict[str, Any]:
    """What `run` needs for `name`: the `args` its argv holds and, when it takes a `{body}`, the project's PR template.

    `cwd` is the directory the caller chose, which the worded `command_run` names again."""

    def invoked(takes_task: bool, needed: list[str]) -> str:
        call: dict[str, Any] = {"name": name, **({"cwd": cwd} if cwd else {})}
        if takes_task:
            call["task"] = "<TASK>"
        if needed:
            call["args"] = {field: f"<{field}>" for field in needed}
        return f"command_run {json.dumps(call)}"

    return _shown(directory, name, _tool_project(directory, name).commands[name], invoked)


def show_verb(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """`starpulse command show NAME`: what `command run NAME` needs."""

    def invoked(takes_task: bool, needed: list[str]) -> str:
        task = " --task <TASK>" if takes_task else ""
        flags = "".join(f" --arg {field}=<{field}>" for field in needed)
        config = f" --config {shlex.quote(str(args.config))}" if args.config else ""
        return f"starpulse command run {args.name}{config}{task}{flags}"

    root = args.config.parent if args.config else Path.cwd()
    return _shown(root, args.name, _verb_project(args).commands[args.name], invoked)
