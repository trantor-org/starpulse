"""The harness config `PUT /api/harnesses` keeps in `harness_config`, over the one the config file declares."""

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from starpulse.contracts.settings import HarnessConfig
from starpulse.harness.model.harnesses import HarnessError, Harnesses, parse_harnesses

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.event_log import EventLog

logger = logging.getLogger(__name__)


class CannotStart(HarnessError):
    """The harness the scheduler would be left on, `chosen`, starts no session."""

    def __init__(self, chosen: str) -> None:
        super().__init__(f"the selected harness must be one that can start sessions, not {chosen!r}")
        self.chosen = chosen


class HarnessSettings:
    """The kept harness config, or the declared one while none is kept or the kept one no longer parses."""

    def __init__(self, log: EventLog, declared: Harnesses) -> None:
        self._log = log
        self.declared = declared

    def read(self) -> Harnesses:
        try:
            return self.current()
        except Exception as exc:  # fail closed: a reader sees the declared config while the store is unreadable
            logger.warning("harness settings: reading the kept config failed: %s", exc)
            return self.declared

    def can_start(self, name: str) -> bool:
        """Whether the kept config says a session can start on the harness `name`."""
        return self.read().can_start(name)

    def current(self) -> Harnesses:
        """The kept config, or the declared one while none is kept; raises when the store cannot be read, so a write
        never builds on the declared config over a kept one it failed to read."""
        kept = self._log.harness_config()
        if not kept:
            return self.declared
        raw = {
            "tiers": list(kept[0].tiers),
            "harnesses": {
                row.harness.value: {
                    "label": row.label,
                    "sessions": row.sessions,
                    "reason": row.reason,
                    "tiers": {name: tier.model_dump(exclude_none=True) for name, tier in row.tiers.items()},
                }
                for row in kept
            },
        }
        try:
            return parse_harnesses(raw)
        except HarnessError as exc:
            logger.warning("harness settings: the kept config is invalid: %s", exc)
            return self.declared

    def patch(
        self,
        tiers: list[str] | None,
        harnesses: list[dict[str, Any]],
        selected: str | None,
        stands: Callable[[], str] | None,
    ) -> None:
        """Keep the config in force with `tiers` and each of `harnesses` in place of its own. With `stands`, which
        answers the harness the scheduler is left on, that harness must start sessions; `selected` names a new one. A
        refusal raises a `ValueError` and keeps nothing: where this process writes the store itself, `HarnessError` or
        `CannotStart`."""

        def rows() -> list[HarnessConfig]:
            kept = self.current().as_toml()
            if tiers is not None:
                kept["tiers"] = tiers
            for harness in harnesses:
                body = dict(harness)
                kept["harnesses"][body.pop("name")] = body
            left = parse_harnesses(kept)
            if stands is not None and not left.can_start(chosen := stands()):
                raise CannotStart(chosen)
            body = left.as_toml()["harnesses"]
            return [HarnessConfig.model_validate({"harness": name, **spec}) for name, spec in body.items()]

        self._log.patch_harness_config(
            rows,
            tiers=tiers,
            harnesses=harnesses,
            selected=selected,
            judge_selected=stands is not None,
            declared=self.declared.as_toml(),
        )
