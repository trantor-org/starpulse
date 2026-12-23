"""A list's `pageToken`: the place its page ended on and the `filter` it was read with."""

import base64
from typing import Any

from pydantic import TypeAdapter
from pydantic_core import to_json

from starpulse.contracts.api.dto.v1 import InvalidPageToken


def page_token(place: tuple[Any, ...], text: str) -> str:
    """The token of the page that follows `place` in the list `text` filters."""
    return base64.urlsafe_b64encode(to_json((*place, text))).decode()


def page_place[Parts: tuple](token: str, text: str, parts: TypeAdapter[Parts]) -> Parts:
    """The `parts` of `token`, the filter it was read with last; raises its 400 for a token of another filter or of no
    page."""
    try:
        found = parts.validate_json(base64.urlsafe_b64decode(token))
    except ValueError:
        raise InvalidPageToken().refused() from None
    if found[-1] != text:
        raise InvalidPageToken().refused()
    return found
