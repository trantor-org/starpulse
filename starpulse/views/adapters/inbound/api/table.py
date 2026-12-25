"""The route tables' types: each route is a path and the Starlette endpoint that answers it."""

from collections.abc import Awaitable, Callable, Generator
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:  # annotation only
    from starlette.requests import Request as Incoming
    from starlette.responses import Response as Reply

    from starpulse.contracts.api.declared import Op


class Stream(NamedTuple):
    """An open stream: `frames` are the bytes to write, in order, until the client leaves (the caller then closes the
    generator); `release` detaches the stream from the feed once it ends."""

    frames: Generator[bytes]
    release: Callable[[], None]


Endpoint = Callable[["Incoming"], Awaitable["Reply"]]


class ReadRoute(NamedTuple):
    """A GET at `path` (under `/api`), answered by the Starlette endpoint `handler`; `params` are the query names
    the handler reads, the request-duration histogram's shape vocabulary. `op` is what its document says of it, its
    query names being `params`; a route left out of the document has none. A `deprecated` route says so in its answers
    and in the document."""

    path: str
    handler: Endpoint
    params: frozenset[str] = frozenset()
    op: Op | None = None
    deprecated: bool = False


class WriteRoute(NamedTuple):
    """The `methods` at `path` (under `/api`), answered by the Starlette endpoint `handler`; `op` and `deprecated` as
    on `ReadRoute`."""

    path: str
    methods: tuple[str, ...]
    handler: Endpoint
    op: Op | None = None
    deprecated: bool = False


ApiRoute = ReadRoute | WriteRoute
