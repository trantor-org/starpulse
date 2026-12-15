"""The milestone machine StarPulse ships: `machines/milestone.yaml`, whose moves a policy binding can name.

A milestone's move names no task: its run is the milestone's key, so a binding on it takes only an action that needs no
task (ADR "A StarPulse Install Behaves Through Named Policies of Bindings on Two Hook Points").
"""

from pathlib import Path

from starpulse.machine_engine.adapters.machine_loader import load_machine
from starpulse.machine_engine.model.snapshot import describe

__all__ = ["CLOSED", "MILESTONE", "MILESTONE_MACHINES", "OPENED", "TASKLESS"]

_COMPILED = load_machine(Path(__file__).parents[2] / "machines" / "milestone.yaml")
MILESTONE = _COMPILED.name
OPENED = "MILESTONE_OPENED"
CLOSED = "MILESTONE_CLOSED"
#: The machine as the page and the history draw it, keyed by name like a board adapter's machines.
MILESTONE_MACHINES = {MILESTONE: describe(_COMPILED.machine)}
#: The machines whose moves name no task.
TASKLESS = frozenset({MILESTONE})
