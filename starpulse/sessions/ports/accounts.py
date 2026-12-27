"""What the server asks of the accounts sessions run on: each one's state, and the route a session was opened through."""

from collections.abc import Sequence
from typing import Any, Protocol

from sqlalchemy import Engine

from starpulse.sessions.ports.harness import Account
from starpulse.sessions.ports.multiplexer import Multiplexer


class AccountDirectory(Protocol):
    """The accounts in settings, as `/api/v1/accounts` answers them."""

    def records(self) -> list[dict[str, Any]]:
        """Each account with its state."""
        ...

    def names(self) -> list[str]:
        """Each account's name."""
        ...

    def reconnect(self, name: str) -> dict[str, Any] | None:
        """Try the route of the account `name` now and return its record; None for no such account."""
        ...


class SessionRoutes(Protocol):
    """The adapter each session was opened through."""

    def route_of(self, engine: Engine, session: str) -> Multiplexer | None:
        """The adapter `session`'s commands run through; None for one opened through none."""
        ...

    def address_of(self, engine: Engine, session: str, accounts: Sequence[Account]) -> str:
        """StarPulse's address as the machine of `session`'s account reaches it; "" when that account names none."""
        ...
