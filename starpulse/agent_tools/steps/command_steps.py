"""A project's `[project.commands]` steps, run with no shell: the `command_run` and `command_show` tools.

A step runs, and its files are read, on the machine a `route` reaches, never on StarPulse's own."""

import contextlib
import json
import shlex
import string
import threading
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from concurrent.futures import wait as settle
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, Literal, NamedTuple

from starpulse.agent_tools.client.api_client import CliError
from starpulse.agent_tools.steps.project import Project, parse_project
from starpulse.runtime.config.file import SETTINGS, moved_settings
from starpulse.sessions.ports.multiplexer import Completed, Multiplexer, MultiplexerError

#: What a caller does for a step the project has not mapped.
FALLBACK = "AGENTS.md"
#: The `[project.commands]` step an operator ask runs on its `{question}`, to show what may already answer it.
ASK_SEARCH = "ask-search"

#: Where a repository keeps its pull request template, in the order GitHub looks.
PR_TEMPLATES = (
    ".github/pull_request_template.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    "docs/pull_request_template.md",
    "pull_request_template.md",
)
#: Filled by the run itself (`task`, the folder it runs in, the extra arguments), so a caller names none of them.
_FILLED = {"task", "worktree", "args"}
#: How much of a step's output a reply keeps, from its end: a verdict is printed last.
_OUTPUT_TAIL = 20_000
#: The least time a read for a bounded call is given, so a call at its limit still hears from a machine that answers.
_READ_FLOOR_S = 5.0
# prints `$1`'s settings file `$2`: exit 3 when it has none, 4 when it is left at the root
_READ_SETTINGS = 'if [ -f "$1/$2" ]; then cat "$1/$2"; elif [ -f "$1/starpulse.toml" ]; then exit 4; else exit 3; fi'
# prints the first of the files after `$1` that `$1` holds
_FIRST_FILE = 'cd "$1" 2>/dev/null || exit 0; shift; for f; do [ -f "$f" ] && { printf %s "$f"; exit 0; }; done'
# A config's parse is kept by the file's text, so an edit is read again. The lock makes sessions that list together
# wait for the first one's work rather than each repeat it.
_CACHE_LOCK = threading.Lock()
# where a command that names its own paths runs
_ANYWHERE = PurePosixPath("/")
# prints the machine, the commit, a line that is empty when nothing is changed or untracked and else sums what is, the
# untracked files' contents included (both empty in a folder that is no git checkout), and the sum of each argument
# after `$1` that names a file. `status` names an untracked file alone, so those are summed from the checkout's top;
# `cksum` goes on past one it cannot read, as a nested repository or a link to nothing
_CHECKOUT = (
    'cd "$1" 2>/dev/null || exit 1; shift; '
    "if head=$(git rev-parse HEAD 2>/dev/null) && "
    "changes=$(git --no-optional-locks status --porcelain && git --no-optional-locks diff --no-ext-diff HEAD); "
    'then changes=$changes$(cd "$(git rev-parse --show-toplevel)" && '
    "git --no-optional-locks ls-files -z --others --exclude-standard | xargs -0 -r cksum -- 2>/dev/null); "
    'changes=${changes:+$(printf %s "$changes" | cksum)}; else head= changes=; fi; '
    'printf "%s\\n" "$(uname -n)" "$head" "$changes"; '
    'for a; do if [ -f "$a" ]; then cksum "$a"; fi; done'
)


class _Read(NamedTuple):
    """What `_CHECKOUT` prints."""

    machine: str
    commit: str  # empty for a folder that is no git checkout
    changes: str
    files: tuple[str, ...]  # the sums of the files the argv names


# how a step is run: `again`, one with a `pending` exit, which joins its own run; `once`, one run at a time and joined
# here; `each`, a run at every call
type _Mode = Literal["again", "once", "each"]


