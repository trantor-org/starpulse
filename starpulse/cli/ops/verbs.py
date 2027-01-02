"""`starpulse config|doctor|session|skills|help --agent`: the process and ops verbs, and the two calls of a session.

    starpulse config check
    starpulse doctor
    starpulse session report settled --session ID
    starpulse session collect --session ID
    starpulse skills list
    starpulse skills install --claude-code
    starpulse help --agent

`serve`, `worker`, `reload` and `import-history` are listed for `--help` and run in their own
parsers (`__main__`). The board is reached through the lane-scoped MCP tools (the service's `/mcp` endpoint) or the HTTP API
(`starpulse.agent_tools.client.api_client`), never a CLI verb.

Every verb writes one JSON document to stdout, an error as `{"error": "...", "code": "..."}`, and nothing to stderr.
The exit code is the document's: 0 ok, 1 refused or invalid, 2 usage, 3 unavailable, 4 not found; `help --agent` lists them.
`doctor` checks the install: the config, the server, each adapter producing; `ok` is false, and the exit code 1, when any
check fails. `config check` loads the config and reports unknown keys, machine writers no adapter lists and the effective
config with its defaults. `skills` reads no server: it copies the bundled skills into the project or, with `--user`, the home directory.
"""

import argparse
import dataclasses
import functools
import json
import os
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from starpulse.agent_tools.client import api_client
from starpulse.contracts.values.store_values import SessionReport

if TYPE_CHECKING:
    from starpulse.runtime.config.loading import Config
lazy from starpulse.board import project_machines
lazy from starpulse.board.model.writes import ENGINE_WRITERS, TASK_ACTOR
lazy from starpulse.cli.ops import doctor
lazy from starpulse.cli.report import session
lazy from starpulse.cli.setup import skill_install
lazy from starpulse.machine_engine import load_machine
lazy from starpulse.machine_engine.model.compiled import MachineDefinitionError, refuse_unlisted
lazy from starpulse.runtime.config.loading import ConfigError, discover, load
lazy from starpulse.scheduler.model.config import ACTOR as SCHEDULER_ACTOR

#: What each exit code means, as the manifest says it.
EXIT_CODES = {
    0: "ok",
    1: "refused or invalid",
    2: "usage",
    3: "unavailable",
    4: "not found",
}
#: The exit code of each error `code`.
_ERROR_EXIT = {"refused": 1, "usage": 2, "unavailable": 3, "not_found": 4}

Verb = Callable[[argparse.Namespace, Mapping[str, str]], dict[str, Any]]


class _Parser(argparse.ArgumentParser):
    """A parser whose usage errors are `api_client.CliError`s, so they reach stdout as JSON instead of stderr as text."""

    def error(self, message: str) -> NoReturn:
        raise api_client.CliError("usage", message)


