"""What a View may read: the GET paths of the OpenAPI document and the query names each takes."""

from unittest.mock import MagicMock

from starpulse.views.adapters.inbound.api.routing import api_routes
from starpulse.views.adapters.inbound.api.table import ReadRoute


def reads() -> dict[str, frozenset[str]]:
    """The query names of each GET path the document lists, as it spells it (`{name:path}` as `{name}`). Built from the
    route table alone, so it renders no schema (a route's handler is never called); a test holds it to the rendered document."""
    return {
        f"/api{route.path}".replace(":path}", "}"): frozenset(route.params)
        for route in api_routes(MagicMock())
        if isinstance(route, ReadRoute) and route.op
    }
