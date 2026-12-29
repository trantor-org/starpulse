"""The names of the milestone machine's moves, as `board/milestone.yaml` declares them, for a publisher that draws no machine."""

__all__ = ["ENDED", "MILESTONE", "OPENED", "TASKLESS"]

MILESTONE = "milestone"
OPENED = "MILESTONE_OPENED"
ENDED = "MILESTONE_CLOSED"
#: The machines whose moves name no task.
TASKLESS = frozenset({MILESTONE})
