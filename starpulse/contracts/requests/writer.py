"""Who makes the write in hand, which a record's `created_by` and `updated_by` take."""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final

__all__ = [
    "CLOUD",
    "CLOUD_TOKEN_ENV",
    "CLOUD_TOKEN_HEADER",
    "HEADER",
    "agent_writer",
    "harness_of",
    "name_writer",
    "writer",
    "writer_name",
    "writing_as",
]

#: The request header a client names itself in: `operator`, or `<harness>:<session>`.
HEADER = "X-StarPulse-Writer"
#: The harness of a Claude cloud session, which names no session, so it alone is its writer.
CLOUD: Final = "claude-cloud"
#: The environment variable holding the token of the remote endpoint cloud sessions reach.
CLOUD_TOKEN_ENV: Final = "STARPULSE_REMOTE_MCP_TOKEN"
#: The request header the remote listener sends that token in, by which the Page API's `/mcp` knows its forward.
CLOUD_TOKEN_HEADER: Final = "X-StarPulse-Cloud-Token"
_REQUEST: ContextVar[str] = ContextVar("request_writer", default="")
_WRITER: ContextVar[str] = ContextVar("writer", default="")
_AGENT: ContextVar[str | None] = ContextVar("agent_writer", default=None)


def writer_name(session: str, harness: str) -> str:
    """`<harness>:<session>`, the session alone when no harness is named, and "" with no session, but for `CLOUD`."""
    if not session:
        return CLOUD if harness == CLOUD else ""
    return f"{harness}:{session}" if harness else session


def harness_of(name: str) -> str:
    """The harness the writer `name` names, "" for one that names none: the reverse of `writer_name`."""
    harness, named, _ = name.partition(":")
    return harness if named or harness == CLOUD else ""


@contextmanager
def writing_as(name: str, *, agent: str | None = None) -> Generator[None]:
    """Name `name` as who makes the writes inside. `agent` is what the request's key names: None for a request with no
    key, else its `<harness>:<session>`."""
    asked, token, keyed = _REQUEST.set(name), _WRITER.set(name), _AGENT.set(agent)
    try:
        yield
    finally:
        _REQUEST.reset(asked)
        _WRITER.reset(token)
        _AGENT.reset(keyed)


def agent_writer() -> str | None:
    """What `writing_as` was given as the request's `agent`."""
    return _AGENT.get()


def name_writer(name: str) -> None:
    """Name the writer of the write in hand as its body does, or the request's own again when it names none ("").
    Nothing outside a request, where no scope would drop the name."""
    if asked := _REQUEST.get():
        _WRITER.set(name or asked)


def writer() -> str:
    """Who `writing_as` names, "" for a write no request makes."""
    return _WRITER.get()
