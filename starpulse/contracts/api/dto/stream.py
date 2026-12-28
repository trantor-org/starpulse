"""`GET /api/v1/stream`: what one of their events holds."""

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.harnesses import HarnessSession
from starpulse.contracts.api.dto.task_graph import Health
from starpulse.contracts.api.dto.task_list import TaskChange
from starpulse.contracts.api.dto.v1 import SessionV1
from starpulse.contracts.api.dto.v1_accounts import AccountV1
from starpulse.contracts.api.dto.v1_tasks import TaskChangeV1


class StreamEventV1(_Api):
    """One of `health`, `task`, `session` or `account`."""

    health: Health | None = None
    task: TaskChangeV1 | None = None
    session: SessionV1 | None = None
    account: AccountV1 | None = None


class StreamEvent(_Api):
    """One of `health`, `task` or `session`."""

    health: Health | None = None
    task: TaskChange | None = None
    session: HarnessSession | None = None
