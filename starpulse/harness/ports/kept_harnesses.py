"""The harness config kept over the declared one."""

from collections.abc import Callable
from typing import Any, Protocol

from starpulse.harness.model.harnesses import Harnesses


class KeptHarnesses(Protocol):
    @property
    def declared(self) -> Harnesses:
        """The config the kept one stands over."""
        ...

    def ids(self) -> dict[str, str]:
        """The id of each harness's row, by its name."""
        ...

    def can_start(self, name: str) -> bool:
        """Whether the kept config says a session can start on the harness `name`."""
        ...

    def read(self) -> Harnesses:
        """The kept config, or the declared one while none is kept or the store cannot be read."""
        ...

    def current(self) -> Harnesses:
        """The kept config, or the declared one while none is kept; raises when the store cannot be read."""
        ...

    def patch(
        self,
        tiers: list[str] | None,
        harnesses: list[dict[str, Any]],
        selected: str | None,
        stands: Callable[[], str] | None,
    ) -> None:
        """Keep the config in force with `tiers` and each of `harnesses` in place of its own; a refusal raises a
        `ValueError` and keeps nothing."""
        ...
