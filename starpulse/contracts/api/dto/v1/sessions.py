"""What a session sends to report in, and the messages it collects."""

from typing import Any

from pydantic import AwareDatetime, BaseModel, Field, RootModel

from starpulse.contracts.api._base import RequestId, _Request
from starpulse.contracts.requests.refusals import Sent as _Api
from starpulse.contracts.values.store_values import SessionReport


class UsageWindow(BaseModel):
    """One usage window of a status line's input: the share used and the epoch second it resets."""

    used_percentage: float
    resets_at: float


class RateLimits(BaseModel):
    """The windows read of a status line's input; a harness's other windows are ignored."""

    five_hour: UsageWindow | None = None
    seven_day: UsageWindow | None = None


class UsagePool(BaseModel):
    """One named pool of a harness's usage: the share used, and when it resets where that is known."""

    usedPercentage: float
    resetsOn: AwareDatetime | None = None


class ReportedUsage(BaseModel):
    """What is read of a status line's input, or of a reader of a harness's pools; one with neither `rate_limits` nor
    `pools` says nothing of the usage."""

    rate_limits: RateLimits | None = None
    pools: dict[str, UsagePool] | None = None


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

    id: str = Field(description="The message's id.")
    text: str = Field(description="What it says to the session.")
    sentOn: AwareDatetime = Field(description="When it was sent.")


class SessionMessagesV1(_Api):
    """The messages that waited for a session, oldest first."""

    messages: list[SessionMessageV1] = Field(description="Each message that waited; empty when none did.")


class SessionHookAnswerV1(RootModel[dict[str, Any]]):
    """The hook answer the harness reads, empty when the post asks for none."""
