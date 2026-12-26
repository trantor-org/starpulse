"""The harness and terminal `init` finds on this machine, and what it adds to the harness's own settings files.

A settings file is merged by key, never by text: a key it lacks is added, a list gains the entries it lacks and a key
held with another value is a conflict, so nothing its owner wrote is replaced.
"""

import difflib
import json
import shutil
from pathlib import Path
from typing import Any

#: The program each harness and terminal is found by on `PATH`, in the order `init` suggests them.
HARNESSES = {"claude-code": "claude", "cursor": "cursor-agent"}
TERMINALS = {"tmux": "tmux", "herdr": "hc"}

_HOOK = {"type": "command", "command": "starpulse session-hook"}
_SERVER = "http://127.0.0.1:8766"
#: The tool server's request headers and the launch variables that fill them.
_HEADERS = {
    "X-Starpulse-Task": "STARPULSE_TASK",
    "X-Starpulse-Worktree": "STARPULSE_WORKTREE",
    "X-Starpulse-Session": "STARPULSE_LAUNCH",
}
_CLAUDE_CODE_TELEMETRY = {
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_LOGS_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/json",
    "OTEL_LOG_TOOL_DETAILS": "1",
}


def found(programs: dict[str, str]) -> str | None:
    """The first of `programs` whose program is on `PATH`."""
    return next((name for name, program in programs.items() if shutil.which(program)), None)


def missing(harness: str, terminal: str, workspace: str, directory: Path) -> list[str]:
    """What a `harness` in `terminal` with `workspace` in `directory` still lacks, one plain sentence each."""
    lacks = []
    if not found(HARNESSES):
        lacks.append(
            f"no harness found: install Claude Code (`claude`) or Cursor (`cursor-agent`); set up for {harness}"
        )
    elif not shutil.which(HARNESSES[harness]):
        lacks.append(f"`{HARNESSES[harness]}` is not on PATH: install it before a {harness} session")
    if terminal == "plain":
        lacks.append('no terminal found: install tmux (`tmux`) or herdr (`hc`); "plain" starts no session by itself')
    if not shutil.which("starpulse"):
        lacks.append("`starpulse` is not on PATH, so the harness hooks cannot run it: install it, as its README says")
    if workspace == "commands":
        here = directory.resolve()
        if not shutil.which("git"):
            lacks.append("`git` is not on PATH, and the workspace commands make git worktrees")
        elif not any((folder / ".git").exists() for folder in (here, *here.parents)):
            lacks.append(f"{directory} is not in a git checkout, and the workspace commands make git worktrees")
    return lacks


def additions(harness: str, receiver_port: int) -> dict[Path, dict[str, Any]]:
    """What `harness` needs in each of its settings files: StarPulse's hooks and tool server, and for Claude Code the
    telemetry export to `receiver_port`."""
    if harness == "cursor":
        headers = {name: f"${{env:{variable}}}" for name, variable in _HEADERS.items()}
        hook = {"matcher": "MCP:board_take", "command": _HOOK["command"]}
        return {
            Path(".cursor") / "hooks.json": {"version": 1, "hooks": {"preToolUse": [hook]}},
            Path(".cursor") / "mcp.json": {"mcpServers": {"starpulse": {"url": f"{_SERVER}/mcp", "headers": headers}}},
        }
    headers = {name: f"${{{variable}:-}}" for name, variable in _HEADERS.items()}
    server = {"type": "http", "url": f"${{STARPULSE_URL:-{_SERVER}}}/mcp", "headers": headers}
    hooks = {
        "Stop": [{"hooks": [{**_HOOK, "timeout": 45}]}],
        "PreToolUse": [{"matcher": "mcp__starpulse__board_take", "hooks": [_HOOK]}],
    }
    env = {**_CLAUDE_CODE_TELEMETRY, "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{receiver_port}"}
    return {
        Path(".claude") / "settings.json": {"env": env, "hooks": hooks, "enabledMcpjsonServers": ["starpulse"]},
        Path(".mcp.json"): {"mcpServers": {"starpulse": server}},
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


def _text(settings: Any) -> str:
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def merge(directory: Path, added: dict[Path, dict[str, Any]]) -> tuple[dict[Path, str], str, list[str]]:
    """The text of each settings file under `directory` that `added` changes, the diff of those that already exist and
    each conflict. Writes nothing."""
    texts, shown, conflicts = {}, [], []
    for name, addition in added.items():
        path = directory / name
        if not path.exists():
            texts[path] = _text(addition)
            continue
        try:
            old = path.read_text(encoding="utf-8")
            held = json.loads(old)
        except ValueError as exc:
            conflicts.append(f"{path} is not JSON ({exc})")
            continue
        clashes: list[str] = []
        merged = _merged(held, addition, "", clashes)
        conflicts += [f"{path}: {clash}" for clash in clashes]
        if merged != held:
            texts[path] = _text(merged)
            diff = difflib.unified_diff(
                old.splitlines(), texts[path].splitlines(), str(path), str(path), n=2, lineterm=""
            )
            shown.append("\n".join(diff))
    return texts, "\n".join(shown), conflicts
