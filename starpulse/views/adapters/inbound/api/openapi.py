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

#: `info.description`, which the docs page draws as its Introduction.
INTRODUCTION = """\
## What the API does

StarPulse keeps a task board that agents and people work together. This API reads and writes its tasks, incidents,
milestones and docs, the lifecycle machines that move them, the agent sessions that hold them and what they cost. An
intake receiver, on an address of its own, takes the events and webhooks that feed the board.

A write or list filter of `/api/v1` takes a value of a fixed set, and a lane, state, task type or task kind of the
board, in any spelling: case is ignored and each character that is not a letter or digit reads as `_`, so `sign-off`
and `SIGN_OFF` are one value. An answer holds the declared spelling. A run or step status and an action's `outcome`
are taken only as declared, such as `SUCCEEDED`. Free text is kept as sent, and the lanes, types, kinds and compared
values a policy or machine document names are read as written.

An answer may leave out a field that is not `required`: read it as null.

## Authentication

There is no sign-in. The server listens on `127.0.0.1` unless `--host` says otherwise, so expose it only to a network
you trust. A write (`POST`, `PATCH` or `DELETE`) must be `Content-Type: application/json` and carry no `Origin` or the
server's own, and come from a network the `writers` setting names; else it is refused with 403 or 415. A write with no
body names its writer, `operator` or `<harness>:<session>`, in the `X-StarPulse-Writer` header. A session StarPulse
launched sends its key in `X-StarPulse-Agent-Key`: its writes are that session's, never the operator's, and a bad key
is refused with 401. A request with no key that names no writer is the operator's. The intake receiver's CloudEvent
routes take `Authorization: Bearer <producer token>`.

## First request

```bash
curl 'http://127.0.0.1:8766/api/v1/tasks?pageSize=5'
```

## Base URL

Every resource is under `/api/v1` on the server's address, `http://127.0.0.1:8766` by default.

## Pagination

A list takes `pageSize` (50 by default, with a maximum per list) and `pageToken`, and answers `nextPageToken` and
`totalSize`. Send `nextPageToken` back as `pageToken`, with the same `filter`, until it comes back empty.

## Filtering

A list that takes `filter` reads a part of [AIP-160](https://google.aip.dev/160): terms of `<field> <operator> <value>`
joined by `AND` and `OR`, `OR` binding tighter. The operators are `=`, `!=`, `<`, `<=`, `>`, `>=` and `:` (contains).
Quote a value that holds a space. Each list names its fields.

## Concurrent edits

A record that reads with an `etag`, such as a task, is edited by sending that `etag` back. When the record changed
since, the edit is refused with 409 `ABORTED`, so read it again and resend.

## Errors

Every refusal has one shape, [AIP-193](https://google.aip.dev/193)'s:

```json
{"error": {"code": 409, "status": "ABORTED", "message": "...", "details": [{"reason": "...", "metadata": {}}]}}
```

Branch on `reason`; `message` is for a person.

## Event streams

Send `Accept: text/event-stream` to a read that offers it, such as the task list, with `from` set to the `position` the
read answered: each later change arrives as a `next` event. A 410 with reason `REREAD` means that position is no longer
held, so read again. The sessions list streams with `stream=true` instead.
"""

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
    "operationsSorter": "method",
    "customCss": ".markdown td:first-child { white-space: nowrap; }",  # a table's field names stay whole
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
    if route.machines:
        kinds: list[dict[str, Any]] = [
            {"properties": {"machine": {"type": "string"}}, "required": ["machine", "actor"]},
        ]
        if route.types:
            kinds.insert(0, {"properties": {"type": {"enum": list(route.types)}, "machine": {"type": "null"}}})
        schema = {"allOf": [schema, {"anyOf": kinds} if len(kinds) > 1 else kinds[0]]}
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
    if route.machines:  # a producer's CloudEvent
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
