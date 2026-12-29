"""The jobs a page reads of the runs the store holds."""

from collections.abc import Collection
from typing import Any, Protocol

from sqlalchemy import Engine


class StoredJobs(Protocol):
    def stored_job_names(self, engine: Engine) -> list[str]:
        """Each workflow's `<instance>/<workflow>` name, reading no run."""
        ...

    def listed_jobs(self, engine: Engine, now: float, names: Collection[str] | None = None) -> list[dict[str, Any]]:
        """The workflows with a run in flight or in the last day at `now`, or of them those named in `names`."""
        ...

    def job_list(
        self, engine: Engine, now: float, tied: Collection[str]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
        """`listed_jobs` of every workflow, those named in `tied` that it leaves out, and every workflow's name."""
        ...

    def stored_job(self, engine: Engine, now: float, name: str) -> list[dict[str, Any]]:
        """The workflow `name` with its last day's figures; none when the store holds no such workflow."""
        ...

    def stored_bodies(self, engine: Engine, now: float, names: Collection[str]) -> list[dict[str, Any]]:
        """The workflows named in `names` as `stored_job` holds each."""
        ...
