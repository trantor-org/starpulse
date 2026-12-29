"""A route of the page's API as FastAPI serves and documents it: the Starlette endpoint of the table, its own middleware, and
a HEAD answered as the GET it follows."""

import json
import re
import threading
from collections.abc import Sequence
from typing import Any, Union

from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from starpulse.contracts.api.declared import (
    REF,
    Op,
    components,
    listed_tags,
    models_of,
    parameters,
    tag,
)
from starpulse.contracts.api.dto.errors import ApiError
from starpulse.contracts.api.dto.v1.shared import ErrorResponse
from starpulse.contracts.api.examples import add_examples
from starpulse.intake.receiving import routes as intake_routes
from starpulse.views.adapters.inbound.api.openapi import SECURITY_SCHEMES, intake_paths
from starpulse.views.adapters.inbound.api.table import Endpoint
from starpulse.views.adapters.inbound.compression import Encoded


def _shim(handler: Endpoint) -> Endpoint:
    """`handler` under a signature FastAPI reads as the request alone: an endpoint's own may name no type for it."""

    async def endpoint(request: Request) -> Response:
        return await handler(request)

    endpoint.__name__, endpoint.__module__ = (
        handler.__name__,
        handler.__module__,
    )  # the route's name and its resource module
    return endpoint


def _documented(method: str, path: str, op: Op) -> dict[str, Any]:
    """The `APIRoute` options that document `op`. None of them changes what the route reads or answers: its endpoint
    reads the request itself and returns a built response."""
    path = path.replace(":path}", "}")
    failed = [model for model in models_of(op.body) if issubclass(model, ApiError)]
    success = [model for model in models_of(op.body) if model not in failed]
    answer = Union[*success] if success else None  # ty: ignore[invalid-type-form]  # none: the route only streams
    responses: dict[int | str, dict[str, Any]] = {}
    for status, media, description, *model in op.extra:
        declared = responses.setdefault(int(status), {"description": description})
        if media == "application/json":
            declared["model"] = model[0] if model else answer
        else:
            declared.setdefault("content", {})[media] = {"schema": {"type": "string"}}
    for group, meaning in (("4XX", "A refusal"), ("5XX", "The server cannot answer")):
        responses[group] = {"description": meaning, "model": ErrorResponse}

    extra: dict[str, Any] = {}
    if listed := parameters(path, op):
        extra["parameters"] = listed
    if op.request is not None:
        media, schema = (
            (op.request, {"type": "object"})
            if isinstance(op.request, str)
            else ("application/json", {"$ref": REF.format(model=op.request.__name__)})
        )
        extra["requestBody"] = {"required": method != "DELETE", "content": {media: {"schema": schema}}}
    return {
        # the lane's board tools are keyed by these names (`agent_tools/serving/openapi_tools.py`)
        "operation_id": f"{method.lower()}_{re.sub(r'\W+', '_', path).strip('_')}",
        "summary": op.summary,
        "description": op.description or None,
        "deprecated": op.deprecated or None,  # an unmarked operation holds no key
        "tags": [tag(path)],
        "status_code": int(op.status[0]),
        "response_model": answer,
        # a class of no media type, so the document holds no JSON 200 beside a stream
        **({} if success else {"response_class": Response}),
        "responses": responses,
        "openapi_extra": extra,
    }


class DocumentedApp(FastAPI):
    """FastAPI, whose document holds the component schemas of what its routes declare as `components` makes them:
    FastAPI's own pass drops a null default and holds no request model, since no endpoint declares one."""

    def __init__(self, *args: Any, **options: Any) -> None:
        super().__init__(*args, **options)
        self.openapi_version = "3.2.0"  # the first version whose tags nest
        self._rendering = threading.Lock()
        self._rendered: Encoded | None = None

    def rendered(self) -> Encoded:
        """The document as `GET /api/openapi` sends it and the web build reads it: built on first use and kept."""
        with self._rendering:
            if self._rendered is None:
                self._rendered = Encoded.of((json.dumps(self.openapi(), indent=2) + "\n").encode())
            return self._rendered

    def openapi(self) -> dict[str, Any]:
        document = super().openapi()
        declared = [route.declared[1] for route in self.routes if isinstance(route, FastRoute) and route.declared]
        declared += [Op(route.summary, request=route.body) for route in intake_routes.ROUTES]
        document["components"] = {"schemas": components(declared), "securitySchemes": SECURITY_SCHEMES}
        document["paths"] |= intake_paths()
        document["tags"] = listed_tags(document["paths"])
        add_examples(document)
        return document


class FastRoute(APIRoute):
    def __init__(
        self,
        path: str,
        handler: Endpoint,
        *,
        op: Op | None = None,
        middleware: Sequence[Middleware] = (),
        **options: Any,
    ) -> None:
        method = next(iter(options["methods"]))
        self.declared = None if op is None else (method, op)
        documented: dict[str, Any] = {"response_model": None} if op is None else _documented(method, path, op)
        super().__init__(path, _shim(handler), **documented, **options)
        for layer, args, kwargs in reversed(middleware):
            self.app = layer(self.app, *args, **kwargs)

    def _heads(self, scope: Scope) -> bool:
        return scope["type"] == "http" and scope["method"] == "HEAD" and "GET" in (self.methods or ())

    def matches(self, scope: Scope) -> tuple[Any, Scope]:
        return super().matches({**scope, "method": "GET"} if self._heads(scope) else scope)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._heads(scope) or scope["method"] in self.methods:
            await self.app(scope, receive, send)
        else:
            allowed = sorted(self.methods | {"HEAD"} if "GET" in self.methods else self.methods)
            raise HTTPException(status_code=405, headers={"Allow": ", ".join(allowed)})
