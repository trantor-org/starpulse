"""Whether a session ever worked a task."""

from sqlalchemy import Engine

from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.sessions import tasks as session_tasks

HARNESS_MACHINE = "harness"
DISPATCHED = "SESSION_DISPATCHED"


def started(engine: Engine, task_id: str) -> bool:
    """Whether a session was ever dispatched to `task_id`: the dispatch its session's binding records, or, for a session
    whose transcript the dispatch found no id for, the dispatch its harness row's steps still hold."""
    if session_tasks.started(engine, task_id):
        return True
    task = ReadModel(engine).machine_task(HARNESS_MACHINE, task_id)
    return task is not None and any(step["event"] == DISPATCHED for step in task["trail"])
