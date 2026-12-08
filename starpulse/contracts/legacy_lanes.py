"""The lane names Trantor's Board spells, which the stored history and the packages outside the board, event log,
machine engine and flow metrics still read; those four find a state through its machine's roles."""

#: The lane an archived task enters.
ARCHIVED = "archived"
#: The lane a swept task enters where the Board has it.
COMPLETED = "completed"
#: The Board's working and waiting lanes, and the phase of the working lane's machine that reads as the waiting lane.
WORKING = "in_progress"
WAITING = "waiting"
PARKED_PHASE = "parked"
#: The lanes the stored history was written under, which a migration step of that history reads by their spelling.
DONE = "done"
NEEDS_ATTENTION = "needs_attention"


def spelled(status: object) -> str:
    """The lane a stored status spelled, as the history wrote it: in any case, its words joined by underscores."""
    return str(status or "").strip().casefold().replace(" ", "_")
