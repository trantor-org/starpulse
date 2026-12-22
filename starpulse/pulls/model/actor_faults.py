"""The machine a task actor's failure is drawn on: `machines/task-actor.yaml`, which says why, as the session machine is."""

from starpulse.machine_engine.adapters.machine_loader import load_machine, packaged, read_document
from starpulse.machine_engine.model.snapshot import describe

_PATH = packaged("task-actor")
#: The table as a machine document, served beside the declared machines.
DOCUMENT = read_document(_PATH)
MACHINE = DOCUMENT["name"]
#: The table as the page draws it, keyed by name like a board adapter's machines.
ACTOR_MACHINES = {MACHINE: describe(load_machine(_PATH).machine)}
