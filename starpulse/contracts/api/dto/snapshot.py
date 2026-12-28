"""The page's board state, which it folds from the stream, and its pieces: no route sends it whole."""

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.cue import Cue, Pull
from starpulse.contracts.api.dto.dag import DagBody, Domain
from starpulse.contracts.api.dto.flow import FlowSnapshot, Settled
from starpulse.contracts.events.adapter_records import Pool


class Roles(_Api):
    """Which of the board's States play which part, as its machine declares them: a client reads these and never a
    State's name."""

    initial: str | None = Field(default=None, description="Where a task starts; null when no State does this.")
    final: str | None = Field(
        default=None, description="Where a task is settled for good; null when no State does this."
    )
    done: str | None = Field(
        default=None,
        description="Where the work is done: the first State the machine marks as an end; null when it marks none.",
    )
    working: str | None = Field(default=None, description="Where a session works a task; null when no State does this.")
    ready: str | None = Field(
        default=None, description="Where a task waits to be picked up; null when no State does this."
    )
    waiting: str | None = Field(
        default=None,
        description="Where a task waits on its Start Criteria or dependencies; null when no State does this.",
    )
    review: str | None = Field(
        default=None, description="Where a task waits on its pull request; null when no State does this."
    )
    verifying: str | None = Field(
        default=None,
        description="Where a merged task rests while its post-merge QA runs; null when no State does this.",
    )
    attention: str | None = Field(
        default=None, description="Where a task waits on a person; null when no State does this."
    )
    startable: list[str] = Field(default_factory=list, description="The States a session starts a task from.")
    lanes: list[str] = Field(
        default_factory=list,
        description="The open lanes the kanban and the Star Map draw, in the machine's order: every State but the initial and final.",
    )


class Snapshot(_Api):
    graphs: list[str] = Field(description="Every lifecycle machine the server draws, and `runs`.")
    domains: list[Domain] | None = Field(default=None, description="The DAG domains.")
    cues: list[Cue] | None = Field(default=None, description="The DAGs cued by a Board event.")
    dags: list[DagBody]
    pools: list[Pool] | None = Field(default=None, description="The concurrency pools the DAGs run on.")
    flows: list[FlowSnapshot]
    pulls: dict[str, list[Pull]] | None = Field(default=None, description="Each open task's pull requests, by task id.")
    roles: Roles | None = Field(default=None, description="Which State plays which part on the board.")
    settled: dict[str, Settled]
    milestone_done: dict[str, int] | None = Field(
        default=None,
        description="How many tasks each milestone has completed, counted over every settled task though `settled` "
        "holds only the recent ones.",
    )
    cold_done: list[str] | None = Field(
        default=None,
        description="The ids of the done tasks from before local midnight that the board feed holds as a stub, left out of `flows`: "
        "the page reads them from the task query.",
    )
    archived_today: int | None = Field(
        default=None,
        description="How many tasks of the Archived lane, never Done ones, were archived since the board's midnight.",
    )
    error: str | None
    reading: bool | None = Field(
        default=None,
        description="True while a just-started server is still reading its board: its Board is partial until a "
        "snapshot without it follows.",
    )
    now: float
