"""What a session sends to report in, and the messages it collects."""

from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, RootModel

from starpulse.contracts.api._base import RequestId, _Request
from starpulse.contracts.requests.refusals import Sent as _Api


class UsageReportV1(BaseModel):
    """The JSON a harness hands its status line, as it wrote it; for Claude Code its `rate_limits` windows."""

    model_config = ConfigDict(extra="allow")


class UsageWindow(BaseModel):
    """One usage window of a `UsageReportV1`: the share used and the epoch second it resets."""

    used_percentage: float
    resets_at: float


class RateLimits(BaseModel):
    """The windows read of a `UsageReportV1`; a harness's other windows are ignored."""

    five_hour: UsageWindow | None = None
    seven_day: UsageWindow | None = None


class ReportedUsage(BaseModel):
    """What is read of a `UsageReportV1`; one without `rate_limits` says nothing of the usage."""

    rate_limits: RateLimits | None = None


#: What a session may say of itself.
SessionReport = Literal["opened", "settled", "ended", "active"]


class SessionReportV1(_Request):
    """What a session says of itself."""

    event: SessionReport = Field(
        description="`settled` is a session with nothing left running; `active` is one still at work, as while a job it "
        "started runs on after its turn."
    )
    at: AwareDatetime | None = Field(
        None, description="When it happened, now by default. A report sent again with the same `at` counts once."
    )
    blocked: bool = Field(
        False, description="The turn a `settled` or `active` report ends was kept going by a hook that runs at its end."
    )
    requestId: RequestId = None


class SessionMessageV1(_Api):
    """A message that waited for a session."""

    id: str
    text: str
    sentOn: AwareDatetime


class SessionMessagesV1(_Api):
    """The messages that waited for a session, oldest first."""

    messages: list[SessionMessageV1]


class SessionHookAnswerV1(RootModel[dict[str, Any]]):
    """The hook answer the harness reads, empty when the post asks for none."""
