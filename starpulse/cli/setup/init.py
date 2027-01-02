"""`starpulse init`: set up an install in a directory, which `starpulse serve` then runs. It can be run again.

    starpulse init                        # asks for the accounts at a terminal; without one, sets up none
    starpulse init --account main --multiplexer ssh --ssh-host box --ssh-key ssh/main
    starpulse init --dir demo --harness cursor --workspace commands
    starpulse init --adapter github --github-organisation acme   # also writes the GitHub adapter's configuration row

The first run writes `.starpulse/starpulse.toml` (the harness, the `[workspace]` kind, a native
`[board]`, a `[scheduler]` table, the `agent` adapter's row, whose password is read from `STARPULSE_TOKEN`, and one
`[[accounts]]` table per account), `board.yaml`, `.starpulse/board/` and `policies/session-steps.json`, whose rules make
the workspace and launch the session of a start, nudge and resume sessions, stop a waiting task's session and wake it,
end an ended task's, and carry out an operator's move, a freeze or unfreeze, and an agent's ask or archive request.
`--workspace commands` also writes the script its argvs run. It creates the store beside the settings file, stores the
policy there and enables each `--adapter`. It writes nothing when another of its files exists or an adapter's settings
cannot run: it says which on stderr and exits 1. It never writes a token.

A run again changes none of that, and is refused when an answer differs from what the install holds. Every run prints
what to add outside StarPulse for each account, writes Cursor's two files on a Cursor account's machine, showing the
change, and prints the line a session a person opens takes. No Claude Code settings file is written.

A run ends by checking each account that names a multiplexer, once StarPulse is running: it starts a throwaway session
there, sees it report in, wakes it and closes it, and exits 1 naming the step that failed.
"""

import argparse
import json
import sys
import tomllib
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any, get_args

import starpulse.event_log.database.migrate as migrations
from starpulse.cli.setup import harness_setup, init_accounts
from starpulse.event_log.database.location import DEFAULT_FILE, PROJECT_DIRECTORY, database_url, sqlite_file
from starpulse.event_log.log.event_log import store_engine
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.github.model.settings import GitHub
from starpulse.harness.model.claude_code_config import OTLP_PORT
from starpulse.intake.declaration.catalog import CATALOG
from starpulse.intake.declaration.configured import Adapters
from starpulse.runtime.config.file import SETTINGS, from_environment, settings_file
from starpulse.runtime.config.loading import AccountFile
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError
from starpulse.sessions.workspace import WorkspaceKind
from starpulse.ssh import KNOWN_HOSTS, known_hosts_option

CONFIG = """\
harness = "HARNESS"

[board]
path = "board"
machine = "../board.yaml"

[board.actor]

[scheduler]
lane = "backlog"

# The folder a task's sessions work in: "none", "harness" or "commands".
[workspace]
kind = "KIND"
COMMANDS
"""

MACHINE = """\
name: board
states:
  new: {initial: true}
  backlog: {role: ready}
  in_progress: {role: working}
  needs_attention: {role: attention}
  review: {role: review}
  done: {final: true, role: done}
  archived: {final: true}
events:
  CREATE: [{from: new, to: backlog}]
  START: [{from: backlog, to: in_progress}]
  REVIEW: [{from: in_progress, to: review}]
  DEFER: [{from: in_progress, to: needs_attention}]
  REWORK: [{from: review, to: in_progress}]
  FINISH: [{from: review, to: done}]
  ACTOR_FAULT: [{from: [backlog, in_progress, review, needs_attention], to: needs_attention}]
  START_FAILED: [{from: [backlog, in_progress, review], to: needs_attention}]
  # refused while the parked question is unanswered: an agent and the task actor write this one
  RESUME:
    - {from: needs_attention, to: in_progress, unless: {all: [{subject: event, field: ask_unanswered, op: is, value: true}]}}
  # the operator's move of a task, which the task actor makes from its request
  OPERATOR_MOVE:
    - {from: [backlog, needs_attention, review], to: in_progress}
    - {from: in_progress, to: review}
    - {from: [backlog, in_progress, review], to: needs_attention}
    - {from: review, to: done}
  # the guard also refuses an agent's archive request; the operator's `DELETE` takes no edge
  ARCHIVE:
    - {from: [backlog, in_progress, review], to: archived}
    - {from: needs_attention, to: archived, unless: {all: [{subject: event, field: ask_unanswered, op: is, value: true}]}}
  # a freeze keeps the lane: the task actor writes it from the request
  FREEZE:
    - {from: backlog, to: backlog}
    - {from: in_progress, to: in_progress}
    - {from: needs_attention, to: needs_attention}
    - {from: review, to: review}
  UNFREEZE:
    - {from: backlog, to: backlog}
    - {from: in_progress, to: in_progress}
    - {from: needs_attention, to: needs_attention}
    - {from: review, to: review}
writers:
  OPERATOR_MOVE:
    - {actor: operator, trigger: "the operator moves a task"}
    - {actor: starpulse/task-actor, trigger: "backlog waits requests move"}
    - {actor: starpulse/task-actor, trigger: "in_progress waits requests move"}
    - {actor: starpulse/task-actor, trigger: "review waits requests move"}
    - {actor: starpulse/task-actor, trigger: "needs_attention waits requests move"}
"""

