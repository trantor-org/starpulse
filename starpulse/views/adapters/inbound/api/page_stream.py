"""What a page follows, on one connection.

A browser opens six HTTP/1.1 connections to an origin, so tabs that each hold a stream for the health, the Task changes
and the sessions soon leave none to read with on a cleartext port.
"""

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.dto.requests import StreamRequest
from starpulse.views.adapters.inbound.api import board, sessions
from starpulse.views.adapters.inbound.api.answering import query, seams
from starpulse.views.application.commands.guard import checked_query

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def followed(
    request: Request,
    changes_from: Callable[[Api, int], Callable[[int, str, dict], bytes | None]],
    session: Callable[[dict], str],
    account: Callable[[dict], str],
) -> Response:
    """The one stream a page follows, its Task changes past `from` sent as `changes_from` renders them, each session
    as `session` does and each account as `account` does."""
    api = seams(request)
    asked = checked_query(StreamRequest, query(request))
    kept = api.services.accounts
    return api.streams.combined(
        request,
        asked.from_,
        board.rendered_health,
        changes_from(api, asked.from_),
        session,
        partial(sessions.rows, api, None) if asked.sessions else None,
        account,
        kept.records if kept and asked.accounts else None,
    )
