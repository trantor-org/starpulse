"""What the server asks of the accounts sessions run on: each one's state, and the route to a session's machine."""

from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import Engine

from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.event_log.wakes.wake import StopEvent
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

    def meters(self, name: str) -> dict[str, str]:
        """Each usage meter of the accounts named `name`, to its account's harness; empty for no such account."""
        ...

    def follow(self, changed: Callable[[], None], stop: StopEvent) -> None:
        """Call `changed` once now and each time an account goes down or comes back, until `stop`."""
        ...

    def reconnect(self, name: str) -> dict[str, Any] | None:
        """Try the route of the account `name` now and return its record; None for no such account."""
        ...


class SessionRoutes(Protocol):
    """The adapter that reaches each session's machine."""

    def running(self, engine: Engine, session: str) -> bool | None:
        """Whether `session` still runs, as its adapter says; None for one opened through none."""
        ...

    def reaching(
        self, engine: Engine, accounts: Sequence[Account], session: str, config_dir: str | None
    ) -> tuple[Account, Multiplexer]:
        """The account of `session` and its adapter, told by its row, else by the settings folder it runs under;
        `MultiplexerError` when neither tells it or it names no adapter."""
        ...

    def hand_line(self, folder: Path, session: str, socket: str, token: str, queue: Callable[[str, str], bool]) -> bool:
        """Write the first line `folder` holds for `session` into the inbox it registered, else give it to `queue`; True
        when one was written."""
        ...

    def machine_of(
        self,
        engine: Engine,
        session: str,
        accounts: Sequence[Account],
        config_dir: str | None = None,
        harness: str | Collection[str] = CLAUDE_CODE,
    ) -> tuple[Account, Multiplexer] | None:
        """The account of `harness`, or of one of them, that `session` runs on and its adapter, told as `reaching` tells them, however the
        session was opened; None when it tells none."""
        ...
