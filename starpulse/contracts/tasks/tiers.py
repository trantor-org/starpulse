"""The tiers a Board task takes. It imports no model library, so a board load reads them without `pydantic`;
`starpulse.contracts.events.adapter_records` re-exports them beside `BoardTask`."""

from typing import Literal, get_args

from starpulse.contracts.values.task_values import TierName

#: A task's tier, highest first: how soon the scheduler admits it among Ready tasks. A task derives it (`derived_tier`).
Tier = Literal[TierName.REGRESSION, TierName.BUG, TierName.STANDARD, TierName.DECIDE]
TIERS: tuple[str, ...] = get_args(Tier)
#: The one tier a task stores: the override that puts it first. Any other value a writer sends is refused.
Override = Literal[TierName.REGRESSION]
OVERRIDE: Override = TierName.REGRESSION
#: The tier of a task that derives none.
DEFAULT_TIER: Tier = TierName.STANDARD
#: The tiers that take only the room every other tier leaves, and rank after them whatever their position.
LEFTOVER_TIERS: frozenset[str] = frozenset({TierName.DECIDE})


def derived_tier(stored: str | None, task_type: str, kind: object) -> Tier:
    """A task's tier, first match winning: the stored `regression` override, `type: bug`, the `decide` kind, else
    `DEFAULT_TIER`; any other stored value is no override (ADR "The Autopilot Admits Ready Tasks by Their Tier Field",
    decision 5)."""
    if stored == OVERRIDE:
        return OVERRIDE
    if task_type.strip().lower() == "bug":
        return TierName.BUG
    return TierName.DECIDE if kind == "decide" else DEFAULT_TIER
