"""`GET /api/stream`: what one of its events holds."""

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.harnesses import HarnessSession
from starpulse.contracts.api.dto.task_graph import Health
from starpulse.contracts.api.dto.task_list import TaskChange


class StreamEvent(_Api):
    """One of `health`, `task` or `session`."""

    health: Health | None = None
    task: TaskChange | None = None
    session: HarnessSession | None = None
