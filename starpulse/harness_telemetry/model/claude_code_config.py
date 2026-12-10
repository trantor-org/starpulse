"""The `claude_code` adapter's settings: the Claude Code adapter `starpulse serve` runs, and where it listens.

They are the `settings` of its `adapter_config` row (`PUT /api/admin/adapters/claude_code`). With the row enabled, the
`contexts` child receives Claude Code's OpenTelemetry log export on `host:port` and appends the events it maps to the
event log; without one no adapter runs. Every key is optional.

- `host`: the address to bind (default `127.0.0.1`; a container that exports to the host needs a wider one).
- `port`: the port to bind (default 4318, the OTLP/HTTP port).
- `key`, `branch`, `key_format`: how a transcript read finds a task a session names (default the board's own:
  `<prefix>-<n>` from a `<prefix>-<n>` branch, `prefix` being its `task_prefix`); the receiver takes a session's task
  from the session map instead.
- `redactor`: `MODULE:FUNCTION`, the filter a shell command's text passes through before it is stored; without one only
  the command's hash is kept.
"""

import re
from dataclasses import dataclass

from starpulse.contracts.task_keys import TaskKeys

__all__ = ["ClaudeCode", "ClaudeCodeError", "parse_claude_code"]

_KEYS = {"host", "port", "key", "branch", "key_format", "redactor"}


class ClaudeCodeError(ValueError):
    """The table cannot be read; the message names the key to fix."""


@dataclass(frozen=True)
class ClaudeCode:
    host: str = "127.0.0.1"
    port: int = 4318
    key: str | None = None
    """A whole task key; the board's when unset."""
    branch: str | None = None
    """Group 1 names the key; the board's when unset."""
    key_format: str | None = None
    """Wraps the branch's group 1 into the key; the board's when unset."""
    redactor: str | None = None

    def keys(self, board: TaskKeys) -> TaskKeys:
        """The task keys this table names, each part it leaves unset taken from the `board`'s."""
        return TaskKeys(
            key=re.compile(self.key) if self.key else board.key,
            branch=re.compile(self.branch) if self.branch else board.branch,
            key_format=self.key_format or board.key_format,
            prefix=board.prefix if not (self.key or self.branch or self.key_format) else "",
        )


def _text(raw: dict[str, object], key: str, default: str | None) -> str | None:
    value = raw.get(key, default)
    if value is not default and (not isinstance(value, str) or not value):
        raise ClaudeCodeError(f"claude_code: {key} must be a non-empty string")
    return value  # type: ignore[return-value]


def parse_claude_code(raw: object) -> ClaudeCode | None:
    """The `claude_code` settings, or `None` for none; each refusal names the key to fix."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ClaudeCodeError("claude_code settings must be an object")
    if unknown := sorted(raw.keys() - _KEYS):
        raise ClaudeCodeError(f"claude_code: unknown key(s) {', '.join(unknown)}; known: {', '.join(sorted(_KEYS))}")
    defaults = ClaudeCode()
    port = raw.get("port", defaults.port)
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise ClaudeCodeError("claude_code: port must be a whole number from 1 to 65535")
    table = ClaudeCode(
        host=str(_text(raw, "host", defaults.host)),
        port=port,
        key=_text(raw, "key", None),
        branch=_text(raw, "branch", None),
        key_format=_text(raw, "key_format", None),
        redactor=_text(raw, "redactor", None),
    )
    for name in ("key", "branch"):
        try:
            re.compile(getattr(table, name) or "")
        except re.error as exc:
            raise ClaudeCodeError(f"claude_code: {name} is not a regular expression ({exc})") from exc
    return table
