"""The harnesses StarPulse dispatches sessions on or reads telemetry from, and the id of one of their sessions."""

import uuid
from typing import Annotated

from pydantic import AfterValidator, StringConstraints, TypeAdapter

from starpulse.contracts.values.store_values import Harness

__all__ = [
    "ADAPTERS",
    "ANSWER_WITHIN_S",
    "Harness",
    "ROOM_ALERTED",
    "HarnessName",
    "HolderId",
    "SessionId",
    "checked_session_ref",
    "holder_id",
    "session_ref",
]

#: The adapters that ship, each a `module:class` taking the environment and the transcripts directory. A session is
#: stored only under a harness named here: the database holds no list of its own.
ADAPTERS: dict[str, str] = {
    Harness.CLAUDE_CODE: "starpulse.sessions.adapters.outbound.claude_code.sessions:ClaudeCodeSessions",
    Harness.CURSOR: "starpulse.sessions.adapters.outbound.cursor_agent.sessions:CursorAgentSessions",
    Harness.GROK: "starpulse.sessions.adapters.outbound.grok_build.sessions:GrokBuildSessions",
}

#: The adapter whose accounts `account_room_alert` speaks for: its firing holds only that harness's starts.
ROOM_ALERTED = Harness.CLAUDE_CODE

#: Seconds each harness's caller is left waiting on a command step before it is answered `pending`.
ANSWER_WITHIN_S: dict[str, float] = {
    # Claude Code aborts a tool call that sends nothing for 300 s
    Harness.CLAUDE_CODE: 240.0,
    # cursor-agent 2026.12.29 drops a tool call 60 s after sending it, and progress messages do not extend that
    Harness.CURSOR: 45.0,
    # Grok Build 2.0.31 finished a 75 s tool call; a longer one is untried
    Harness.GROK: 60.0,
}


def _adapted(name: str) -> str:
    if name not in ADAPTERS:
        raise ValueError(f"the harness {name!r} has no adapter")
    return name


#: A stored row's harness: one with an adapter. No `Enum`, as no table lists the harnesses.
HarnessName = Annotated[str, AfterValidator(_adapted)]


def _canonical_uuid(value: str) -> str:
    return str(uuid.UUID(value))


#: A harness session's id: a UUID, kept as its lowercase hyphenated text; anything else is refused.
SessionId = Annotated[str, AfterValidator(_canonical_uuid)]
#: A claude.ai session link, which older tasks name their holder by.
_ClaudeLink = Annotated[str, StringConstraints(pattern=r"^https://claude\.ai/code/(session|cse)_\w+$")]
#: The id a session held a task under: its UUID, or another form as one becomes an option, added to this union.
HolderId = SessionId | _ClaudeLink
_HOLDER: TypeAdapter[str] = TypeAdapter(HolderId)


def holder_id(name: str | None) -> str | None:
    """`name` as a `HolderId`, else None: no holder, or a name that is no session's id, as a `tmux:` terminal's."""
    if not name:  # a refusal builds a `ValidationError`, which costs more than the check, and most links replace none
        return None
    try:
        return _HOLDER.validate_python(name)
    except ValueError:
        return None


def session_ref(harness: str, session: str) -> str:
    """The link ref of a harness session, `session:<harness>:<uuid>`; a ValueError when either part is not valid."""
    try:
        name = Harness(harness).value
    except ValueError:
        raise ValueError(f"{harness!r} is not one of {', '.join(Harness)}") from None
    return f"session:{name}:{_canonical_uuid(session)}"


def checked_session_ref(ref: str) -> str:
    """`ref`, a `session:` ref, in its canonical form; a ValueError when its harness or session is not valid."""
    _, harness, session = ref.split(":", 2)
    return session_ref(harness, session)