class _Run(NamedTuple):
    ended: threading.Event  # the step's process is over
    before: _Read | None  # the checkout as it started, None when it could not be read
    # its outcome, and the checkout as it left it: None when that answers no later call, or could not be read
    done: Future[tuple[Completed, _Read | None]]
    others: set[tuple[str, ...]]  # the argument files of calls made over other input while it ran


# the latest run of each step a caller may stop waiting for whose outcome no caller has read, by folder, argv and env
type _Key = tuple[str, tuple[str, ...], tuple[tuple[str, str], ...]]
_UNREAD: dict[_Key, _Run] = {}
_UNREAD_LOCK = threading.Lock()
_UNREAD_KEPT = 256  # the oldest is dropped past this


class _Values(dict[str, str]):
    """The placeholders' values; a name none of them holds is the caller's to pass."""

    def __init__(self, values: Mapping[str, str], passed_as: Callable[[str], str]) -> None:
        super().__init__(values)
        self._passed_as = passed_as

    def __missing__(self, key: str) -> str:
        raise CliError("usage", f"{{{key}}} has no value; pass it as {self._passed_as(key)}")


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


def asked(
    route: Multiplexer, command: Sequence[str], cwd: PurePosixPath = _ANYWHERE, timeout: float | None = None
) -> Completed:
    """`command` run through `route`, whose failure, one to end within `timeout` seconds included, refuses the step
    with the route's reason."""
    try:
        return route.run(command, cwd, timeout=timeout)
    except MultiplexerError as exc:
        raise CliError("unavailable", str(exc)) from exc


def _script(
    route: Multiplexer, script: str, *args: str, timeout: float | None = None, deadline: float | None = None
) -> Completed:
    if deadline is not None:
        timeout = max(_READ_FLOOR_S, deadline - time.monotonic())
    return asked(route, ["sh", "-c", script, "sh", *args], timeout=timeout)


def holds_project(directory: Path, route: Multiplexer, timeout: float) -> bool:
    """Whether `directory` on `route`'s machine has a settings file, read or refused."""
    script = 'test -f "$1/$2" || test -f "$1/starpulse.toml"'
    return not _script(route, script, str(directory), SETTINGS.as_posix(), timeout=timeout).exit_code


def _settings(directory: Path, route: Multiplexer, deadline: float | None) -> str | None:
    """The text of `directory`'s settings file, None when it has none; a read that outlasts `deadline` is refused."""
    done = _script(route, _READ_SETTINGS, str(directory), SETTINGS.as_posix(), deadline=deadline)
    if done.exit_code == 3:
        return None
    if done.exit_code == 4:
        raise moved_settings(PurePosixPath(directory))
    if done.exit_code:
        raise OSError(done.output.strip() or f"the command exited {done.exit_code}")
    return done.output


def _load_project(directory: Path, route: Multiplexer, deadline: float | None) -> Project:
    """The `[project]` table alone, without its own keys this release does not know, so a key that only a newer
    release knows, there or in another table, never refuses a step."""
    text = _settings(directory, route, deadline)
    if text is None:
        return Project()
    with _CACHE_LOCK:
        return _parsed_project(text)


@lru_cache(maxsize=64)
def _parsed_project(text: str) -> Project:
    raw = tomllib.loads(text).get("project")
    return Project() if raw is None else parse_project(raw, ignore_unknown=True)


def _superproject(directory: Path, name: str, route: Multiplexer, deadline: float | None) -> Path | None:
    """The nearest checkout enclosing `directory` whose config maps `name`, where a child worktree's step runs."""
    for parent in directory.parents:
        try:
            if name in _load_project(parent, route, deadline).commands:
                return parent
        except OSError, ValueError:
            continue
    return None


def _tool_project(directory: Path, name: str, route: Multiplexer, deadline: float | None = None) -> Project:
    """`directory`'s project, which maps `name`."""
    project = load_project(directory, route, deadline)
    if name not in project.commands:
        parent = _superproject(directory, name, route, deadline)
        where = f'; run it with cwd {parent} and args {{"worktree": "{directory}"}}' if parent else ""
        message = f"no [project.commands] entry {name}{where}; do the step as {FALLBACK} says"
        raise CliError("not_found", message, fallback=FALLBACK)
    return project


