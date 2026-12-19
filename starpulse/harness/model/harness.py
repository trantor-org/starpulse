"""The shared session events: one agent session's start, the skills and tools it uses, and its stop.

The machine is `machines/harness.yaml`, a file the Python engine and the store's writer both read.
"""

from pathlib import Path

from starpulse.machine_engine.adapters.machine_loader import load_machine, read_document
from starpulse.machine_engine.model.snapshot import describe

_PATH = Path(__file__).parents[2] / "machines" / "harness.yaml"
#: The session table as a machine document, served beside the declared machines.
DOCUMENT = read_document(_PATH)
SESSION_EVENTS = tuple(DOCUMENT["events"])
#: The events that put a session to work: those the table moves to `active`.
WOKE = frozenset(event for event, rules in DOCUMENT["events"].items() if any(rule["to"] == "active" for rule in rules))
HARNESS = load_machine(_PATH)
#: The session table as the page draws it, keyed by name like a board adapter's machines.
SESSION_MACHINES = {HARNESS.name: describe(HARNESS.machine)}


def ended_id(session: str, process: int | str) -> str:
    """The event id of a session's end: a clean exit and a watched process that name the same pid land once."""
    return f"session-ended:{session}:{process}"
