"""How far a GitHub read has got."""

from dataclasses import dataclass

__all__ = ["Cursor"]


@dataclass(frozen=True)
class Cursor:
    """An ISO timestamp, and the ETag of the first page that read it."""

    value: str
    etag: str | None = None