#: The board's lanes, spelled as `MACHINE`'s States after `new`. `archived` is no lane: an archived task leaves the board.
BOARD_CONFIG = """\
project_name: demo
statuses: [Backlog, In Progress, Needs attention, Review, Done]
task_prefix: task
"""

#: The scaffolded policy, in the body `POST /api/v1/policies` takes.
POLICY = Path("policies") / "session-steps.json"

SCAFFOLD = Path(__file__).parent / "scaffold"
#: The script `--workspace commands` writes, and the argvs that run it.
WORKSPACE_SCRIPT = Path(".starpulse") / "workspace.sh"
WORKSPACE_COMMANDS = f"""\
make = ["sh", "{WORKSPACE_SCRIPT.as_posix()}", "make", "{{id}}"]
remove = ["sh", "{WORKSPACE_SCRIPT.as_posix()}", "remove", "{{folder}}"]
"""


def _files(harness: str, workspace: str) -> dict[Path, str]:
    """The files that are StarPulse's alone, so `init` replaces none of them."""
    commands = WORKSPACE_COMMANDS if workspace == "commands" else ""
    config = CONFIG.replace("HARNESS", harness)
    files = {
        SETTINGS: config.replace("KIND", workspace).replace("COMMANDS", commands),
        Path("board.yaml"): MACHINE,
        Path(".starpulse") / "board" / "config.yml": BOARD_CONFIG,
        Path(".starpulse") / "board" / "tasks" / ".gitkeep": "",
        POLICY: (SCAFFOLD / POLICY).read_text(),
    }
    if commands:
        files[WORKSPACE_SCRIPT] = (SCAFFOLD / WORKSPACE_SCRIPT.name).read_text()
    return files


def _adapter_settings(args: argparse.Namespace) -> dict[str, dict[str, Any]]:
    """The settings of each adapter chosen, by name."""
    github = {
        "secret_env": args.github_secret_env,
        "organisation": args.github_organisation,
        "repositories": args.github_repository or None,
    }
    settings = {"github": {key: value for key, value in github.items() if value is not None}, "claude_code": {}}
    return {name: settings[name] for name in dict.fromkeys(args.adapter)}


def _write_store(directory: Path, policy: str, adapters: dict[str, dict[str, Any]]) -> None:
    """The store with `policy`, the `adapters` chosen and the `agent` adapter the harness posts through."""
    migrations.migrate(engine := store_engine(database_url(from_environment("database_url"), directory)))
    # The policy binds no transition hook, so it names no state to resolve. The API's checks live in `views`, above
    # this tier; a test holds that the API takes the file and stores what this does.
    PolicyRegistry(engine).put(json.loads(policy), [])
    for name, settings in {**adapters, "agent": {"token_env": "STARPULSE_TOKEN"}}.items():
        Adapters(engine, CATALOG).put(name, True, settings)
    engine.dispose()


def _refused(why: str) -> int:
    print(f"starpulse init: {why}; nothing written", file=sys.stderr)
    return 1


def _port(adapters: Collection[str]) -> int:
    # the shared receiver takes the exports only with both adapters; else the standalone `starpulse.runtime.claude_code`
    return GitHub.port if {"github", "claude_code"} <= set(adapters) else OTLP_PORT


def _enabled(directory: Path) -> dict[str, Any]:
    """The settings of each adapter the store of the install in `directory` runs, by name."""
    url = database_url(from_environment("database_url"), directory / PROJECT_DIRECTORY)
    rows = Adapters(engine := store_engine(url), CATALOG).listing()
    engine.dispose()
    return {row.name: row.settings for row in rows if row.enabled}