def _doctor(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """Every install check of `starpulse.cli.ops.doctor`; `ok` is false, and the exit code 1, when any fails."""
    base = api_client.server_url(args.server, environ)
    path = discover(args.config)
    try:
        config = load(path)
    except (OSError, ValueError) as exc:
        config = f"{path}: {exc}"
    ready = policies = served = None
    try:
        snapshot: dict[str, Any] | str = api_client.get_checked(base)
        ready = api_client.get(base, "/api/v1/health")
    except api_client.CliError as exc:
        snapshot = str(exc)
    else:
        try:
            policies = api_client.get_policies(base)
        except api_client.CliError as exc:
            policies = str(exc)
        try:
            served = api_client.read_json(base, "/api/v1/doctor")["checks"]
        except api_client.CliError as exc:
            served = str(exc)
    return doctor.run_checks(snapshot, config, doctor.LIVE, base, ready, policies, served)


def _skills_root(args: argparse.Namespace, environ: Mapping[str, str]) -> tuple[str, Path]:
    """Where a `skills` verb works: the project in the working directory, or with `--user` the home directory."""
    return ("user", Path(environ.get("HOME") or Path.home())) if args.user else ("project", Path.cwd())


def _skills_list(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:

    scope, root = _skills_root(args, environ)
    return {
        "scope": scope,
        "skills": [
            {
                "name": name,
                "description": skill_install.description(name),
                **{harness: skill_install.status(root, harness, name) for harness in skill_install.HARNESS_DIRS},
            }
            for name in skill_install.names()
        ],
    }


def _skills_install(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:

    harnesses = [harness for harness in skill_install.HARNESS_DIRS if getattr(args, harness.replace("-", "_"))]
    if not harnesses:
        flags = ", ".join(f"--{harness}" for harness in skill_install.HARNESS_DIRS)
        raise api_client.CliError("usage", f"choose the harness to install for: {flags}")
    scope, root = _skills_root(args, environ)
    try:
        return {"scope": scope, "installed": skill_install.install(root, harnesses, args.force)}
    except ValueError as exc:
        raise api_client.CliError("refused", str(exc)) from exc


def _plain(value: object) -> Any:
    """What JSON cannot hold, as text: a set as its sorted members, a regular expression as its pattern."""
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    if isinstance(value, re.Pattern):
        return value.pattern
    return str(value)


def _config_check(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """The config as it would run, every default filled in; `ok` is false, and the exit code 1, when it would not."""
    path = discover(args.config)
    checked: dict[str, Any] = {"file": str(path) if path else None, "unknown_keys": [], "errors": [], "config": None}
    try:
        config = load(path)
    except ConfigError as exc:
        return {**checked, "ok": False, "unknown_keys": list(exc.unknown_keys), "errors": [str(exc)]}
    except (OSError, ValueError) as exc:  # a file that is missing or not TOML
        return {**checked, "ok": False, "errors": [f"{path}: {exc}"]}
    effective = json.loads(json.dumps(dataclasses.asdict(config), default=_plain))
    base = path.parent if path else Path()
    if refused := _unlisted_writers(config, base):
        return {**checked, "ok": False, "errors": refused, "config": effective}
    return {**checked, "ok": True, "config": effective}


def _unlisted_writers(config: Config, base: Path) -> list[str]:
    """What `serve` refuses as it draws the project's machines: a writer naming a workflow no configured adapter lists."""
    if config.reads_domains_at_start():
        return []  # an adapter reads this instance's domains from its workflows as `serve` starts, which this offline check cannot read
    listed = [name for names in config.qualified_domains().values() for name in names]
    if not listed:
        return []
    board_file = base / str(config.board["machine"]) if "machine" in config.board else None
    try:
        board = {"board": load_machine(board_file)} if board_file else {}
        flows = {**board, **project_machines(base, board_file)}
    except (MachineDefinitionError, OSError) as exc:  # `machine validate` names the line; serve refuses it too
        return [str(exc)]
    refused = []
    for name, compiled in flows.items():
        try:
            refuse_unlisted(
                name,
                compiled.writers,
                [*listed, SCHEDULER_ACTOR, *([TASK_ACTOR, ENGINE_WRITERS] if config.task_actor else [])],
            )
        except MachineDefinitionError as exc:
            refused.append(str(exc))
    return refused


def _help(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    return _manifest(_parser())


def _leaves(
    parser: argparse.ArgumentParser, path: tuple[str, ...] = ()
) -> Iterator[tuple[str, argparse.ArgumentParser]]:
    """Each verb the parser dispatches to, as its words (`task show`) and its own parser."""
    for action in parser._actions:  # argparse offers no public way to list a parser's subcommands
        if isinstance(action, argparse._SubParsersAction):
            named = {
                id(sub): name for name, sub in reversed(action.choices.items())
            }  # an alias shares its verb's parser
            for sub in dict.fromkeys(action.choices.values()):
                yield from _leaves(sub, (*path, named[id(sub)]))
            return
    yield " ".join(path), parser


def _manifest(parser: argparse.ArgumentParser) -> dict[str, Any]:
    """Every verb with its arguments, output keys and exit codes, read off the parser."""
    return {
        "exit_codes": {str(code): meaning for code, meaning in EXIT_CODES.items()},
        "verbs": [
            {
                "verb": verb,
                "summary": leaf.description,
                "arguments": [
                    {"name": a.dest, "flags": a.option_strings, "required": a.required, "help": a.help}
                    for a in leaf._actions
                    if a.dest != "help"
                ],
                "outputs": leaf.get_default("outputs"),
                "exit_codes": leaf.get_default("exit_codes"),
            }
            for verb, leaf in _leaves(parser)
            if leaf.get_default(
                "run"
            )  # `serve`, `worker`, `import-history` and `reload` are listed for `--help` but read no running server
        ],
    }


@functools.cache
def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="starpulse",
        description="StarPulse: the process and ops verbs. The board is reached through the MCP tools or the HTTP API.",
        epilog="`starpulse serve` runs the server, `starpulse worker pulls` runs the pull request delivery loops alone, `starpulse worker scheduler` runs the scheduler alone, `starpulse import-history` adds earlier lane changes to the store, `starpulse reload` replaces the serve children whose code changed; each has its own --help.",
    )
    verbs = parser.add_subparsers(dest="command", required=True, metavar="command")
    # Listed so `--help` shows how to start the server; `__main__` hands these words to their own parsers before this one.
    verbs.add_parser("serve", help="run StarPulse's server", add_help=False)
    verbs.add_parser(
        "worker",
        help="run one context of the server as its own process (`worker pulls`, `worker scheduler`)",
        add_help=False,
    )
    verbs.add_parser(
        "import-history", help="add a board's earlier lane changes to the store, once each", add_help=False
    )
    verbs.add_parser(
        "reload",
        help="replace the serve children whose code changed, reload those whose config changed",
        add_help=False,
    )

    def leaf(
        group: argparse._SubParsersAction,
        name: str,
        summary: str,
        run: Verb,
        outputs: Sequence[str],
        exit_codes: Sequence[int],
        *,
        reads_server: bool = True,
        aliases: Sequence[str] = (),
    ) -> argparse.ArgumentParser:
        sub = group.add_parser(name, description=summary, help=summary, allow_abbrev=False, aliases=aliases)
        sub.set_defaults(run=run, outputs=list(outputs), exit_codes=list(exit_codes))
        if reads_server:
            sub.add_argument(
                "--server", help=f"the server's address, else $STARPULSE_URL, else {api_client.DEFAULT_SERVER}"
            )
        return sub

    config = verbs.add_parser("config", description="the config file", help="the config file")
    config_verbs = config.add_subparsers(dest="verb", required=True, metavar="verb")
    config_check = leaf(
        config_verbs,
        "check",
        "load the config: unknown keys by name, machine writers no adapter lists, and the effective config with its defaults",
        _config_check,
        ("ok", "file", "unknown_keys", "errors", "config"),
        (0, 1, 2),
        reads_server=False,
    )
    config_check.add_argument(
        "--config", type=Path, help="the TOML config file; default .starpulse/starpulse.toml when it exists"
    )
    check = leaf(
        verbs,
        "doctor",
        "check the install: config, the server, each adapter producing, each pass or fail",
        _doctor,
        ("ok", "checks"),
        (0, 1, 2),
    )
    check.add_argument(
        "--config", type=Path, help="the TOML config file; default .starpulse/starpulse.toml when it exists"
    )
    calls = verbs.add_parser("session", description="a session's own calls", help="a session's own calls")
    call_verbs = calls.add_subparsers(dest="verb", required=True, metavar="verb")
    report = leaf(
        call_verbs,
        "report",
        "say the session opened, settled, ended or is active, still at work after its turn",
        lambda args, environ: session.report(args, environ),
        ("reported",),
        (0, 1, 2, 3),
    )
    report.add_argument("event", choices=tuple(map(str, SessionReport)), help="what the session says")
    report.add_argument("--at", help="when it happened, as an ISO 8601 time with its zone; default now")
    report.add_argument("--blocked", action="store_true", help="a hook kept the turn that just ended going")
    collect = leaf(
        call_verbs,
        "collect",
        "the messages waiting for the session, oldest first, which marks them delivered",
        lambda args, environ: session.collect(args, environ),
        ("messages",),
        (0, 1, 2, 3),
    )
    take = leaf(
        call_verbs,
        "take",
        "hold the task as this session: refused while the task has a session",
        lambda args, environ: session.take(args, environ),
        ("session", "taskId"),
        (0, 1, 2, 3),
    )
    take.add_argument("task", help="the task's key")
    take.add_argument("--session", help="the session's id, else $STARPULSE_SESSION, else the harness's own")
    for sub in (report, collect):
        sub.add_argument("--session", help="the session's id, else $STARPULSE_SESSION")
    skills = verbs.add_parser("skills", description="the skills StarPulse bundles", help="the skills StarPulse bundles")
    skill_verbs = skills.add_subparsers(dest="verb", required=True, metavar="verb")
    listing = leaf(
        skill_verbs,
        "list",
        "each bundled skill with whether each harness has it installed, outdated or modified, or not at all",
        _skills_list,
        ("scope", "skills"),
        (0, 2),
        reads_server=False,
    )
    install = leaf(
        skill_verbs,
        "install",
        "copy the bundled skills to each chosen harness's skills directory; refuses a copy modified since install",
        _skills_install,
        ("scope", "installed"),
        (0, 1, 2),
        reads_server=False,
    )
    for sub in (listing, install):
        sub.add_argument("--user", action="store_true", help="the home directory's skills, not this project's")
    for harness, skills_dir in skill_install.HARNESS_DIRS.items():
        install.add_argument(f"--{harness}", action="store_true", help=f"install for {harness}, into {skills_dir}")
    install.add_argument("--force", action="store_true", help="replace a copy modified since install")
    manifest = leaf(
        verbs,
        "help",
        "the verb manifest: verbs, arguments, output keys and exit codes",
        _help,
        ("exit_codes", "verbs"),
        (0, 2),
        reads_server=False,
    )
    manifest.add_argument("--agent", action="store_true", required=True, help="print the manifest as JSON")
    return parser


def execute(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> tuple[int, dict[str, Any]]:
    """Run one verb: its exit status, as `EXIT_CODES` lists, and its JSON document."""
    try:
        args = _parser().parse_args(argv)
        result = args.run(args, environ)
        return (0 if result.get("ok", True) else 1), result  # only `doctor` and `config check` report `ok`
    except api_client.CliError as exc:
        return _ERROR_EXIT[exc.code], {"error": str(exc), "code": exc.code, **exc.extra}


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    """Run one verb and print its JSON document; the exit code is the document's, as `EXIT_CODES` lists."""
    status, document = execute(argv, environ)
    print(json.dumps(document))
    return status
