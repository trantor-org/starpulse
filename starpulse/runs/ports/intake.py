"""The intake of a producer's run events."""

from typing import Any, Protocol


class EventIntake(Protocol):
    def owner(self, authorization: str | None) -> str | None:
        """The producer the bearer token belongs to, or None."""
        ...

    def write(self, name: str, sent: list[Any]) -> tuple[int, dict[str, Any]]:
        """Append every event of `sent` as producer `name`, or refuse and append none: `(status, JSON body)`."""
        ...