def _differences(
    args: argparse.Namespace,
    held: dict[str, Any],
    accounts: list[AccountFile],
    adapters: dict[str, dict[str, Any]],
    rows: dict[str, Any],
) -> list[str]:
    """Each answer the install, its settings `held` and its adapter `rows`, does not hold."""
    found = [f"{SETTINGS} {one}" for one in init_accounts.differences(held, accounts)]
    if args.harness and args.harness != held.get("harness"):
        found.append(f"{SETTINGS} holds another harness")
    if args.workspace and args.workspace != held.get("workspace", {}).get("kind", "none"):
        found.append(f"{SETTINGS} holds another workspace kind")
    found += [
        f"the store holds another {name} adapter row"
        for name, settings in adapters.items()
        if rows.get(name) != settings
    ]
    return found


def _account_table(account: AccountFile, port: int) -> str:
    """`account`'s table, a Claude Code account's with the variables that export its sessions' telemetry."""
    address = account.starpulse_url or harness_setup.SERVER
    env = harness_setup.telemetry(address, port) if account.harness == "claude-code" else {}
    return init_accounts.table(account, env)


def _say_no_account(harness: str, port: int) -> None:
    """What a `harness` install with no account lacks, and the table that keeps it."""
    lost = "StarPulse starts no session"
    if harness == "cursor":
        lost += " and Cursor's files are not written: they go to an account's machine"
    lost += f". Add this to {SETTINGS} with your machine's name, then run `starpulse init` again"
    account = {"harness": harness, "name": "main", "adapter": "ssh", "ssh_host": "your-machine"}
    table = _account_table(AccountFile.model_validate(account), port)
    print(f"starpulse init: no account, so {lost}\n{table}", file=sys.stderr, end="")


def _scaffold(
    args: argparse.Namespace,
    accounts: list[AccountFile],
    harness: str,
    adapters: dict[str, dict[str, Any]],
    port: int,
    store: Path,
) -> int:
    """Write the files and the store of a new install."""
    workspace = args.workspace or "none"
    files = {args.dir / name: text for name, text in _files(harness, workspace).items()}
    # a store left at the root is another install's: a new one beside it would start an empty board
    existing = [str(path) for path in [*files, store, args.dir / DEFAULT_FILE] if path.exists()]
    if existing:
        return _refused(f"{', '.join(existing)} already exists")
    for account in accounts:
        files[args.dir / SETTINGS] += "\n" + _account_table(account, port)
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _write_store(args.dir / PROJECT_DIRECTORY, files[args.dir / POLICY], adapters)
    secrets = ["STARPULSE_TOKEN", *([args.github_secret_env] if "github" in adapters else [])]
    lacks = harness_setup.missing_for_commands(args.dir) if workspace == "commands" else []
    if accounts and not any(account.adapter for account in accounts):
        lacks.append(f"no account names an `adapter`, so StarPulse starts no session (`[[accounts]]` in {SETTINGS})")
    for lack in lacks:
        print(f"starpulse init: {lack}", file=sys.stderr)
    written = ", ".join(str(path) for path in [*files, store])
    print(f"wrote {written}; set {' and '.join(secrets)}, then run `starpulse serve`")
    if not accounts:
        _say_no_account(harness, port)
    return 0


#: The adapter that reaches an account's machine, its relative paths read from the folder given.
RouteTo = Callable[[AccountFile, Path], Multiplexer]


def _no_route(account: AccountFile, _folder: Path) -> Multiplexer:
    raise MultiplexerError(f"this call wires no adapter to the machine of {account.name!r}")


def _reach_cursor(account: AccountFile, folder: Path, route_to: RouteTo) -> int:
    """Write Cursor's two files on `account`'s machine and show the change."""
    if not account.adapter:
        print(f"{account.name}: it names no multiplexer, so Cursor's files are not written")
        return 0
    try:
        # an SSH account that names none is reached by its connection's way back, whose address only its sessions have
        address = account.starpulse_url or ("" if account.adapter == "ssh" else harness_setup.SERVER)
        diff, conflicts = harness_setup.write_cursor(route_to(account, folder), address)
    except MultiplexerError as exc:
        conflicts, diff = [f"{exc}; add what is above, then run `starpulse init` again with the same answers"], ""
    for conflict in conflicts:
        print(f"starpulse init: {account.name}: {conflict}; Cursor's files are unchanged", file=sys.stderr)
    if diff:
        print(diff)
    return 1 if conflicts else 0


