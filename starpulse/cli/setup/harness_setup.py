"""What `init` finds on this machine, writes on an account's machine and prints for its owner to add by hand.

Claude Code's settings files are never written: a session StarPulse launches takes its hooks and tools on its start
command, and one a person opens takes the line `opened_line` prints. Cursor takes both from two files in the account's
home folder, written through its route and merged by key, never by text: a key a file lacks is added, a list gains the
entries it lacks and a key held with another value is a conflict, so nothing its owner wrote is replaced.
"""

import difflib
import json
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from starpulse.contracts.requests import agent_key
from starpulse.runtime.config.loading import AccountFile
from starpulse.sessions.hook_rules import SESSION_HEADER, TOOL_HEADERS, claude_code_flags, claude_code_inbox_hook
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError
from starpulse.ssh import KNOWN_HOSTS, known_hosts_option

#: The program each harness is found by on `PATH`, in the order `init` suggests them.
HARNESSES = {"claude-code": "claude", "cursor": "cursor-agent"}

#: StarPulse's address for a session, unless its account names another.
SERVER = "http://127.0.0.1:8766"
_CLAUDE_CODE_TELEMETRY = {
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_LOGS_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/json",
    "OTEL_LOG_TOOL_DETAILS": "1",
}
#: A file of the far home folder, `$1` from it: exit 3 when there is none.
_READ = 'test -e "$HOME/$1" || exit 3; cat "$HOME/$1"'
#: Standard input into that file, which keeps its mode and any link: it is written once the input is whole.
_WRITE = (
    'umask 077; mkdir -p "$(dirname "$HOME/$1")" && new="$HOME/$1.$$" && cat >"$new" && cat "$new" >"$HOME/$1"; '
    'ended=$?; rm -f "$new"; exit "$ended"'
)


def found(programs: dict[str, str]) -> str | None:
    """The first of `programs` whose program is on `PATH`."""
    return next((name for name, program in programs.items() if shutil.which(program)), None)


def missing_for_commands(directory: Path) -> list[str]:
    """What the workspace commands `init` writes into `directory` still lack."""
    here = directory.resolve()
    if not shutil.which("git"):
        return ["`git` is not on PATH, and the workspace commands make git worktrees"]
    if not any((folder / ".git").exists() for folder in (here, *here.parents)):
        return [f"{directory} is not in a git checkout, and the workspace commands make git worktrees"]
    return []


def telemetry(server: str, receiver_port: int) -> dict[str, str]:
    """The variables that make a Claude Code session export to `receiver_port` of the machine `server` names."""
    host = urlsplit(server).hostname or "127.0.0.1"
    host = f"[{host}]" if ":" in host else host
    return {**_CLAUDE_CODE_TELEMETRY, "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://{host}:{receiver_port}"}


def opened_line(server: str, receiver_port: int) -> str:
    """The one line that gives a Claude Code session a person opens StarPulse's hooks, tools and telemetry. Each prompt
    and turn end posts its inbox, and with it how the session was opened: a Remote Control one may take no task."""
    inbox = claude_code_inbox_hook(server)
    command = ["claude", *claude_code_flags(server, {}, telemetry(server, receiver_port), [inbox])]
    return f"alias claude={shlex.quote(shlex.join(command))}"


def way_in(account: AccountFile, folder: Path) -> str:
    """What to add outside StarPulse's container so that it reaches `account`'s machine; `folder` is the settings'."""
    if account.adapter == "herdr":
        socket = (folder / Path(account.socket_path).expanduser()).resolve()
        return (
            "In the compose file, add this line under StarPulse's `volumes:`\n"
            f"      - ${{XDG_RUNTIME_DIR}}/herdr-core/default.sock:{socket}"
        )
    user = account.ssh_user or "the user StarPulse signs in as"
    address = f"{account.ssh_user}@{account.ssh_host}" if account.ssh_user else account.ssh_host
    port = ["-p", str(account.ssh_port)] if account.ssh_port else []
    key = (folder / Path(account.ssh_key).expanduser()).resolve() if account.ssh_key else None
    signing = ["-i", str(key)] if key else []
    kept = ["-o", known_hosts_option(folder / KNOWN_HOSTS)]
    return (
        f"On {account.ssh_host}, add this line to ~/.ssh/authorized_keys of {user}\n"
        f"      {_public_key(key)}\n"
        "StarPulse refuses a machine it does not know. Where StarPulse runs, run this once and accept its key\n"
        f"      {shlex.join(['ssh', *kept, *signing, *port, address, 'true'])}"
    )


