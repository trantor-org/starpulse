"""The `pull` query."""

import strawberry

from starpulse.contracts.pull_urls import pull_url
from starpulse.views.adapters.inbound.api.graphql_runtime import _worker, query
from starpulse.views.application.queries.responses import task_pulls


@query("pull")
async def _pull(info: strawberry.Info, repo: str, number: int) -> dict | None:
    found = await _worker(info, task_pulls, info.context["pulls"], [pull_url(repo, number)])
    return found[0] if found else None
