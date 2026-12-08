"""The one port the event log publishes through, and what a stream answers about a consumer."""

from collections.abc import Sequence
from typing import NamedTuple, Protocol

#: The subject an event of `stream` is published on.
SUBJECT_PREFIX = "events."


def subject_of(stream: str) -> str:
    return f"{SUBJECT_PREFIX}{stream}"


class Unavailable(Exception):
    """The server or the stream did not take the message; the entry is not lost, the sender retries it."""


class Rejected(Exception):
    """The stream refuses this message for good, such as a body over its size limit: publishing it again cannot succeed."""


class Lag(NamedTuple):
    """A consumer's backlog: how many messages it has not acked and how long the oldest has waited, in seconds."""

    pending: int
    oldest_age: float


class Stream(Protocol):
    def publish(self, subject: str, body: bytes, msg_id: str) -> None:
        """Publish `body` and return once the stream acked it; `msg_id` makes a republish a no-op. Raises `Unavailable`, or `Rejected` for a message it will never take."""
        ...

    def lag(self, consumer: str) -> Lag: ...

    def consumers(self) -> Sequence[str]: ...