def _ran(
    name: str,
    argv: list[str],
    directory: Path,
    env: Mapping[str, str],
    pending: int | None,
    answer_within: float | None,
    *,
    route: Multiplexer,
    fresh: bool = False,
    started: float | None = None,
) -> dict[str, Any]:
    """Run `argv` in `directory` as `name` and report its exit, with the end of what it wrote. A step still running
    `answer_within` seconds after `started` (now, when not given) is reported with no exit and left running. One with no
    `pending` exit runs once at a time, and the next call joins it, unless `fresh` starts it anew at each call."""
    began = time.monotonic()
    deadline = None if answer_within is None else (began if started is None else started) + answer_within
    mode: _Mode = "again" if pending is not None else "each" if fresh or deadline is None else "once"
    # the read after the step may start when the call's time is over, so it gets the whole limit
    code, output = _there(route, argv, directory, env, deadline, mode, answer_within)
    report = {
        "name": name,
        "argv": argv,
        "exit": code,
        "seconds": round(time.monotonic() - began, 3),
        "ok": code == 0,
        "pending": code is None or code == pending,
    }
    if code is None:
        report["note"] = "Still running. Call it again with the same arguments, now: that joins the run."
    return {**report, "output": output}


def _checkout(
    route: Multiplexer,
    directory: Path,
    argv: list[str],
    timeout: float | None = None,
    deadline: float | None = None,
) -> _Read | None:
    done = _script(route, _CHECKOUT, str(directory), *argv, timeout=timeout, deadline=deadline)
    if done.exit_code:
        return None
    machine, commit, changes, *files = done.output.splitlines()
    return _Read(machine, commit, changes, tuple(files))


def _started(
    route: Multiplexer,
    argv: list[str],
    directory: Path,
    command: list[str],
    before: _Read | None,
    mode: _Mode,
    read_within: float | None,
) -> _Run:
    """`command` started on `route`'s machine. A step run `once` keeps the checkout as it left it, its own changes
    included. One that may be called `again` keeps it only when that is a git checkout with nothing changed or untracked,
    the files `argv` names are as it found them and, if it started clean, so is the commit: an edit it did not take,
    made before it ended, then shows. That read is given up after `read_within` seconds, and the checkout then counts as
    unread."""
    run = _Run(threading.Event(), before, Future(), set())

    def wait() -> None:
        try:
            done = asked(route, command, PurePosixPath(directory))
            run.ended.set()
            after: _Read | None = None
            if mode != "each" and before is not None:
                with contextlib.suppress(CliError):
                    after = _checkout(route, directory, argv, read_within)
            if mode == "again" and before is not None and after is not None:
                unedited = not after.changes and after.files == before.files
                # a run over uncommitted changes commits them itself, as a delivery does; a clean start has none to
                unmoved = bool(before.changes) or after.commit == before.commit
                after = after if after.commit and unedited and unmoved else None
            run.done.set_result((done, after))
        except BaseException as exc:  # the caller is told, or it would wait for good
            run.done.set_exception(exc)
            run.ended.set()

    threading.Thread(target=wait, daemon=True).start()
    return run


