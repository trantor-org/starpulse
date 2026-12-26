"""`starpulse init`: scaffold a first install in a directory, then `starpulse serve` runs it.

    starpulse init                        # Claude Code, in the current directory
    starpulse init --dir demo --harness claude-code
    starpulse init --adapter github --github-organisation acme   # also writes the GitHub adapter's configuration row

Writes `starpulse.toml` (a native `[board]` and `[board.actor]`, which pins a dispatched session to its Task, a `[scheduler]` table and a `[[producers]]`
entry whose token is read from `STARPULSE_TOKEN`), `board.yaml` (a five-State machine whose States declare their roles; a created Task waits in Backlog, which a session is dispatched from), `.starpulse/board/config.yml` (the board's lanes, the
machine's States), an empty `tasks/`, `policies/session-steps.json` (a policy that names the board's roles and whose rules nudge a settled or silent session,
resume a lost one, stop a waiting task's session and wake it, and end an ended task's sessions and workspace; it starts no task) and the harness's telemetry export settings (`.claude/settings.json` for Claude Code, so its sessions reach the OTLP receiver
and link to the Tasks they claim). It creates the store beside `starpulse.toml` and stores the policy there as `POST /api/v1/policies` would. Each
`--adapter` chosen is enabled there too, the row the Admin API reads and changes afterwards (`PATCH /api/v1/admin/adapters/<name>`). It writes nothing when
any of them exists or an adapter's settings cannot run, says which on stderr and exits 1; it never writes a token, and a secret is named by its
environment variable.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import starpulse.event_log.migrate as migrations
from starpulse.contracts.github_config import GitHub
from starpulse.event_log.event_log import store_engine
from starpulse.event_log.location import DEFAULT_FILE, database_url
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.harness.model.claude_code_config import OTLP_PORT
from starpulse.intake.catalog import CATALOG
from starpulse.intake.configured import Adapters

CONFIG = """\
[board]
path = ".starpulse/board"
machine = "board.yaml"

[board.actor]

[scheduler]
lane = "backlog"

# The producer that posts machine events and runs; set STARPULSE_TOKEN in the server's environment.
[[producers]]
name = "HARNESS"
token_env = "STARPULSE_TOKEN"
"""

MACHINE = """\
name: board
states:
  new: {initial: true}
  backlog: {role: ready}
  in_progress: {role: working}
  review: {role: review}
  done: {final: true, role: done}
events:
  CREATE: [{from: new, to: backlog}]
  START: [{from: backlog, to: in_progress}]
  REVIEW: [{from: in_progress, to: review}]
  REWORK: [{from: review, to: in_progress}]
  FINISH: [{from: review, to: done}]
"""

#: The board's lanes, spelled as `MACHINE`'s States: `config check` fails when the two disagree.
BOARD_CONFIG = """\
project_name: demo
statuses: [Backlog, In Progress, Review, Done]
task_prefix: task
"""

#: The scaffolded policy, in the body `POST /api/v1/policies` takes.
POLICY = Path("policies") / "session-steps.json"

CLAUDE_CODE_TELEMETRY = {
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_LOGS_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/json",
    "OTEL_LOG_TOOL_DETAILS": "1",
}

#: Each harness's telemetry settings file, relative to the install, and the `env` it sets.
TELEMETRY = {"claude-code": (Path(".claude") / "settings.json", CLAUDE_CODE_TELEMETRY)}


def _files(harness: str, receiver_port: int) -> dict[Path, str]:
    settings, env = TELEMETRY[harness]
    env = {**env, "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{receiver_port}"}
    return {
        Path("starpulse.toml"): CONFIG.replace("HARNESS", harness),
        Path("board.yaml"): MACHINE,
        Path(".starpulse") / "board" / "config.yml": BOARD_CONFIG,
        Path(".starpulse") / "board" / "tasks" / ".gitkeep": "",
        POLICY: (Path(__file__).parent / "scaffold" / POLICY).read_text(),
        settings: json.dumps({"env": env}, indent=2) + "\n",
    }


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
    migrations.migrate(engine := store_engine(database_url(None, directory)))
    # The policy binds no transition hook, so it names no state to resolve. The API's checks live in `views`, above
    # this tier; a test holds that the API takes the file and stores what this does.
    PolicyRegistry(engine).put(json.loads(policy), [])
    for name, settings in adapters.items():
        Adapters(engine, CATALOG).put(name, True, settings)
    engine.dispose()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="starpulse init", description="scaffold a first StarPulse install")
    parser.add_argument("--dir", type=Path, default=Path(), help="the directory to scaffold (default .)")
    parser.add_argument(
        "--harness", choices=sorted(TELEMETRY), default="claude-code", help="the harness to export telemetry from"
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

    chosen = _adapter_settings(args)
    for name, settings in chosen.items():
        try:
            CATALOG[name].parse(settings)
        except ValueError as exc:
            print(f"starpulse init: {exc}; nothing written", file=sys.stderr)
            return 1
    # the shared receiver takes the exports only with both adapters; else the standalone `starpulse.runtime.claude_code`
    port = GitHub.port if {"github", "claude_code"} <= chosen.keys() else OTLP_PORT
    files = {args.dir / name: text for name, text in _files(args.harness, port).items()}
    store = args.dir / DEFAULT_FILE
    existing = [str(path) for path in [*files, store] if path.exists()]
    if existing:
        print(f"starpulse init: {', '.join(existing)} already exists; nothing written", file=sys.stderr)
        return 1
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _write_store(args.dir, files[args.dir / POLICY], chosen)
    written = [*files, store]
    secrets = ["STARPULSE_TOKEN", *([args.github_secret_env] if "github" in chosen else [])]
    print(f"wrote {', '.join(str(path) for path in written)}; set {' and '.join(secrets)}, then run `starpulse serve`")
    return 0
