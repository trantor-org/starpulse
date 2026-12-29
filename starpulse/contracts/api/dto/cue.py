"""The cue and the pull a flow shows."""

from typing import Literal

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.values.pull_values import CheckResult
from starpulse.contracts.values.task_values import Resolution


class Cue(_Api):
    """A DAG that runs on the same trigger as a Board event's writer but writes no lane itself."""

    dag: str = Field(description="The job the event sets off, as `<instance>/<workflow>`.")
    event: str = Field(description="The Board event that sets it off.")
    state: str = Field(description="The Board state that event moves a task into.")
    on: str = Field(description="What the page says sets it off, such as a push to main.")
    resolves: Literal[Resolution.FORCED, Resolution.NEXT] | None = Field(
        default=None,
        description="How a failed run of the DAG clears: `forced` only on a green forced rerun, `next` on the DAG's "
        "next green run; null when the machine does not say.",
    )
    grace: int = Field(
        default=300,
        description="Seconds after the event a run of the DAG may take to start.",
    )


class Pull(_Api):
    """One pull request a task cites, as GitHub last answered the server."""

    number: int
    repo: str = Field(description="The `org/repo` the PR belongs to; a number alone repeats across repositories.")
    url: str
    checks: Literal[CheckResult.PASS, CheckResult.FAILING, CheckResult.PENDING, CheckResult.NONE] = Field(
        description="The head commit's checks verdict."
    )
    merged: bool
    closed: bool = Field(default=False, description="The PR closed without merging.")
    conflicting: bool = Field(default=False, description="The open PR conflicts with its base branch.")
    draft: bool = Field(default=False, description="The open PR is still a draft.")
    merge_sha: str | None = Field(description="The merge commit's SHA; null until the PR merges.")
    merged_at: str | None = Field(description="When the PR merged, ISO 8601 UTC; null until it does.")
    threads: int = Field(description="Unresolved review threads.")
    delivered: bool = Field(default=False, description="The task delivers it, so archiving the task closes it.")
    stale: bool = Field(
        description="Always false: nothing polls GitHub, so a record is current until a newer event lands."
    )