def _reach(accounts: list[AccountFile], harness: str, folder: Path, port: int, route_to: RouteTo) -> int:
    """Print what each account needs added by hand and write what its machine takes; 1 when a machine took nothing."""
    failed = 0
    for account in accounts:
        if account.adapter:
            print(f"{account.name}: {harness_setup.way_in(account, folder)}")
        if account.harness == "cursor":
            failed |= _reach_cursor(account, folder, route_to)
    opened: list[str] = [harness_setup.SERVER] if not accounts and harness == "claude-code" else []
    for account in accounts:
        if account.harness != "claude-code":
            continue
        if account.adapter == "ssh" and not account.starpulse_url:
            print(
                f"{account.name}: no shell line for a session you open yourself there, since StarPulse's address as "
                f"that machine reaches it is not known. Set `starpulse_url` on its account in {SETTINGS}, then run "
                "`starpulse init` again"
            )
        else:
            opened.append(account.starpulse_url or harness_setup.SERVER)
    for address in dict.fromkeys(opened):
        print("For a Claude Code session you open yourself, add this line to your shell's startup file")
        print(harness_setup.opened_line(address, port))
    return failed


#: Checks the accounts of the settings file given and returns each fault.
Check = Callable[[Path, list[AccountFile]], list[str]]


def _no_check(_settings: Path, _accounts: list[AccountFile]) -> list[str]:
    return []


def _checked(check: Check, settings: Path, accounts: list[AccountFile]) -> int:
    """Run `check` and print each fault it finds; 1 when it finds any."""
    faults = check(settings.resolve(), accounts)
    for fault in faults:
        print(f"starpulse init: {fault}", file=sys.stderr)
    return 1 if faults else 0


def main(argv: list[str], route_to: RouteTo = _no_route, check: Check = _no_check) -> int:
    parser = argparse.ArgumentParser(
        prog="starpulse init", description="set up a StarPulse install; safe to run again", allow_abbrev=False
    )
    parser.add_argument("--dir", type=Path, default=Path(), help="the directory to set up (default .)")
    parser.add_argument(
        "--harness",
        choices=sorted(harness_setup.HARNESSES),
        help="the board's harness (default: the first account's, else the one found)",
    )
    parser.add_argument(
        "--workspace",
        choices=get_args(WorkspaceKind),
        help="the folder a task's sessions work in: the harness's own, git worktree commands to edit, or none (default)",
    )
    parser.add_argument(
        "--adapter", action="append", default=[], choices=sorted(CATALOG), help="an adapter to enable; repeat for more"
    )
    parser.add_argument("--github-organisation", help="the organisation whose GitHub deliveries are accepted")
    parser.add_argument(
        "--github-repository", action="append", help="an owner/name repository whose GitHub deliveries are accepted"
    )
    parser.add_argument(
        "--github-secret-env",
        default="GITHUB_WEBHOOK_SECRET",
        help="the environment variable that holds the GitHub webhook secret (default %(default)s)",
    )
    init_accounts.add_flags(parser)
    args = parser.parse_args(argv)
    installed = settings_file(args.dir)  # refuses settings left at the root, else replaced with defaults

    chosen = _adapter_settings(args)
    for name, settings in chosen.items():
        try:
            CATALOG[name].parse(settings)
        except ValueError as exc:
            return _refused(str(exc))
    found = args.harness or harness_setup.found(harness_setup.HARNESSES) or "claude-code"
    try:
        answers = args.accounts or (init_accounts.ask(found) if sys.stdin.isatty() else [])
        accounts = init_accounts.read(answers, found)
        named = from_environment("database_url")
        store = sqlite_file(named) if named else args.dir / PROJECT_DIRECTORY / DEFAULT_FILE
        # an install is its settings and its store; one of them alone is left for `_scaffold` to refuse
        held = tomllib.loads(installed.read_text(encoding="utf-8")) if installed and store.exists() else None
        kept = [AccountFile(**row) for row in (held or {}).get("accounts", [])]
        if any(account.adapter == "ssh" for account in (*accounts, *kept)):
            known_hosts_option((args.dir / SETTINGS).resolve().parent / KNOWN_HOSTS)
    except (ValueError, EOFError) as exc:
        return _refused(str(exc))
    folder = (args.dir / SETTINGS).resolve().parent  # as the server reads a relative path of the settings file
    if held is None:
        harness = args.harness or (accounts[0].harness if accounts else found)
        port = _port(chosen)
        if code := _scaffold(args, accounts, harness, chosen, port, store):
            return code
        reached = _reach(accounts, harness, folder, port, route_to)
        return reached | _checked(check, args.dir / SETTINGS, accounts)
    rows = _enabled(args.dir)
    if differences := _differences(args, held, accounts, chosen, rows):
        return _refused(", ".join(differences))
    print(f"{args.dir / SETTINGS} holds these answers already")
    reached = _reach(kept, held.get("harness", found), folder, _port(rows), route_to)
    return reached | _checked(check, args.dir / SETTINGS, kept)
