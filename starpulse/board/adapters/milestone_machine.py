"""The milestone machine as its file declares it, loaded once."""

from starpulse.board.model.milestone_moves import MILESTONE
from starpulse.machine_engine.adapters.machine_files import load_machine, packaged
from starpulse.machine_engine.model.snapshot import describe

__all__ = ["MILESTONE_MACHINES"]

#: The machine as the page and the history draw it, keyed by name like a board adapter's machines.
MILESTONE_MACHINES = {MILESTONE: describe(load_machine(packaged(MILESTONE)).machine)}
