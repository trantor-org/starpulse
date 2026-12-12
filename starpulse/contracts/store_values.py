"""The closed sets of values a store column holds, apart from `store_rows` so loading a table loads no pydantic."""

from typing import Literal

__all__ = ["MachineStateRole", "PolicyEnd"]

#: The engine's five roles, and the `initial` and `final` a machine's state declares by its flags.
MachineStateRole = Literal["initial", "final", "ready", "working", "review", "attention", "done"]
#: The end of a binding's Transition hook a policy state names.
PolicyEnd = Literal["from", "to"]
