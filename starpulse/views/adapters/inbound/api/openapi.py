"""`GET /api/openapi`: the OpenAPI document of every route, which the running app builds on first use and keeps (`DocumentedApp.rendered`); `GET /swagger` draws it with Scalar. The intake receiver's routes, which this app
does not serve, are described here from the receiver's table."""

import json
from typing import Any

from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from starpulse.contracts.api.declared import REF
from starpulse.intake.receiving import routes as intake_routes
from starpulse.views.adapters.inbound.api.answering import answer, reading
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute

#: Every Scalar feature that calls another host or offers one of Scalar's own products is off.
_SCALAR = {
    "url": "/api/openapi",
    "forceDarkModeState": "dark",
    "hideDarkModeToggle": True,
    "withDefaultFonts": False,
    "telemetry": False,
    "agent": {"disabled": True},
    "mcp": {"disabled": True},
    "hideOpenInAiLinks": True,
    "hideClientButton": True,
    "showDeveloperTools": "never",
    "proxyUrl": "",
}

#: The web build puts Scalar's bundle at `/scalar.js`. The style is Scalar's dark background, drawn while that bundle loads.
PAGE = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>StarPulse API</title>
<style>html {{ background: #0f0f0f; color-scheme: dark; }}</style>
</head>
<body>
<div id="reference"></div>
<script src="/scalar.js"></script>
<script>Scalar.createApiReference("#reference", {json.dumps(_SCALAR)});</script>
</body>
</html>
"""


_TOKEN = "producerToken"
SECURITY_SCHEMES = {_TOKEN: {"type": "http", "scheme": "bearer"}}

#: The receiver listens on a host and port of its own, so its routes name their own server.
_RECEIVER = {
    "url": "{intake}",
    "description": "The intake receiver, which listens on the `host` and `port` of the `github` adapter's stored "
    "settings, or on port 4318 without that adapter.",
    "variables": {"intake": {"default": f"http://127.0.0.1:{intake_routes.DEFAULT_PORT}"}},
}


def _ingest(route: intake_routes.IntakeRoute) -> dict[str, Any]:
    schema: dict[str, Any] = {"$ref": REF.format(model=route.body.__name__)}
    if route.types:
        machine = {"const": route.machine} if route.machine else {"type": "null"}
        fixed: dict[str, Any] = {"properties": {"type": {"enum": list(route.types)}, "machine": machine}}
        if route.machine:
            fixed["required"] = ["machine"]
        schema = {"allOf": [schema, fixed]}
    operation: dict[str, Any] = {
        "tags": ["intake"],
        "operationId": f"post_ingest_{route.adapter}",
        "summary": route.summary,
        "description": route.description,
        "requestBody": {"required": True, "content": {route.media: {"schema": schema}}},
        "responses": {str(status): {"description": meaning} for status, meaning in sorted(route.answers.items())},
    }
    if route.headers:
        operation["parameters"] = [
            {"name": name, "in": "header", "required": True, "description": meaning, "schema": {"type": "string"}}
            for name, meaning in route.headers.items()
        ]
    if route.types:  # a producer's CloudEvent
        operation["security"] = [{_TOKEN: []}]
    return operation


def intake_paths() -> dict[str, Any]:
    """The document's path item of each route of the intake receiver."""
    return {route.path: {"servers": [_RECEIVER], "post": _ingest(route)} for route in intake_routes.ROUTES}


@reading
def openapi(request: Request) -> Response:
    return answer(request, request.app.rendered())


async def swagger(request: Request) -> Response:
    return HTMLResponse(PAGE)


routes: list[ApiRoute] = [ReadRoute("/openapi", openapi)]
