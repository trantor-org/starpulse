"""`GET /api/v1/stream`: what one of their events holds."""

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.harnesses import HarnessSession
from starpulse.contracts.api.dto.task.graph import Health
from starpulse.contracts.api.dto.task.list import TaskChange
from starpulse.contracts.api.dto.v1.accounts import AccountV1
from starpulse.contracts.api.dto.v1.shared import SessionV1
from starpulse.contracts.api.dto.v1.tasks import TaskChangeV1


class StreamEventV1(_Api):
    """One of `health`, `task`, `session` or `account`."""

    health: Health | None = Field(None, description="The server's health now; null in an event of another sort.")
    task: TaskChangeV1 | None = Field(None, description="A task that changed; null in an event of another sort.")
    session: SessionV1 | None = Field(None, description="A session as it stands now; null in an event of another sort.")
    account: AccountV1 | None = Field(
        None, description="An account as it stands now; null in an event of another sort."
    )


class StreamEvent(_Api):
    """One of `health`, `task` or `session`."""

    health: Health | None = None
    task: TaskChange | None = None
    session: HarnessSession | None = None
