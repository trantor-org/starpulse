"""The one port the event log publishes through, and what a stream answers about a consumer."""

from collections.abc import Callable, Sequence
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


class Received(NamedTuple):
    """A message a consumer was given: its body, the call that acks it once the reader's write committed, and its
    sequence in the stream, the entry's position."""

    body: bytes
    ack: Callable[[], None]
    sequence: int


class Inbox(Protocol):
    """One reader's subscription to a consumer of the stream."""

    def get(self, wait: bool = True) -> Received | None:
        """The next message in stream order. With `wait`, blocks until one arrives and returns None once the inbox is
        closed; without, returns None when nothing has arrived."""
        ...

    def close(self) -> None:
        """End the subscription: a blocked `get` returns None, and a live consumer is gone."""
        ...


class Stream(Protocol):
    def publish(self, subject: str, body: bytes, msg_id: str) -> bool:
        """Publish `body` and return once the stream acked it; `msg_id` makes a republish a no-op, answered False. Raises
        `Unavailable`, or `Rejected` for a message it will never take."""
        ...

    def publish_all(self, messages: Sequence[tuple[str, bytes, str]], acked: Callable[[int, bool], None]) -> None:
        """`publish` each `(subject, body, msg_id)`, sent in order without waiting for the acks between them. Calls
        `acked(index, what publish answers)` as each ack arrives, and raises for the first failed once all have ended."""
        ...

    def subscribe(self, consumer: str, filters: Sequence[str], *, live: bool = False) -> Inbox:
        """Read `filters` as `consumer`. A durable consumer (the default) was declared with the stream, keeps its place
        across subscriptions and delivers again what it did not ack; a `live` one starts at the newest message and is gone with its inbox."""
        ...

    def signal(self, topic: str) -> None:
        """Tell every `listen` on `topic`, in any process of the board, without storing anything: a listener not yet
        listening, or a server that is down, loses it. Never waits on the server; a send that fails is logged."""
        ...

    def listen(self, topic: str, callback: Callable[[], None]) -> None:
        """Call `callback` on a thread of the stream's for each `signal` of `topic`, until the process ends. Raises
        `Unavailable` when the server does not answer."""
        ...

    def lag(self, consumer: str) -> Lag: ...

    def consumers(self) -> Sequence[str]: ...
