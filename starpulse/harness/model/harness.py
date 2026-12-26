"""The shared session events: one agent session's start, the skills and tools it uses, and its stop.

The machine is `harness/harness.yaml`, a file the Python engine and the store's writer both read.
"""

from starpulse.machine_engine.adapters.machine_files import load_machine, packaged, read_document
from starpulse.machine_engine.model.snapshot import describe

_PATH = packaged("harness")
#: The session table as a machine document, served beside the declared machines.
DOCUMENT = read_document(_PATH)
_LAUNCH_PATH = packaged("launch")
#: Each with the launch's own facts, which a session hears as it does a session event: only when it asks by name.
SESSION_EVENTS = (*DOCUMENT["events"], *read_document(_LAUNCH_PATH)["events"])
#: The events that put a session to work: those the table moves to `active`.
WOKE = frozenset(event for event, rules in DOCUMENT["events"].items() if any(rule["to"] == "active" for rule in rules))
HARNESS = load_machine(_PATH)
#: The facts of a task's launch.
LAUNCH = load_machine(_LAUNCH_PATH)
#: The session table and the launch's as the page draws them, keyed by name like a board adapter's machines.
SESSION_MACHINES = {machine.name: describe(machine.machine) for machine in (HARNESS, LAUNCH)}


def ended_id(session: str, process: int | str) -> str:
    """The event id of a session's end: a clean exit and a watched process that name the same pid land once."""
    return f"session-ended:{session}:{process}"
