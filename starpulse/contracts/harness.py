"""The harnesses StarPulse dispatches sessions on or reads telemetry from, and the id of one of their sessions."""

import uuid
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator


class Harness(StrEnum):
    """A harness arrives with its adapter in a release, so its name is one of these and no other."""

    CLAUDE_CODE = "claude-code"
    CURSOR = "cursor"


def _canonical_uuid(value: str) -> str:
    return str(uuid.UUID(value))


#: A harness session's id: a UUID, kept as its lowercase hyphenated text; anything else is refused.
SessionId = Annotated[str, AfterValidator(_canonical_uuid)]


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