def _public_key(key: Path | None) -> str:
    if key is None:
        return "(the public half of the key ssh uses; name the key file with `--ssh-key` to see it here)"
    if (public := Path(f"{key}.pub")).is_file():
        return public.read_text(encoding="utf-8").strip()
    if not key.is_file():
        return f"(no key at {key} yet: make one with `ssh-keygen -t ed25519 -N '' -f {shlex.quote(str(key))}`)"
    read = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(key)], capture_output=True, text=True, check=False)
    return read.stdout.strip() or f"(no public key could be read from {key}: {read.stderr.strip()})"


def _cursor_files(server: str) -> dict[str, dict[str, Any]]:
    # with no address named, each names the one the session's environment gives it: Cursor fills `url`, a shell the hook
    tools_address, hook_address = (server, server) if server else ("${env:STARPULSE_URL}", "$STARPULSE_URL")
    headers = {name: f"${{env:{variable}}}" for name, variable in TOOL_HEADERS.items()}

    # Cursor runs a hook only as a command: one `curl` posting its input, printing the answer StarPulse gives
    def post(limit_s: int) -> str:
        return (
            f'curl -sSf -m {limit_s} -H "Content-Type: application/json" '
            f'-H "{SESSION_HEADER}: ${TOOL_HEADERS[SESSION_HEADER]}" '
            f'-H "{agent_key.HEADER}: ${agent_key.VARIABLE}" '
            f'--data-binary @- "{hook_address}/api/v1/sessions:hook?harness=cursor"'
        )

    # Cursor exports no telemetry: its prompt, tool calls, turn end and exit are all StarPulse hears of a session.
    # A report runs at every tool call, so a server that hangs must not hold the agent long.
    report = {"command": post(5)}
    reported = ("beforeSubmitPrompt", "postToolUse", "postToolUseFailure", "stop", "sessionEnd")
    hooks = {"preToolUse": [{"matcher": "MCP:board_take", "command": post(45)}, report]}
    hooks |= {event: [report] for event in reported}
    return {
        ".cursor/hooks.json": {"version": 1, "hooks": hooks},
        ".cursor/mcp.json": {"mcpServers": {"starpulse": {"url": f"{tools_address}/mcp", "headers": headers}}},
    }


def _merged(held: Any, added: Any, key: str, conflicts: list[str]) -> Any:
    if isinstance(held, dict) and isinstance(added, dict):
        return held | {
            name: _merged(held[name], value, f"{key}.{name}" if key else name, conflicts) if name in held else value
            for name, value in added.items()
        }
    if isinstance(held, list) and isinstance(added, list):
        return held + [item for item in added if item not in held]
    if held != added:
        conflicts.append(f"{key or 'the file'} is {json.dumps(held)} and StarPulse adds {json.dumps(added)}")
    return held


def _far(route: Multiplexer, script: str, name: str, stdin: str | None = None) -> tuple[int, str]:
    done = route.run(["sh", "-c", script, "sh", name], PurePosixPath("/"), stdin)
    return done.exit_code, done.output


def _cursor_text(document: Mapping[str, Any]) -> str:
    """`document` as the text Cursor reads whole: it strips `//` and `/*...*/` comments even inside a string, then runs
    none of a file's hooks, so every `/` is written escaped."""
    return json.dumps(document, indent=2, ensure_ascii=False).replace("/", "\\/") + "\n"


def write_cursor(route: Multiplexer, server: str) -> tuple[str, list[str]]:
    """Add StarPulse to Cursor's two files in the home folder `route` reaches, and return the diff and each conflict.

    They name StarPulse at `server`, or with "" at the `STARPULSE_URL` of the session reading them. A
    conflict in either file writes neither. Raises `MultiplexerError` when a file cannot be read or written.
    """
    texts, shown, conflicts = {}, [], []
    for name, addition in _cursor_files(server).items():
        code, old = _far(route, _READ, name)
        if code not in {0, 3}:
            raise MultiplexerError(f"~/{name} could not be read: {old.strip()}")
        try:
            if "\ufffd" in old:  # a route answers bytes that are not UTF-8 so, and a write would keep them wrong
                raise ValueError("not UTF-8")
            held = {} if code else json.loads(old)
        except ValueError as exc:
            conflicts.append(f"~/{name} is not JSON ({exc})")
            continue
        clashes: list[str] = []
        merged = _merged(held, addition, "", clashes)
        conflicts += [f"~/{name}: {clash}" for clash in clashes]
        if merged != held:
            texts[name] = _cursor_text(merged)
            before = [] if code else old.splitlines()
            diff = difflib.unified_diff(before, texts[name].splitlines(), f"~/{name}", f"~/{name}", n=2, lineterm="")
            shown.append("\n".join(diff))
    if conflicts:
        return "", conflicts
    for name, text in texts.items():
        code, output = _far(route, _WRITE, name, text)
        if code:
            raise MultiplexerError(f"~/{name} could not be written: {output.strip()}")
    return "\n".join(shown), []
