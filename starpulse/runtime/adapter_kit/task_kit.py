"""The task builder the kit's tests seed a board with, which `adapter_kit.kit` exports."""

from starpulse.contracts.events.adapter_records import BoardTask
from starpulse.machine_engine.model.board_lanes import DEFAULT_STATUSES


def task(task_id: str, status: str = DEFAULT_STATUSES[0], **fields) -> BoardTask:
    """A task in the lane `status` names, its title derived from its key and its team `demo` unless given."""
    return BoardTask(
        id=task_id,
        title=fields.pop("title", f"Title of {task_id}"),
        team=fields.pop("team", "demo"),
        lane=status.lower().replace(" ", "_"),
        **fields,
    )
