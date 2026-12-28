"""The port the reads keep their cursors through; the bucket they live in is `event_log.state.bucket.Bucket`."""

from typing import Protocol

from starpulse.github.model.cursor import Cursor

__all__ = ["Cursors"]


class Cursors(Protocol):
    """The reads' cursor and ETag of each name."""

    def get(self, name: str) -> Cursor | None: ...

    def put(self, name: str, cursor: Cursor) -> None: ...
