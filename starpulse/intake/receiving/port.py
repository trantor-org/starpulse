"""The adapter port: what a webhook-style adapter declares and implements, and what the core hands it."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple, Protocol

from sqlalchemy import Engine, Table

from starpulse.intake.declaration import Kept

__all__ = ["Adapter", "Admits", "Delivery", "Event", "Halted", "PermanentError", "Refusal", "RetryPolicy"]


@dataclass(frozen=True)
class Delivery:
    """A verified POST: its provider's id (the stream drops a republish of it), its event type (the last token of
    `intake.<adapter>.<type>`) and the CloudEvents subject it concerns, such as a repository."""

    id: str
    type: str
    subject: str = ""


@dataclass(frozen=True)
class Refusal:
    """A POST answered without publishing: its HTTP status and its counter verdict."""

    status: int
    verdict: str


@dataclass(frozen=True)
class RetryPolicy:
    """How a consumer's failed apply is retried: `attempts` deliveries in all, `delay_s` apart, then a dead letter."""

    attempts: int = 5
    delay_s: float = 30.0


class Event(NamedTuple):
    """What a consumer's `apply` is given: the CloudEvent's attributes and the payload as it was posted (JSON parsed,
    anything else as bytes), and which delivery of it this is (`attempt`, the last one being `RetryPolicy.attempts`)."""

    id: str
    type: str
    subject: str
    data: Any
    attempt: int = 1


class Halted(Exception):
    """Raised by `apply` when its process is stopping: the message goes back to the stream for the next consumer at once."""


class PermanentError(Exception):
    """Raised by `apply` for an event no retry can apply: it is dead-lettered at once."""


class Admits(Protocol):
    """What the receiver reads of an adapter to take a POST: all a process that only publishes implements."""

    @property
    def name(self) -> str: ...

    @property
    def keeps(self) -> Mapping[str, Kept]:
        """Each event type the adapter accepts to the payload paths it keeps, each naming the reader that needs it
        (`declaration.project`). The receiver refuses a type not named here and publishes nothing but these paths, so
        no stored field is one the adapter did not declare; every type a consumer reads is named here."""
        ...

    def verify(self, header: Callable[[str], str | None], body: bytes) -> Delivery | Refusal:
        """The `Delivery` of a POST whose signature holds, else the `Refusal`. Nothing is parsed before the signature matches."""
        ...


class Adapter(Admits, Protocol):
    """A webhook-style adapter, served at `/ingest/<name>`.

    The adapter owns its signature check, its provider-shaped `tables` (models, migrated with the store), the `keys`
    its rows upsert on (table name to key columns), its fetch-and-map in `apply`, and its `retry` policy. The core owns
    everything between: it publishes a verified delivery as a CloudEvent, delivers it to each consumer once per
    attempt, and acks it once `apply` returns, so an adapter commits its write before returning.
    """

    @property
    def consumers(self) -> Mapping[str, Sequence[str]]:
        """Durable consumer name to the event types it reads; each exists before the route accepts a POST."""
        ...

    @property
    def tables(self) -> Sequence[Table]: ...

    @property
    def keys(self) -> Mapping[str, Sequence[str]]: ...

    @property
    def retry(self) -> RetryPolicy: ...

    def apply(self, consumer: str, event: Event, store: Engine) -> None:
        """Write what `consumer` takes from `event`, committing before it returns. An exception is retried by `retry`; `PermanentError` is not."""
        ...
