"""The `Occurrence` type's resolvers, and the `occurrences` query."""

import strawberry
from graphql import (
    GraphQLError,
)

from starpulse.views.adapters.inbound.api.graphql_runtime import (
    _worker,
    occurrence,
    query,
)

#: The most rows an occurrences read serves at once.
_PAGE_LIMIT = 100


@query("occurrences")
async def _occurrences(info: strawberry.Info, event: str, offset: int = 0, limit: int = 50) -> dict | None:
    if offset < 0 or not 0 < limit <= _PAGE_LIMIT:
        raise GraphQLError(f"occurrences takes an offset of 0 or more and a limit from 1 to {_PAGE_LIMIT}")
    return await _worker(info, info.context["feed"].ledger_rows, event, offset, limit)


@occurrence("child")
def _child(row: strawberry.Parent[dict], info: strawberry.Info) -> bool:
    return "appliedBy" in row
