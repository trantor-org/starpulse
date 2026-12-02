"""The OpenAPI document FastAPI generates from the routes the page app serves, written beside the registry's
`openapi.json`: `python -m starpulse.views.adapters.inbound.fastapi_document`."""

import json
from pathlib import Path
from unittest.mock import MagicMock

from starpulse.views.adapters.inbound.api import graphql, intake, metrics
from starpulse.views.adapters.inbound.api.routing import api_routes
from starpulse.views.adapters.inbound.asgi_app import PageApp

FASTAPI_OPENAPI = Path(__file__).parents[3] / "schemas" / "openapi.fastapi.json"


def render() -> str:
    """The document of an app whose routes answer nothing: a route's schema never reads a seam."""
    app = PageApp(api_routes(MagicMock()), [*metrics.routes, *graphql.routes, *intake.routes], Path(), ())
    return json.dumps(app.fastapi.openapi(), indent=2) + "\n"


if __name__ == "__main__":
    FASTAPI_OPENAPI.write_text(render())
