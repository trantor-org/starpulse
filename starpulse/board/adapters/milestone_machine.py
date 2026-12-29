"""The milestone machine StarPulse ships: `board/milestone.yaml`, whose moves a policy binding can name.

A milestone's move names no task: its run is the milestone's key, so a binding on it takes only an action that needs no
task (ADR "A StarPulse Install Behaves Through Named Policies of Bindings on Two Hook Points").
"""

from starpulse.board.model.milestone_moves import MILESTONE, TASKLESS
from starpulse.machine_engine.adapters.machine_files import load_machine, packaged
from starpulse.machine_engine.model.snapshot import describe

__all__ = ["MILESTONE_MACHINES", "TASKLESS"]

#: The machine as the page and the history draw it, keyed by name like a board adapter's machines.
MILESTONE_MACHINES = {MILESTONE: describe(load_machine(packaged(MILESTONE)).machine)}
