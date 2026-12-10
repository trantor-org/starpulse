"""What a follower of the read model wakes on: the newest position of each row table, which a write moves in its own
transaction."""

from starpulse.event_log.readmodel.tables import machine_tasks, tasks

_TASKS = f"SELECT max(seq) FROM {tasks.name}"
_MACHINES = f"SELECT max(seq) FROM {machine_tasks.name}"

#: The task and machine rows a follower publishes changes of.
FOLDED_ROWS = f"SELECT ({_TASKS}), ({_MACHINES})"
#: The machine rows alone.
MACHINE_ROWS = _MACHINES
