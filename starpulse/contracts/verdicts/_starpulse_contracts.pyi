"""The write rules of the rows several contexts share."""

BUILTIN_PACKS: list[str]
"""The color packs the page builds in."""

STATE_ONLY: list[str]
"""The machines that keep no history."""

RUN_TRAIL: list[str]
"""The run-keyed machines whose events are all kept."""

def preference_faults(row: str) -> str:
    """The faults of the whole preference row `row` (JSON), as a JSON list; empty when it may be kept."""
