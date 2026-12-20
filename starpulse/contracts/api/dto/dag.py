"""The DAGs and domains the page draws."""

from typing import Literal

from pydantic import Field

from starpulse.contracts.adapters import ActiveRun, Pool, RecentRun, Rerun, RunStatus, Step
from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.cue import Cue


class _Dag(_Api):
    """A runs workflow's latest run, what it declares and the pool it runs on."""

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
    pool: str | None = Field(default=None, description="The name of the pool the workflow runs on; empty when none.")


class DagBody(_Dag):
    """A runs workflow with its runs: the latest run, the runs in flight and the pool it runs on."""

    active: list[ActiveRun] | None = Field(
        default=None, description="Every running or queued run of the workflow, including concurrent ones."
    )
    failed: list[RecentRun] | None = Field(
        default=None, description="The newest failed runs of the workflow, newest first; absent when none failed."
    )
    closed: list[RecentRun] | None = Field(
        default=None,
        description="The newest closed runs of the workflow of any status, newest first; absent when none ran.",
    )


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


class JobItem(_Dag):
    """A job as the list holds it: a runs workflow with what its runs say of it now, without the runs. `phase` is
    `running` for a job with a run in flight, `queued`, `failed`, `idle` before any run and `ok`."""

    phase: JobPhase
    note: str = Field(
        description="The line of the run the job is in, else of its newest failed run; empty when it has neither to tell."
    )
    stepStatus: dict[str, RunStatus] = Field(
        description="Each step's status in the first run in flight, else as the job's latest run left it."
    )
    step: str = Field(description="The step the first run in flight is in; empty when none.")
    runStartedAt: str = Field(
        description="When the first run in flight began, else the latest run; empty before any run."
    )
    runCount: int = Field(description="How many runs began in the last 24 hours.")
    failureShare: float | None = Field(
        description="Of the runs that began in the last 24 hours and are over, the share that failed; null when none is."
    )


class JobBody(JobItem, DagBody):
    """One job with its runs."""

    runs: list[JobRun] = Field(description="The runs in flight first, then the closed ones, newest first.")
    p95Seconds: float | None = Field(
        description="The 95th percentile duration of the runs that began in the last 24 hours and ended; null when none did."
    )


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


class TiedJob(_Api):
    """A job the Board's writers or cues name that the list does not hold: what the Star Map draws of its latest run."""

    name: str
    status: RunStatus
    finishedAt: str


class Jobs(_Api):
    """`GET /api/jobs`: one page of the jobs that are active or ran in the last 24 hours and how many there are, with the
    name of every workflow, the domains, cues, pools and the error a runs instance reported, and the stream position the
    list was read at: the jobs stream from it carries every change after."""

    position: int
    items: list[JobItem]
    total: int
    workflows: list[str] = Field(
        description="Every workflow the runs adapters report, listed or not, as `<instance>/<workflow>`."
    )
    tied: list[TiedJob] = Field(
        description="The jobs that write a Board event, or are cued by one, and are not listed."
    )
    error: str | None
    domains: list[Domain] = Field(description="The DAG domains the config declares.")
    cues: list[Cue] = Field(description="The DAGs cued by a Board event.")
    pools: list[Pool] = Field(description="The concurrency pools the DAGs run on, each named `<instance>/<pool>`.")


class JobFacts(_Api):
    """What a job's row says about its schedule and its last 24 hours; a failure share with no run over stays none."""

    schedule: str
    runCount: int
    failureShare: float | None
    rerun: Rerun | None


class JobRow(_Api):
    """One job as its row draws it. `phase` is `running` for a job with a run in flight, `queued`, `failed`,
    `idle` before any run and `ok`; `note` the line its row carries in place of its schedule; `steps` each step's
    status in the run the row shows; `startedAt` and `finishedAt` epoch seconds, 0 for a job that has not run; `group`
    the adapter instance that lists the job, the caption its pane opens its group with."""

    name: str
    domain: str
    process: str | None
    phase: JobPhase
    group: str
    note: str
    steps: dict[str, RunStatus]
    startedAt: float
    finishedAt: float
    step: str
    facts: JobFacts
    job: JobItem


class JobsChange(_Api):
    """One change of the jobs: the rows of the jobs it changed, whole, the pools and the scheduler's error as they now are,
    and the stream position it is at. A page folds these into the jobs it holds."""

    position: int
    rows: list[JobRow]
    pools: list[Pool]
    error: str | None
