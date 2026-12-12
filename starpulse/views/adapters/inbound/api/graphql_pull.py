"""The `PullRequest` type's resolvers, and the `pull` query."""

import asyncio
from typing import Any

import strawberry

from starpulse.github.model.pulls import pull_url
from starpulse.views.adapters.inbound.api.graphql_runtime import (
    _worker,
    pull_request,
    query,
)
from starpulse.views.application.queries.responses import task_pulls


@query("pull")
async def _pull(info: strawberry.Info, repo: str, number: int) -> dict | None:
    found = await _worker(info, task_pulls, info.context["pulls"], [pull_url(repo, number)])
    return found[0] if found else None


def _whole(record: dict, info: strawberry.Info) -> asyncio.Future[list[dict]]:
    """The pull store's whole record of `record`'s pull request, read once per query however many fields ask."""
    key = (record["repo"], record["number"])
    wholes = info.context.setdefault("wholes", {})
    if key not in wholes:
        wholes[key] = asyncio.ensure_future(_worker(info, task_pulls, info.context["pulls"], [pull_url(*key)]))
    return wholes[key]


def _lazy(field: str, *path: str) -> None:
    """Resolve a pull request's `field` from `path` of its own record when that holds it, else of the pull store's whole
    record: a task's row holds a card's scalar fields only, so the drawer's fields are read when asked."""
    first = path[0] if path else field

    async def resolve(record: strawberry.Parent[dict], info: strawberry.Info) -> Any:
        if first not in record:
            found = await _whole(record, info)
            record = found[0] if found else {}
        value: Any = record
        for step in path or (field,):
            value = (value or {}).get(step)
        return value

    pull_request(field)(resolve)


for _field in (
    "baseRefName",
    "headRefName",
    "headRefOid",
    "body",
    "requiredChecks",
    "unresolvedThreads",
    "updatedAt",
    "fetchedAt",
):
    _lazy(_field)
_lazy("files", "detail", "files")
