"""`starpulse init`: scaffold a first install in a directory, then `starpulse serve` runs it.

    starpulse init                        # the harness and terminal found on PATH, in the current directory
    starpulse init --dir demo --harness cursor --workspace commands
    starpulse init --adapter github --github-organisation acme   # also writes the GitHub adapter's configuration row

Writes `.starpulse/starpulse.toml` (the harness, the terminal, the `[workspace]` kind, a native `[board]`, a
`[scheduler]` table and the `agent` adapter's row, whose password is read from `STARPULSE_TOKEN`), `board.yaml`,
`.starpulse/board/` and
`policies/session-steps.json`, whose rules make the workspace and launch the session of a start, nudge and resume
sessions, stop a waiting task's session and wake it, end an ended task's, and archive a task an agent asked to
archive. `--workspace commands` also writes the script its argvs run. It creates the store beside the settings file,
stores the policy there and enables each `--adapter`.

The harness's own settings files get StarPulse's hooks, tool server and telemetry export. One that exists is added to by
key, after the diff is printed. It writes nothing when another of its files exists, a setting conflicts with an addition
or an adapter's settings cannot run: it says which on stderr and exits 1. It never writes a token.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, get_args

import starpulse.event_log.migrate as migrations
from starpulse.cli import harness_setup
from starpulse.event_log.event_log import store_engine
from starpulse.event_log.location import DEFAULT_FILE, PROJECT_DIRECTORY, database_url, sqlite_file
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.github.model.settings import GitHub
from starpulse.harness.model.claude_code_config import OTLP_PORT
from starpulse.intake.declaration.catalog import CATALOG
from starpulse.intake.declaration.configured import Adapters
from starpulse.runtime.config_file import SETTINGS, from_environment, settings_file
from starpulse.sessions.workspace import WorkspaceKind

CONFIG = """\
harness = "HARNESS"
terminal = "TERMINAL"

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
  REWORK: [{from: review, to: in_progress}]
  FINISH: [{from: review, to: done}]
  ACTOR_FAULT: [{from: [backlog, in_progress, review, needs_attention], to: needs_attention}]
  START_FAILED: [{from: [backlog, in_progress, review], to: needs_attention}]
  RESUME: [{from: needs_attention, to: in_progress}]
  ARCHIVE: [{from: [backlog, in_progress, review, needs_attention], to: archived}]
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


def _files(harness: str, terminal: str, workspace: str) -> dict[Path, str]:
    """The files that are StarPulse's alone, so `init` replaces none of them."""
    commands = WORKSPACE_COMMANDS if workspace == "commands" else ""
    config = CONFIG.replace("HARNESS", harness).replace("TERMINAL", terminal)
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


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="starpulse init", description="scaffold a first StarPulse install")
    parser.add_argument("--dir", type=Path, default=Path(), help="the directory to scaffold (default .)")
    parser.add_argument(
        "--harness", choices=sorted(harness_setup.HARNESSES), help="the harness to set up (default: the one found)"
    )
    parser.add_argument(
        "--workspace",
        choices=get_args(WorkspaceKind),
        default="none",
        help="the folder a task's sessions work in: the harness's own, git worktree commands to edit, or none",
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
    args = parser.parse_args(argv)
    settings_file(args.dir)  # refuses settings left at the root, which a new file would replace with defaults

    chosen = _adapter_settings(args)
    for name, settings in chosen.items():
        try:
            CATALOG[name].parse(settings)
        except ValueError as exc:
            print(f"starpulse init: {exc}; nothing written", file=sys.stderr)
            return 1
    # the shared receiver takes the exports only with both adapters; else the standalone `starpulse.runtime.claude_code`
    port = GitHub.port if {"github", "claude_code"} <= chosen.keys() else OTLP_PORT
    harness = args.harness or harness_setup.found(harness_setup.HARNESSES) or "claude-code"
    terminal = harness_setup.found(harness_setup.TERMINALS) or "plain"
    files = {args.dir / name: text for name, text in _files(harness, terminal, args.workspace).items()}
    store = args.dir / PROJECT_DIRECTORY / DEFAULT_FILE
    if named := from_environment("database_url"):
        try:
            store = sqlite_file(named)
        except ValueError as exc:
            print(f"starpulse init: {exc}; nothing written", file=sys.stderr)
            return 1
    # a store left at the root is another install's: a new one beside it would start an empty board
    existing = [str(path) for path in [*files, store, args.dir / DEFAULT_FILE] if path.exists()]
    if existing:
        print(f"starpulse init: {', '.join(existing)} already exists; nothing written", file=sys.stderr)
        return 1
    added = harness_setup.additions(harness, port)
    settings, diff, conflicts = harness_setup.merge(args.dir, added)
    if conflicts:
        for conflict in conflicts:
            print(f"starpulse init: {conflict}; nothing written", file=sys.stderr)
        return 1
    if diff:
        print(diff)
    for path, text in (files | settings).items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _write_store(args.dir / PROJECT_DIRECTORY, files[args.dir / POLICY], chosen)
    written = [*files, *settings, store]
    secrets = ["STARPULSE_TOKEN", *([args.github_secret_env] if "github" in chosen else [])]
    print(f"{harness} in {terminal} (`harness` and `terminal` in {SETTINGS} change them)")
    for lack in harness_setup.missing(harness, terminal, args.workspace, args.dir):
        print(f"starpulse init: {lack}", file=sys.stderr)
    if args.workspace == "commands":
        committed = " and ".join(str(args.dir / name) for name in added)
        print(f"commit {committed} before starting a task: its worktree holds only committed files")
    print(f"wrote {', '.join(str(path) for path in written)}; set {' and '.join(secrets)}, then run `starpulse serve`")
    return 0