def _there(
    route: Multiplexer,
    argv: list[str],
    directory: Path,
    env: Mapping[str, str],
    deadline: float | None,
    mode: _Mode,
    read_within: float | None,
) -> tuple[int | None, str]:
    """`argv`'s exit and output on `route`'s machine; one still running at `deadline` has neither, and is left running
    there. A step that may be called `again` joins a run still going by itself, so it is started anew; one that runs
    `once` at a time is joined here, and one started over other argument files is waited out first. Either's outcome
    that no caller waited for answers the next call, when the checkout is still as that run left it."""
    command = ["env", *(f"{key}={value}" for key, value in env.items()), *argv]
    key = (str(directory), tuple(argv), tuple(sorted(env.items())))

    def remaining() -> float | None:
        return None if deadline is None else max(0.0, deadline - time.monotonic())

    while True:
        if mode == "each":
            run = _started(route, argv, directory, command, None, mode, read_within)
            break
        with _UNREAD_LOCK:
            run = _UNREAD.get(key)
        settled = run is not None and run.done.done()
        now = _checkout(
            route, directory, argv, None, deadline
        )  # read after a recorded run, so it holds all that run changed
        with _UNREAD_LOCK:  # held across the start, so two calls made together start one run; never across a wait
            if _UNREAD.get(key) is not run:
                continue
            if run is not None and not run.done.done():
                if mode == "once" and _files(run.before) == _files(now):
                    break
                start = mode == "again" and not run.ended.is_set()
                if mode == "once" and not run.ended.is_set():
                    run.others.add(_files(now))
            elif run is not None and not settled:
                continue  # it was recorded while the checkout was read
            elif run is not None and _answers(run, now, mode):
                break
            else:
                start = True
            if start:
                run = _started(route, argv, directory, command, now, mode, read_within)
                _UNREAD.pop(key, None)
                while len(_UNREAD) >= _UNREAD_KEPT:
                    del _UNREAD[next(iter(_UNREAD))]
                _UNREAD[key] = run
                break
        # a step that is over is waited for until its outcome is recorded
        if run and not (settle([run.done], remaining()).done if run.ended.is_set() else run.ended.wait(remaining())):
            return None, ""
    try:
        done, _ = run.done.result(remaining())
    except TimeoutError:
        return None, ""
    except BaseException:
        _read(key, run)
        raise
    _read(key, run)
    return done.exit_code, done.output[-_OUTPUT_TAIL:]


def _files(read: _Read | None) -> tuple[str, ...]:
    return () if read is None else read.files


def _answers(run: _Run, now: _Read | None, mode: _Mode) -> bool:
    """Whether the recorded `run`'s outcome answers a call that reads the checkout as `now`. For a step run `once` whose
    checkout could not be read afterwards, the same argument files are enough: it must not run twice."""
    if run.done.exception() is not None or now is None or now.files in run.others:
        return False
    left = run.done.result()[1]
    if left is None:
        return mode == "once" and now.files == _files(run.before)
    return left == now


def _read(key: _Key, run: _Run) -> None:
    with _UNREAD_LOCK:
        if _UNREAD.get(key) is run:
            del _UNREAD[key]


def run(
    directory: Path,
    name: str,
    *,
    route: Multiplexer,
    task: str | None = None,
    values: Mapping[str, str] | None = None,
    extra: Sequence[str] = (),
    env: Mapping[str, str] = MappingProxyType({}),
    answer_within: float | None = None,
    started: float | None = None,
) -> dict[str, Any]:
    """Run the step `name` in `directory` and report its exit, with the end of what it wrote. The step runs
    behind the project's `prefix`, with `env` added to the environment of `route`'s machine. `answer_within` bounds the
    wait, counted from `started` when that is given; a read of the machine that outlasts it refuses the step."""
    started = time.monotonic() if started is None else started
    deadline = None if answer_within is None else started + answer_within
    project = _tool_project(directory, name, route, deadline)
    named = {"worktree": str(directory), **({"task": task} if task else {}), **(values or {})}
    filled = _Values(named, lambda key: "task" if key == "task" else f"args.{key}")
    argv = [*project.prefix, *_argv(project.commands[name], filled, extra)]
    return _ran(name, argv, directory, env, project.pending.get(name), answer_within, route=route, started=started)


