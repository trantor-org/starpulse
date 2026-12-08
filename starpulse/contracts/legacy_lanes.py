"""The lane names Trantor's Board spells, which the stored history still reads; engine code finds a state through its
machine's roles, and `ci/lane_reads.py` fails on a read of a name here."""

#: The lane an archived task enters.
ARCHIVED = "archived"
#: The lane a swept task enters where the Board has it.
COMPLETED = "completed"
#: The phase of the working lane's machine that reads as the waiting lane, which no role finds.
PARKED_PHASE = "parked"
#: The lanes the stored history was written under, which a migration step of that history reads by their spelling.
DONE = "done"
NEEDS_ATTENTION = "needs_attention"


def spelled(status: object) -> str:
    """The lane a stored status spelled, as the history wrote it: in any case, its words joined by underscores."""
    return str(status or "").strip().casefold().replace(" ", "_")
