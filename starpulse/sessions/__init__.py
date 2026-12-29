"""What an agent session did, where it is reached and what its transcript holds.

`activities` is the classification every tool signal StarPulse stores carries
(`starpulse.harness.model.activity`): one tool call lifted to labels with no arguments, so the same work recurs
across sessions. A non-shell tool is its bare name, `TOOL_OTHER` when its name is not one; each statement of a shell
call (a tool in `SHELLS`) is its leading command, such as `bin/<script>`, `make <target>`, `git <subcommand>`,
`gh <group> <verb>` or `ssh <host>`, with `SHELL_READ` and `SHELL_SEARCH` for a file read or a search and `SHELL_OTHER`
for a command that is not a name.

A session's hook and the agent tools run in processes `runtime` does not compose, so what they need is offered here: the
`Registry` of session inboxes, a line posted to one, and a transcript's records.

The names resolve on first read, so importing a `starpulse.sessions` submodule runs nothing here.
"""

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starpulse.harness.model.activity import (
        SHELL_OTHER,
        SHELL_READ,
        SHELL_SEARCH,
        SHELLS,
        TOOL_OTHER,
        activities,
    )
    from starpulse.sessions.adapters.outbound.claude_code_notify import attested, post_inbox
    from starpulse.sessions.adapters.outbound.registry import Registry, directory
    from starpulse.sessions.adapters.outbound.transcript_records import (
        records_by_task,
        session_records,
        session_records_through,
    )

_ACTIVITY = "starpulse.harness.model.activity"
_NOTIFY = "starpulse.sessions.adapters.outbound.claude_code_notify"
_REGISTRY = "starpulse.sessions.adapters.outbound.registry"
_TRANSCRIPTS = "starpulse.sessions.adapters.outbound.transcript_records"

#: Each name and the module that defines it.
_EXPORTS = {
    "SHELLS": _ACTIVITY,
    "SHELL_OTHER": _ACTIVITY,
    "SHELL_READ": _ACTIVITY,
    "SHELL_SEARCH": _ACTIVITY,
    "TOOL_OTHER": _ACTIVITY,
    "activities": _ACTIVITY,
    "attested": _NOTIFY,
    "post_inbox": _NOTIFY,
    "Registry": _REGISTRY,
    "directory": _REGISTRY,
    "records_by_task": _TRANSCRIPTS,
    "session_records": _TRANSCRIPTS,
    "session_records_through": _TRANSCRIPTS,
}

__all__ = [
    "SHELLS",
    "SHELL_OTHER",
    "SHELL_READ",
    "SHELL_SEARCH",
    "TOOL_OTHER",
    "Registry",
    "activities",
    "attested",
    "directory",
    "post_inbox",
    "records_by_task",
    "session_records",
    "session_records_through",
]


def __getattr__(name: str) -> object:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(_EXPORTS[name]), name)
