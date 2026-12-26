"""What a View may read: the GET paths of the OpenAPI document and the fields each list's `filter` takes."""

from unittest.mock import MagicMock

from starpulse.views.adapters.inbound.api.routing import api_routes
from starpulse.views.adapters.inbound.api.table import ReadRoute
from starpulse.views.application.queries.list_filter import TAKES
from starpulse.views.application.queries.task_filter import FIELDS as TASK_FIELDS


def reads() -> dict[str, frozenset[str]]:
    """The fields a View may filter each GET path the document lists by, the path as the document spells it
    (`{name:path}` as `{name}`): a list's `filter` fields, none for a read with no `filter`. Built from the route table
    alone, so it renders no schema (a route's handler is never called)."""
    listed = {
        f"/api{route.path}".replace(":path}", "}"): route.params
        for route in api_routes(MagicMock())
        if isinstance(route, ReadRoute) and route.op
    }
    return {path: _fields(path) if "filter" in params else frozenset() for path, params in listed.items()}


def _fields(path: str) -> frozenset[str]:
    return TASK_FIELDS if path == "/api/v1/tasks" else frozenset(TAKES.get(path.rsplit("/", 1)[-1], ()))
