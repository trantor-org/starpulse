"""The listener's start-up redelivery: GitHub never retries a failed delivery, so a listener that starts asks it to send
again each one it lists as failed since the newest webhook the inbox received, never reaching past GitHub's 3 days."""

import logging

from starpulse.github.adapters.outbound.rest import Client, GitHubError
from starpulse.github.model.reconcile import epoch, redeliveries
from starpulse.github.ports.inbox import Inbox

__all__ = ["WINDOW_S", "redeliver", "redeliver_on_start"]

log = logging.getLogger("starpulse.github")

#: How long GitHub keeps a delivery to redeliver.
WINDOW_S = 3 * 86400
_DELIVERIES = "/app/hook/deliveries?per_page=100"


def redeliver(client: Client, inbox: Inbox, newest: float, now: float) -> int:
    """Asks GitHub to redeliver each GUID whose attempts since `newest` (at most `WINDOW_S` before `now`) were all refused
    and the inbox lacks, and returns how many it asked for. Raises `GitHubError` when the list cannot be read."""
    floor = max(newest, now - WINDOW_S)
    attempts: list[dict] = []
    path: str | None = _DELIVERIES
    while path:
        reply = client("GET", path, None)
        if reply.status != 200:
            raise GitHubError(reply.status, path)
        page = reply.body.get("items", [])
        fresh = [attempt for attempt in page if epoch(attempt["delivered_at"]) > floor]
        attempts += fresh
        path = reply.next if len(fresh) == len(page) else None
    lost = redeliveries(attempts, inbox.known({attempt["guid"] for attempt in attempts}))
    for attempt in lost:
        asked = f"/app/hook/deliveries/{attempt['id']}/attempts"
        if not 200 <= client("POST", asked, None).status < 300:
            log.warning("github start: %s was refused", asked)
    return len(lost)


def redeliver_on_start(client: Client, inbox: Inbox, newest: float, now: float) -> None:
    """One `redeliver`, which leaves one log line with the count requested, or the failure that stopped it."""
    try:
        asked = redeliver(client, inbox, newest, now)
    except Exception:
        log.exception("github start: redelivery failed")
        return
    log.info("github start: requested %d redeliveries", asked)
