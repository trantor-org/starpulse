"""The scheduler's status, which `GET /api/v1/admin` serves and the `scheduler` event carries."""

from typing import Literal

from pydantic import AwareDatetime, Field

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.tasks.classification import Model
from starpulse.contracts.values.store_values import BlockName, Dimension, LimitSource, Verdict


class SchedulerDimension(_Api):
    """One capacity dimension's use against its limit: percent for `cpu` and `memory`, a count for `sessions`, points for `review`."""

    name: Dimension = Field(description="Which capacity it is.")
    use: float = Field(
        description="How much is in use now: percent for `cpu` and `memory`, points for `review`, and a count for "
        "`sessions`: in `dimensions` the selected harness's running sessions, without the starts still waiting; in a "
        "`gateHistory` row what admission judged, which includes them."
    )
    limit: float = Field(description="The most that may be in use, in the same unit as `use`.")


class SchedulerBlock(_Api):
    """One gate holding admission back: a capacity dimension the top task overfits, or `start-limit`, the session-start
    service refusing every start because its live-session limit is full."""

    name: BlockName = Field(
        description="What holds admission back: a capacity by name, or `start-limit`, the session-start service's own cap."
    )
    use: float = Field(
        description="How much is in use now: percent for `cpu` and `memory`, points for `review`, and a count of "
        "sessions for `sessions`, which includes the starts still waiting, and for `start-limit`."
    )
    limit: float = Field(description="The most that may be in use, in the same unit as `use`.")
    waiting: int | None = Field(
        default=None, description="For `sessions`, the starts still waiting that `use` includes; null when none."
    )
    count: int | None = Field(
        default=None, description="For `start-limit`, the refusals since a start last landed; null for the others."
    )


class SchedulerGateRow(_Api):
    """One kept row of the gate history: every dimension's reading and every gate that held admission back at `at`."""

    at: AwareDatetime = Field(description="When the row was kept.")
    dimensions: list[SchedulerDimension] = Field(description="Every capacity as it read then.")
    blockedBy: list[SchedulerBlock] = Field(description="What held admission back then; empty when nothing did.")


class SchedulerSession(_Api):
    """A session the scheduler started whose task is still running: the strip's Sessions menu draws one row of it."""

    task: str = Field(description="The key of the task the session works.")
    title: str = Field(description="That task's title.")
    model: Model | Literal[""] = Field(
        description="The class of model the task's session runs on, empty when it names none."
    )
    started: AwareDatetime = Field(description="When the loop started the session.")
    url: str = Field(description="The session's address, as `start` answered it.")


class SchedulerNext(_Api):
    """The task the loop would admit next, or, when none fits, the top-ranked one and what it waits on."""

    task: str = Field(description="The task's key.")
    title: str = Field(description="The task's title.")
    verdict: Verdict = Field(description="Whether it goes next (`starting`) or something holds it back (`waits`).")
    reason: str = Field(
        description="`goes next`, `quiet hours` while the quiet hours hold admission, `<harness> usage limit` or `<harness> start halted: ...` "
        "while that harness is paused, or the first dimension the task overfits, which the strip shows after `waits:`."
    )
    priority: str = Field(
        description="The Priority matrix cell the task ranked by, `<impact>/<urgency>`, or `default` when it has no Impact or Urgency."
    )


class SchedulerLaunch(_Api):
    """A task the scheduler picked whose session has not started yet."""

    task: str = Field(description="The task's key.")


class SchedulerPause(_Api):
    """A harness whose admission is paused until `until` after a usage or credit limit."""

    harness: Harness = Field(description="The harness that is paused.")
    until: AwareDatetime = Field(description="When admission for this harness may resume.")
    reason: str = Field(
        description="Why it is paused: `usage limit`, or `start halted: ` and what a refused start said."
    )


class QuietHours(_Request):
    """A daily window in which the scheduler admits nothing: `start` up to `end`, `HH:MM` in `timezone`; an `end` before
    `start` runs past midnight."""

    start: str = Field(description="When the window opens each day, as `HH:MM`.")
    end: str = Field(description="When it closes, as `HH:MM`; one before `start` is on the next day.")
    timezone: str = Field(description="The IANA zone the window's times are read in, such as Europe/Berlin.")


class SchedulerHarnessSessions(_Api):
    """One harness's scheduler sessions in flight against its own session cap."""

    use: float = Field(description="How many sessions the scheduler started on it are still running.")
    limit: float = Field(description="The most it may run at once.")


class SchedulerSessionCap(_Api):
    """The session cap the selected harness runs under and where it comes from."""

    harness: Harness = Field(description="The harness the scheduler starts sessions on.")
    limit: float = Field(description="The most sessions it may run at once.")
    source: LimitSource = Field(
        description="`admin` when an operator set the cap in Admin, `starpulse.toml` when the config's limit holds."
    )
    configLimit: float = Field(
        description="What `starpulse.toml` gives this harness, which clearing the Admin cap returns to."
    )


class SchedulerCapacityLimit(_Api):
    """The cpu or memory limit in force, in percent, and where it comes from."""

    limit: float = Field(description="The limit in force, in percent.")
    source: LimitSource = Field(
        description="`admin` when an operator set the limit in Admin, `starpulse.toml` when the config's limit holds."
    )
    configLimit: float = Field(
        description="What `starpulse.toml` gives this dimension, which clearing the Admin limit returns to."
    )


class SchedulerCapacityLimits(_Api):
    """The cpu and memory limits the scheduler admits against."""

    cpu: SchedulerCapacityLimit = Field(description="The processor limit.")
    memory: SchedulerCapacityLimit = Field(description="The memory limit.")


class SchedulerOperatorTask(_Api):
    """A task in the eligible lane that waits on the operator's decision rather than on capacity."""

    task: str = Field(description="The task's key.")
    title: str = Field(description="The task's title.")
