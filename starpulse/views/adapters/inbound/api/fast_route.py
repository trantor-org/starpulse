"""A route of the page's API as FastAPI serves and documents it: the Starlette endpoint of the table, its own middleware, and
a HEAD answered as the GET it follows."""

from collections.abc import Sequence
from typing import Any

from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from starpulse.views.adapters.inbound.api.table import Endpoint


def _shim(handler: Endpoint) -> Endpoint:
    """`handler` under a signature FastAPI reads as the request alone: an endpoint's own may name no type for it."""

    async def endpoint(request: Request) -> Response:
        return await handler(request)

    endpoint.__name__, endpoint.__module__ = handler.__name__, handler.__module__  # the route's name and its resource module
    return endpoint


class FastRoute(APIRoute):
    def __init__(self, path: str, handler: Endpoint, *, middleware: Sequence[Middleware] = (), **options: Any) -> None:
        super().__init__(path, _shim(handler), response_model=None, **options)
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
