"""The listener's start-up redelivery: GitHub never retries a failed delivery, so a listener that starts asks it to send
again each one it lists as failed and the inbox lacks, within GitHub's 3 days. A newer saved delivery proves nothing about
an older one, so no saved delivery moves the start of that window. Only a pass that finishes moves it: the next
start reads back to the last finished pass's start, so a reload that kills a pass costs the next one nothing it had."""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime

from starpulse.github.adapters.outbound.cursors import Cursor, SqlCursors
from starpulse.github.adapters.outbound.rest import Client, GitHubError
from starpulse.github.model.reconcile import epoch, redeliveries
from starpulse.github.ports.inbox import Inbox

__all__ = ["WINDOW_S", "attempts_at", "redeliver", "redeliver_on_start"]

log = logging.getLogger("starpulse.github")

#: How long GitHub keeps a delivery to redeliver.
WINDOW_S = 3 * 86400
#: How far before the last finished pass's start the next one reads, for a delivery GitHub stamped just before it.
MARGIN_S = 3600
_PASS = "redelivery"
_DELIVERIES = "/app/hook/deliveries?per_page=100"


def _pages(client: Client) -> Iterator[list[dict]]:
    path: str | None = _DELIVERIES
    while path:
        reply = client("GET", path, None)
        if reply.status != 200:
            raise GitHubError(reply.status, path)
        yield reply.body.get("items", [])
        path = reply.next


def redeliver(client: Client, inbox: Inbox, cursors: SqlCursors, now: float) -> int:
    """Asks GitHub to redeliver each GUID whose attempts since the floor were all refused and the inbox lacks, and
    returns how many it asked for. The floor is `MARGIN_S` before the last finished pass's `now`, never earlier than
    `WINDOW_S` before this one's; a pass whose every request was accepted stores its `now` as the next floor's base. Raises
    `GitHubError` when the list cannot be read; a refused request, like that, leaves the floor where it was."""
    floor = now - WINDOW_S
    if last := cursors.get(_PASS):
        floor = max(floor, epoch(last.value) - MARGIN_S)
    attempts: list[dict] = []
    for page in _pages(client):
        fresh = [attempt for attempt in page if epoch(attempt["delivered_at"]) > floor]
        attempts += fresh
        if len(fresh) < len(page):
            break
    lost = redeliveries(attempts, inbox.known({attempt["guid"] for attempt in attempts}))
    refused = False
    for attempt in lost:
        asked = f"/app/hook/deliveries/{attempt['id']}/attempts"
        if not 200 <= client("POST", asked, None).status < 300:
            log.warning("github start: %s was refused", asked)
            refused = True
    if not refused:
        cursors.put(_PASS, Cursor(datetime.fromtimestamp(now, UTC).isoformat()))
    return len(lost)


def attempts_at(client: Client, guid: str, made_at: float) -> list[dict]:
    """GitHub's listed attempts at delivery `guid`, which it made at `made_at`: the log is newest first, so the read stops at
    the first page that reaches back past it. Raises `GitHubError` when a page cannot be read."""
    found: list[dict] = []
    for page in _pages(client):
        found += [attempt for attempt in page if attempt["guid"] == guid]
        if not page or epoch(page[-1]["delivered_at"]) <= made_at:
            break
    return found


def redeliver_on_start(client: Client, inbox: Inbox, cursors: SqlCursors, now: float) -> None:
    """One `redeliver`, which leaves one log line with the count requested, or the failure that stopped it."""
    try:
        asked = redeliver(client, inbox, cursors, now)
    except Exception:
        log.exception("github start: redelivery failed")
        return
    log.info("github start: requested %d redeliveries", asked)
