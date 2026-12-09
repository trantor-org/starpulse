"""The machine a task actor's failure is drawn on: one state, left by `ACTOR_FAULT_UNMOVED` for itself.

The Recent feed draws the Board's moves from the tasks' lanes, so a failure that moved no task has nowhere there to
land. The actor publishes it on this machine keyed by the task, with the failure as `data.reason`, and the feed draws
each step. It is declared here, never as a machine file, as the session machine is.
"""

from pathlib import Path

from starpulse.event_log.events import ACTOR_FAULT_UNMOVED
from starpulse.machine_engine.model.machine_definition import compile_document
from starpulse.machine_engine.model.snapshot import describe

MACHINE = "task-actor"
_TABLE = {
    "name": MACHINE,
    "states": {"faulted": {"initial": True}},
    "events": {ACTOR_FAULT_UNMOVED: [{"from": "faulted", "to": "faulted"}]},
}
#: The table as a machine document, served beside the declared machines.
DOCUMENT = {**_TABLE, "type": "machine"}
#: The table as the page draws it, keyed by name like a board adapter's machines.
ACTOR_MACHINES = {MACHINE: describe(compile_document(_TABLE, Path("task-actor-events")).machine)}
