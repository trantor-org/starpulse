"""The `claude_code` adapter's settings: the Claude Code adapter `starpulse serve` runs.

They are the `settings` of its `adapter_config` row (`PATCH /api/v1/admin/adapters/claude_code`). With the row enabled, the
shared intake receiver takes Claude Code's OpenTelemetry log export and hooks and appends the events they map to the event
log; without one no adapter runs. Every key is optional.

- `host`: the address the intake receiver binds when no `github` adapter is enabled to name it (default `127.0.0.1`; a
  container that exports to the host needs a wider one).
- `port`: deprecated and ignored: the receiver's port is the `github` adapter's, else OTLP's own (`OTLP_PORT`).
- `key`, `branch`, `key_format`: how a transcript read finds a task a session names (default the board's own:
  `<prefix>-<n>` from a `<prefix>-<n>` branch, `prefix` being its `task_prefix`); the receiver takes a session's task
  from the session map instead.
- `redactor`: `MODULE:FUNCTION`, the filter a shell command's text passes through before it is stored; without one only
  the command's hash is kept.
"""

import re
from dataclasses import dataclass
from typing import Any

from starpulse.contracts.tasks.task_keys import TaskKeys

__all__ = ["OTLP_PORT", "ClaudeCode", "ClaudeCodeError", "check_patterns", "claude_code_of"]

#: The OTLP/HTTP port, where the receiver listens for `claude_code` alone.
OTLP_PORT = 4318


class ClaudeCodeError(ValueError):
    """A pattern of the settings cannot be read; the message names the key to fix."""


@dataclass(frozen=True)
class ClaudeCode:
    host: str = "127.0.0.1"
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


def claude_code_of(raw: Any) -> ClaudeCode:
    """The settings `raw` holds, which the intake rules accepted (`starpulse.intake.declaration.catalog.parse_claude_code`)."""
    return ClaudeCode(
        host=raw.get("host", ClaudeCode.host),
        key=raw.get("key"),
        branch=raw.get("branch"),
        key_format=raw.get("key_format"),
        redactor=raw.get("redactor"),
    )


def check_patterns(raw: dict[str, object]) -> None:
    """Raise for a `key` or `branch` Python's `re`, which reads them, cannot compile."""
    for name in ("key", "branch"):
        if isinstance(pattern := raw.get(name), str):
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ClaudeCodeError(f"claude_code: {name} is not a regular expression ({exc})") from exc
