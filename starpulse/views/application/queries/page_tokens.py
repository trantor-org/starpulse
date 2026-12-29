"""A list's `pageToken`: the place its page ended on and the `filter` it was read with."""

import base64
from collections.abc import Sequence
from typing import Any

from pydantic import TypeAdapter
from pydantic_core import to_json

from starpulse.contracts.api.dto.v1.shared import InvalidPageToken

#: A place in a list ordered by one name, and in one ordered by a number then an id, each with its filter.
NAMED = TypeAdapter(tuple[str, str])
NUMBERED = TypeAdapter(tuple[int, str, str])


def following_of[Item](
    placed: Sequence[tuple[tuple[Any, ...], Item]], size: int, token: str, text: str, parts: TypeAdapter
) -> tuple[list[Item], str]:
    """The `size` items of `placed`, ordered by place, that follow `token`'s place, and the token of the page after."""
    after = page_place(token, text, parts)[:-1] if token else None
    rest = [each for each in placed if after is None or each[0] > after]
    page = rest[:size]
    following = page_token(page[-1][0], text) if len(rest) > len(page) else ""
    return [item for _, item in page], following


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
