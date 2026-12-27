"""The contracts an adapter writes; the implementation is in `starpulse.contracts.events.adapter_records`.

The models need `pydantic`, which costs about 160 ms, so `starpulse.contracts.events.adapter_records` loads on the
first name read from it. `TaskKeys` is plain and loads here, which is what lets a board load build its keys without
the models.
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

from starpulse.contracts.tasks.task_keys import TaskKeys

if TYPE_CHECKING:
    from starpulse.contracts.events.adapter_records import (
        CONTRACTS,
        EVENT_STREAMS,
        SCHEMAS,
        ActiveRun,
        BoardTask,
        BridgeMessage,
        ChangeRef,
        CloudEvent,
        CommitRef,
        Dag,
        LaneEvent,
        LinkRequest,
        MachineEvent,
        PipelineEvent,
        PipelineRef,
        Pool,
        PrunedTasks,
        RecentRun,
        RunEvent,
        RunEventsSink,
        RunStatus,
        SessionEndRequest,
        SessionRef,
        StartFailedError,
        StartIntent,
        Step,
        TestRef,
    )
    from starpulse.contracts.policies.guards import Move

__all__ = [
    "CONTRACTS",
    "EVENT_STREAMS",
    "SCHEMAS",
    "ActiveRun",
    "BoardTask",
    "BridgeMessage",
    "ChangeRef",
    "CloudEvent",
    "CommitRef",
    "Dag",
    "LaneEvent",
    "LinkRequest",
    "MachineEvent",
    "Move",
    "PipelineEvent",
    "Pool",
    "PrunedTasks",
    "RecentRun",
    "RunEvent",
    "RunEventsSink",
    "RunStatus",
    "SessionEndRequest",
    "SessionRef",
    "TestRef",
    "PipelineRef",
    "StartFailedError",
    "StartIntent",
    "Step",
    "TaskKeys",
]


def __getattr__(name: str) -> Any:
    """A contract name, read off `starpulse.contracts.events.adapter_records` the first time it is asked for."""
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module("starpulse.contracts.events.adapter_records"), name)
    globals()[name] = value
    return value
