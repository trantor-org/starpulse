"""`GET /api/openapi`: the OpenAPI document of every route, served from the tracked `schemas/openapi.json` the release builds, never built on a request; `GET /swagger` draws it as a Swagger page."""

import json
from functools import cache
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from starpulse.views.adapters.inbound.api.answering import answer, reading
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.adapters.inbound.compression import Encoded

_DOCUMENT = Path(__file__).parents[4] / "schemas" / "openapi.json"
_SWAGGER = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.35.1"

#: The page holds the viewer's pinned scripts, which the browser checks against their hashes, and one rule that clears the grey boxes.
PAGE = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>StarPulse API</title>
<link rel="stylesheet" href="{_SWAGGER}/swagger-ui.css" integrity="sha384-WlYgdmXYOOBWL5apwjDEZwN+U3HmXSSu5R6V5aGxEcf7z+KuRNwBhoxKVN1i3D5I" crossorigin="anonymous">
<style>.swagger-ui section.models .json-schema-2020-12, .swagger-ui section.models .json-schema-2020-12 button {{ background: none; }}</style>
</head>
<body>
<div id="swagger-ui"></div>
<script src="{_SWAGGER}/swagger-ui-bundle.js" integrity="sha384-J5eKRXKO1KzUTPkO0GRmGH2WEYUg6SSZlufilxvTwI6nmhLumjNWFMby3QQnyobZ" crossorigin="anonymous"></script>
<script>SwaggerUIBundle({{url: "/api/openapi", dom_id: "#swagger-ui"}});</script>
</body>
</html>
"""


def document() -> dict[str, Any]:
    """The document `GET /api/openapi` answers."""
    return json.loads(_DOCUMENT.read_bytes())


@cache
def _built() -> Encoded:
    return Encoded.of(_DOCUMENT.read_bytes())


@reading
def openapi(request: Request) -> Response:
    return answer(request, _built())


async def swagger(request: Request) -> Response:
    return HTMLResponse(PAGE)


routes: list[ApiRoute] = [ReadRoute("/openapi", openapi)]
