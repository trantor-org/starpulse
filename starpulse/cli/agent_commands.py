"""A project's `[project.commands]` steps and declared `[project.tools]`, run with no shell: the `command_run` and
`command_show` tools and verbs, and each declared tool."""

import json
import os
import string
import subprocess
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache, partial
from pathlib import Path
from typing import IO, Any, NamedTuple

lazy from jsonschema import SchemaError
lazy from jsonschema.validators import validator_for

from starpulse.cli.agent_wire import CliError
from starpulse.cli.project import Project, parse_project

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
# A config's parse and a schema's check are kept by the file's text, so an edit is read again. The lock makes sessions
# that list together wait for the first one's work rather than each repeat it.
_CACHE_LOCK = threading.Lock()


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


def _load_project(path: Path | None) -> Project:
    """The `[project]` table alone, without its own keys this release does not know, so a key that only a newer
    release knows, there or in another table, never refuses a step."""
    if path is None:
        return Project()
    text = path.read_text()
    with _CACHE_LOCK:
        return _parsed_project(text)


@lru_cache(maxsize=64)
def _parsed_project(text: str) -> Project:
    raw = tomllib.loads(text).get("project")
    return Project() if raw is None else parse_project(raw, ignore_unknown=True)


def _superproject(directory: Path, name: str) -> Path | None:
    """The nearest checkout enclosing `directory` whose config maps `name`, where a child worktree's step runs."""
    for parent in directory.resolve().parents:
        candidate = (parent / "starpulse.toml").resolve()
        try:
            if candidate.is_file() and name in _load_project(candidate).commands:
                return parent
        except OSError, ValueError:
            continue
    return None


def _project(config: Path | None, directory: Path, name: str, rerun: Callable[[Path, Path], str]) -> Project:
    """The project `config` declares, which maps `name`; `rerun` words how to run it from an enclosing checkout."""
    try:
        project = _load_project(config)
    except (OSError, ValueError) as exc:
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


def _ran(
    name: str,
    argv: list[str],
    directory: Path,
    env: Mapping[str, str] | None,
    pending: int | None = None,
    answer_within: float | None = None,
) -> dict[str, Any]:
    """Run `argv` in `directory` as `name` and report its exit, with the end of what it wrote. A step with a `pending`
    exit that is still running after `answer_within` seconds is reported pending with no exit, and left running."""
    started = time.monotonic()
    # a file, not a pipe: a pipe is read until every child the step left behind has closed it
    with tempfile.TemporaryFile() as written:
        try:
            process = subprocess.Popen(  # noqa: S603 - the argv the project's config maps, no shell
                argv,
                cwd=directory,
                env=None if env is None else dict(env),
                stdin=subprocess.DEVNULL,  # the server's stdin is the protocol's
                stdout=written,
                stderr=subprocess.STDOUT,
            )
        except OSError as exc:
            raise CliError("unavailable", f"{argv[0]} cannot run: {exc.strerror or exc}") from exc
        try:
            code = process.wait(None if pending is None else answer_within)
        except subprocess.TimeoutExpired:
            threading.Thread(target=process.wait, daemon=True).start()  # reaps it when it ends
            code = None
        report = {
            "name": name,
            "argv": argv,
            "exit": code,
            "seconds": round(time.monotonic() - started, 3),
            "ok": code == 0,
            "pending": code is None or code == pending,
        }
        if code is None:
            report["note"] = "Still running. Call it again with the same arguments, now: that joins the run."
        return {**report, "output": _tail(written)}


def _tail(written: IO[bytes]) -> str:
    # read at an offset: a step still running shares this file's position
    size = os.fstat(written.fileno()).st_size
    start = max(0, size - 4 * _OUTPUT_TAIL)  # UTF-8 spends at most four bytes on a character
    return os.pread(written.fileno(), size - start, start).decode(errors="replace")[-_OUTPUT_TAIL:]


