"""The write rules of the rows several contexts share."""

BUILTIN_PACKS: list[str]
"""The color packs the page builds in."""

def preference_faults(row: str) -> str:
    """The faults of the whole preference row `row` (JSON), as a JSON list; empty when it may be kept."""
