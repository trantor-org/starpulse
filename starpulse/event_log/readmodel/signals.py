"""What a follower of the read model wakes on: the newest position of the Task rows, which a write moves in its own
transaction. A machine row's change is heard on the `machine:events` stream."""

from starpulse.event_log.readmodel.tables import tasks

#: The task rows a follower publishes changes of.
FOLDED_ROWS = f"SELECT (SELECT max(seq) FROM {tasks.name})"
