"""The workflows: settled tasks, ties and the flow snapshot."""

from pydantic import AwareDatetime, Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine import Machine
from starpulse.contracts.api.dto.task.parts import RawTask
from starpulse.contracts.values.state_values import TieKindName


class Settled(_Api):
    """A task that left the Board's lanes for good: where it settled, when, and the title, assignee, milestone and labels it settled with."""

    state: str
    at: AwareDatetime | None
    created: AwareDatetime | None
    title: str
    model: str
    effort: str = Field(default="", description="The effort it settled with; empty when it had none.")
    milestone: str = Field(default="", description="The milestone it settled in; empty when it had none.")
    labels: list[str] = Field(default_factory=list, description="The labels it settled with.")


class Tie(_Api):
    """Where a lifecycle machine is entered from.

    `declared` is a Submachine on `machine`'s `state`; `dag` is a launch by `dag`, which names no machine or state.
    """

    kind: TieKindName
    machine: str | None
    state: str | None
    dag: str | None
    when: str = Field(description="What has to hold for a declared tie to run; empty otherwise.")


class FlowSnapshot(_Api):
    name: str
    machine: Machine
    agents: list[RawTask]
    names: list[str] | None = Field(
        default=None, description="The state and event names the flow's agents' trail points index, each once."
    )
    ties: list[Tie] | None = None
    parent: str | None = None
    chain: list[str] | None = None
