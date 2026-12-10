"""What the read-model followers read, as statements for `EventLog.run_on_wake`: no event announces a row the fold wrote, so
a follower of the folded rows reads their newest position."""

from starpulse.event_log.readmodel.tables import machine_tasks, tasks
from starpulse.event_log.store import NEWEST_EVENT

_TASKS = f"SELECT max(seq) FROM {tasks.name}"
_MACHINES = f"SELECT max(seq) FROM {machine_tasks.name}"

#: The folded task and machine rows a follower publishes changes of.
FOLDED_ROWS = f"SELECT ({_TASKS}), ({_MACHINES})"
#: The machine rows alone.
MACHINE_ROWS = _MACHINES
#: What the task fold reads: the Task Events.
_TASK_EVENTS = NEWEST_EVENT
EVENTS = f"SELECT ({_TASK_EVENTS})"
#: The fold itself: the Task Events it folds and the rows it publishes.
FOLD = f"SELECT ({_TASK_EVENTS}), ({_TASKS}), ({_MACHINES})"