def ask_search(directory: Path, question: str, env: Mapping[str, str], within: float, route: Multiplexer) -> str:
    """What the reply to an operator ask adds: the output of the project's `ask-search` step on `question`, or the
    command to run by hand when it fails or outlasts `within` seconds. Empty when the project maps no such step."""
    try:
        project = load_project(directory, route)
        if not (template := project.commands.get(ASK_SEARCH)):
            return ""
        filled = _Values({"worktree": str(directory), "question": question}, lambda key: f"{{{key}}}")
        argv = _argv(template, filled, ())
    except CliError as exc:
        return f"\n\n{ASK_SEARCH} did not run: {exc}"
    env = {**env, "WORKSPACE": str(directory)}
    try:
        report = _ran(ASK_SEARCH, [*project.prefix, *argv], directory, env, None, within, fresh=True, route=route)
        if report["ok"]:
            return f"\n\n{ASK_SEARCH} on your question (if a line already answers it, board_withdraw_ask):\n{report['output']}"
    except CliError:  # a program that cannot run is named for the rerun as a failed one is
        pass
    return f"\n\n{ASK_SEARCH} failed; the ask is recorded. Run `{shlex.join(argv)}` before ending the turn."


def load_project(directory: Path, route: Multiplexer, deadline: float | None = None) -> Project:
    """The `[project]` table of `directory`'s settings file, the empty one when it has none."""
    try:
        return _load_project(directory, route, deadline)
    except (OSError, ValueError) as exc:
        raise CliError("refused", f"config: {exc}") from exc


def may_call_again(directory: Path, name: str, route: Multiplexer, deadline: float) -> bool:
    """Whether the project lets the step `name` be called again while its work runs: it maps a `pending` exit."""
    return name in _tool_project(directory, name, route, deadline).pending


def pr_template(
    directory: Path, route: Multiplexer, timeout: float | None = None, deadline: float | None = None
) -> Path | None:
    """The pull request template `directory` keeps, if any."""
    found = _script(route, _FIRST_FILE, str(directory), *PR_TEMPLATES, timeout=timeout, deadline=deadline).output
    return directory / found if found in PR_TEMPLATES else None


def _text(path: Path, route: Multiplexer, deadline: float | None) -> str:
    read = _script(route, 'cat "$1"', str(path), deadline=deadline)
    if read.exit_code:
        raise CliError("refused", read.output.strip())
    return read.output


def _shown(
    directory: Path,
    name: str,
    argv: Sequence[str],
    invoked: Callable[[bool, list[str]], str],
    route: Multiplexer,
    deadline: float | None,
) -> dict[str, Any]:
    """What running `name` needs; `invoked` words the call from whether it takes a task and the values it needs."""
    fields = [f for element in argv for _, f, _, _ in string.Formatter().parse(element) if f]
    needed = list(dict.fromkeys(f for f in fields if f not in _FILLED))
    found = pr_template(directory, route, deadline=deadline) if "body" in fields else None
    template = (
        {"path": found.relative_to(directory).as_posix(), "text": _text(found, route, deadline)} if found else None
    )
    return {
        "name": name,
        "argv": list(argv),
        "args": needed,
        "invocation": invoked("task" in fields, needed),
        "pr_body_template": template,
    }


def show(
    directory: Path, name: str, route: Multiplexer, cwd: str | None = None, deadline: float | None = None
) -> dict[str, Any]:
    """What `run` needs for `name`: the `args` its argv holds and, when it takes a `{body}`, the project's PR template.

    `cwd` is the directory the caller chose, which the worded `command_run` names again. A read that outlasts
    `deadline` is refused."""

    def invoked(takes_task: bool, needed: list[str]) -> str:
        call: dict[str, Any] = {"name": name, **({"cwd": cwd} if cwd else {})}
        if takes_task:
            call["task"] = "<TASK>"
        if needed:
            call["args"] = {field: f"<{field}>" for field in needed}
        return f"command_run {json.dumps(call)}"

    return _shown(
        directory, name, _tool_project(directory, name, route, deadline).commands[name], invoked, route, deadline
    )
