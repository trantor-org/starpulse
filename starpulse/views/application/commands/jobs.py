"""The jobs the runs adapters report: the active and last-day ones at a stream position, and one job."""

from collections.abc import Callable, Mapping
from typing import Any

from starpulse.contracts.api.dto.dag import JobBody, Jobs
from starpulse.contracts.api.dto.errors import (
    NotHere,
)
from starpulse.contracts.api.dto.requests import JobListRequest
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.model.view_queries import job_body, job_item


def jobs_list(query: Mapping[str, list[str]], read: Callable[[], dict[str, Any]], position: Callable[[], int]) -> Jobs:
    """The page of the jobs the `query` asks for, how many there are and the error a runs instance reported, with the
    stream position read before them, so a subscription from it misses no change; 422 for a query the list does not
    take."""
    asked = checked_query(JobListRequest, query)
    at = position()
    listed = read()
    return Jobs.model_validate(
        {
            "position": at,
            "items": [job_item(dag) for dag in listed["dags"][asked.offset : asked.offset + asked.limit]],
            "total": len(listed["dags"]),
            "tied": [{key: dag[key] for key in ("name", "status", "finishedAt")} for dag in listed["tied"]],
            "error": listed["error"],
            **{key: listed[key] for key in ("workflows", "domains", "cues", "pools")},
        }
    )


def job_record(read: Callable[[], dict[str, Any]], name: str) -> JobBody:
    """The job `name` (`<instance>/<workflow>`) with its runner's start page."""
    if (job := next((dag for dag in read()["dags"] if dag["name"] == name), None)) is None:
        raise NotHere(noun="job", ref=name).refused()
    return JobBody.model_validate(job_body(job))
