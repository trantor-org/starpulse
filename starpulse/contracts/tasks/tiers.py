"""The tiers a Board task takes. It imports no model library, so a board load reads them without `pydantic`;
`starpulse.contracts.events.adapter_records` re-exports them beside `BoardTask`."""

from collections.abc import Collection
from typing import Literal, get_args

from starpulse.contracts.values.task_values import TierName

#: A task's tier, highest first: how soon the scheduler admits it among Ready tasks. A task derives it (`derived_tier`).
Tier = Literal[TierName.REGRESSION, TierName.BUG, TierName.STANDARD, TierName.DECIDE]
TIERS: tuple[str, ...] = get_args(Tier)
#: The one tier a writer sends, which sets the label of the same name; any other value is refused. The label alone decides it.
Override = Literal[TierName.REGRESSION]
OVERRIDE: Override = TierName.REGRESSION
#: The tier of a task that derives none.
DEFAULT_TIER: Tier = TierName.STANDARD
#: The tiers that take only the room every other tier leaves, and rank after them whatever their position.
LEFTOVER_TIERS: frozenset[str] = frozenset({TierName.DECIDE})


def derived_tier(labels: Collection[str], task_type: str, kind: object) -> Tier:
    """A task's tier, first match winning: the `regression` label, `type: bug`, the `decide` kind, else `DEFAULT_TIER`
    (ADR "The Autopilot Admits Ready Tasks by Their Tier Field", decision 5)."""
    if OVERRIDE in labels:
        return OVERRIDE
    if task_type.strip().lower() == "bug":
        return TierName.BUG
    return TierName.DECIDE if kind == "decide" else DEFAULT_TIER
