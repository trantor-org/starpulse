"""The DAGs and domains the page draws."""

from typing import Literal

from pydantic import Field

from starpulse.contracts.adapters import ActiveRun, Pool, RecentRun, Rerun, RunStatus, Step
from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.cue import Cue


class DagBody(_Api):
    """A runs workflow as the page draws it: the latest run, the runs in flight and the pool it runs on."""

    name: str
    status: RunStatus
    raw: str | None = Field(default=None, description="The engine's own status when it differs from `status`.")
    runId: str
    startUrl: str = Field(description="The runner's own start page for the workflow; empty when its runner has none.")
    startedAt: str
    finishedAt: str
    steps: list[Step]
    schedule: list[str] = Field(
        description="The cron expressions that start the workflow; empty when it runs only when asked for."
    )
    rerun: Rerun | None = Field(
        description="What the workflow declares about a rerun repeating its effects; None when it declares nothing."
    )
    active: list[ActiveRun] | None = Field(
        default=None, description="Every running or queued run of the workflow, including concurrent ones."
    )
    failed: list[RecentRun] | None = Field(
        default=None, description="The newest failed runs of the workflow, newest first; absent when none failed."
    )
    closed: list[RecentRun] | None = Field(
        default=None, description="The newest closed runs of the workflow of any status, newest first; absent when none ran."
    )
    pool: str | None = Field(default=None, description="The name of the pool the workflow runs on; empty when none.")


class JobRun(_Api):
    """One run in a job's Runs list. A live run has no `endedAt`: it has run since `startedAt`."""

    key: str
    status: RunStatus
    line: str
    url: str
    live: bool
    startedAt: float | None
    endedAt: float | None


JobPhase = Literal["running", "queued", "failed", "idle", "ok"]


class JobBody(DagBody):
    """A job: a runs workflow with what its runs say of it now. `phase` is `running` for a job with a run in flight,
    `queued`, `failed`, `idle` before any run and `ok`."""

    phase: JobPhase
    note: str = Field(
        description="The line of the run the job is in, else of its newest failed run; empty when it has neither to tell."
    )
    stepStatus: dict[str, RunStatus] = Field(
        description="Each step's status in the first run in flight, else as the job's latest run left it."
    )
    runs: list[JobRun] = Field(description="The runs in flight first, then the closed ones, newest first.")


class DomainDag(_Api):
    name: str


class DomainProcess(_Api):
    """A named package of a domain's DAGs."""

    name: str
    dags: list[DomainDag]


class Domain(_Api):
    """A domain's DAGs; `processes` package them when configured."""

    name: str
    dags: list[DomainDag]
    processes: list[DomainProcess] = Field(default_factory=list)


class Jobs(_Api):
    """`GET /api/jobs`: one page of the runs workflows as the snapshot lists them and how many there are, with the
    domains, cues, pools and the error a runs instance reported, and the stream position the list was read at: a
    `jobs` subscription from it carries every change after."""

    position: int
    items: list[JobBody]
    total: int
    error: str | None
    domains: list[Domain] = Field(description="The DAG domains the config declares.")
    cues: list[Cue] = Field(description="The DAGs cued by a Board event.")
    pools: list[Pool] = Field(description="The concurrency pools the DAGs run on, each named `<instance>/<pool>`.")