def run(
    directory: Path,
    name: str,
    *,
    task: str | None = None,
    values: Mapping[str, str] | None = None,
    extra: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    answer_within: float | None = None,
) -> dict[str, Any]:
    """Run the step `name` in `directory` and report its exit, with the end of what it wrote. The step runs in `env`
    (this process's own when None), behind the project's `prefix`. `answer_within` bounds the wait on a step that may
    be called again."""
    project = _tool_project(directory, name)
    named = {**({"task": task} if task else {}), **(values or {})}
    filled = _Values(directory, named, lambda key: "task" if key == "task" else f"args.{key}")
    argv = [*project.prefix, *_argv(project.commands[name], filled, extra)]
    return _ran(name, argv, directory, env, project.pending.get(name), answer_within)


class ServedTool(NamedTuple):
    """A declared tool as a session is served it: `call` runs it with arguments `schema` allows."""

    description: str
    schema: dict[str, Any]
    call: Callable[[object], dict[str, Any]]


@lru_cache(maxsize=256)
def _check_schema(text: str) -> None:
    schema = json.loads(text)
    validator_for(schema).check_schema(schema)


def _schema(path: Path, key: str) -> dict[str, Any]:
    try:
        text = path.read_text()
        schema = json.loads(text)
        # a harness drops every tool of a list that holds a schema of any other type
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise CliError("refused", f'config: {key}: {path} is no JSON Schema of `"type": "object"`')
        with _CACHE_LOCK:
            _check_schema(text)
    except (OSError, ValueError, SchemaError) as exc:
        reason = exc.message if isinstance(exc, SchemaError) else exc
        raise CliError("refused", f"config: {key}: {path}: {reason}") from exc
    return schema


def load_project(directory: Path) -> Project:
    """The `[project]` table of `directory`'s `starpulse.toml`, the empty one when it has none."""
    path = (directory / "starpulse.toml").resolve()
    try:
        return _load_project(path if path.is_file() else None)
    except (OSError, ValueError) as exc:
        raise CliError("refused", f"config: {exc}") from exc


def declared_tools(directory: Path, env: Mapping[str, str]) -> dict[str, ServedTool]:
    """Each tool the `starpulse.toml` of `directory` declares, its schema read from the file it names beside the
    config. A call runs the argv there with no shell, behind the project's `prefix`, in `env` with `directory` as its
    `WORKSPACE`, and its `{input}` takes the arguments as JSON."""
    path = (directory / "starpulse.toml").resolve()
    project = load_project(directory)

    def call(name: str, argv: tuple[str, ...], arguments: object) -> dict[str, Any]:
        given = json.dumps(arguments)
        filled = [*project.prefix, *(element.format(input=given) for element in argv)]
        return _ran(name, filled, directory, {**env, "WORKSPACE": str(directory)})

    return {
        name: ServedTool(
            tool.description,
            _schema(path.parent / tool.schema, f"project.tools.{name}.schema"),
            partial(call, name, tool.argv),
        )
        for name, tool in project.tools.items()
    }


def faults(name: str, tool: ServedTool, arguments: object) -> list[dict[str, Any]]:
    """Every way `arguments` break the schema of the declared tool `name`, each located at the field it is about."""
    try:
        errors = list(validator_for(tool.schema)(tool.schema).iter_errors(arguments))
    except Exception as exc:  # noqa: BLE001 - an unresolvable `$ref` shows only here, as a private error of jsonschema's
        raise CliError("refused", f"config: project.tools.{name}.schema: {exc}") from exc
    return [{"loc": list(e.absolute_path), "msg": e.message, "type": str(e.validator)} for e in errors]


def may_call_again(directory: Path, name: str) -> bool:
    """Whether the project lets the step `name` be called again while its work runs: it maps a `pending` exit."""
    return name in _tool_project(directory, name).pending


def pr_template(directory: Path) -> Path | None:
    """The pull request template `directory` keeps, if any."""
    return next((directory / rel for rel in PR_TEMPLATES if (directory / rel).is_file()), None)


def _shown(
    directory: Path, name: str, argv: Sequence[str], invoked: Callable[[bool, list[str]], str]
) -> dict[str, Any]:
    """What running `name` needs; `invoked` words the call from whether it takes a task and the values it needs."""
    fields = [f for element in argv for _, f, _, _ in string.Formatter().parse(element) if f]
    needed = list(dict.fromkeys(f for f in fields if f not in _FILLED))
    found = pr_template(directory) if "body" in fields else None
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
