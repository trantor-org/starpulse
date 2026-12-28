"""The DAGs and domains the page draws."""

from typing import Literal

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.cue import Cue
from starpulse.contracts.events.adapter_records import ActiveRun, Pool, RecentRun, Rerun, RunStatus, Step


class _Dag(_Api):
    """A runs workflow's latest run, what it declares and the pool it runs on."""

    name: str = Field(description="The workflow's name, as `<instance>/<workflow>`.")
    status: RunStatus = Field(description="How the latest run stands, or how it ended.")
    raw: str | None = Field(
        default=None, description="The engine's own status when it differs from `status`, else null."
    )
    runId: str = Field(description="The latest run's id; empty before any run.")
    startUrl: str = Field(description="The runner's own start page for the workflow; empty when its runner has none.")
    startedAt: str
    finishedAt: str
    steps: list[Step] = Field(description="The steps the workflow declares, each as the latest run left it.")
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


JobPhase = Literal["running", "queued", "failed", "idle", "ok"]


class JobItem(_Dag):
    """A job as the list holds it: a runs workflow with what its runs say of it now, without the runs. `phase` is
    `running` for a job with a run in flight, `queued`, `failed`, `idle` before any run and `ok`."""

    phase: JobPhase = Field(
        description="Where the job stands: `running` or `queued` with a run in flight, else `failed` or `ok` as its "
        "latest run ended, or `idle` before any run."
    )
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


class DomainDag(_Api):
    name: str = Field(description="The job's name, as `<instance>/<workflow>`.")


class DomainProcess(_Api):
    """A named package of a domain's DAGs."""

    name: str = Field(description="The process's name, as the config gives it.")
    dags: list[DomainDag] = Field(description="The jobs in the process.")


class Domain(_Api):
    """A domain's DAGs; `processes` package them when configured."""

    name: str = Field(description="The domain's name, as the config gives it.")
    dags: list[DomainDag] = Field(description="Every job in the domain.")
    processes: list[DomainProcess] = Field(
        default_factory=list, description="Its jobs grouped by process; empty when the config groups none."
    )


class TiedJob(_Api):
    """A job the Board's writers or cues name that the list does not hold: what the Star Map draws of its latest run."""

    name: str
    status: RunStatus
    finishedAt: str


class Jobs(_Api):
    """`GET /api/v1/jobs`: one page of the jobs that are active or ran in the last 24 hours and how many there are, with the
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

    schedule: str = Field(description="The cron expressions that start it, joined by commas; `manual` when none does.")
    runCount: int = Field(description="How many runs began in the last 24 hours.")
    failureShare: float | None = Field(
        description="Of the runs that began in the last 24 hours and are over, the share that failed, from 0 to 1; "
        "null when none is over."
    )
    rerun: Rerun | None = Field(
        description="What it declares about a rerun repeating its effects; null when it declares nothing."
    )
