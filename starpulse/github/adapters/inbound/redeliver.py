"""Redelivery: GitHub never retries a failed delivery, so StarPulse asks it to send each again, at a start and as later
deliveries arrive. GitHub's record is the only one either trusts.

A start asks for every delivery listed with no 2xx attempt, within GitHub's 3 days. A newer delivery proves nothing
about an older one, so none moves the start of that window. Only a pass that finishes moves it, and its start is kept
in the `github` NATS bucket: the next start reads back to the last finished pass's start, so a reload that kills a pass
costs the next one nothing it had. An arriving delivery (`RedeliverOnArrival`) asks for those that failed since the last
check, so one lost while the receiver runs waits for the next delivery, not for the next start."""

import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from functools import partial

from starpulse.event_log.state.bucket import Bucket
from starpulse.github.adapters.outbound.app_jwt import app_jwt
from starpulse.github.adapters.outbound.rest import Client, GitHubError, connect_client
from starpulse.github.model.reconcile import epoch, redeliveries

__all__ = ["GAP_S", "SETTLE_S", "WINDOW_S", "RedeliverOnArrival", "app_client", "redeliver", "redeliver_on_start"]

log = logging.getLogger("starpulse.github")

#: How long GitHub keeps a delivery to redeliver.
WINDOW_S = 3 * 86400
#: How far before the last finished pass's start the next one reads, for a delivery GitHub stamped just before it.
MARGIN_S = 3600
#: The least seconds between two checks an arriving delivery starts.
GAP_S = 60.0
#: How old a delivery is before a check judges it: GitHub gives up on one after 10 s and lists the failure within a second.
SETTLE_S = 15.0
_PASS = "redelivery"
_DELIVERIES = "/app/hook/deliveries?per_page=100"
_FAILED = f"{_DELIVERIES}&status=failure"


def app_client(env: str) -> Client:
    """The client redelivery asks GitHub with, its token read from the environment variable `env` at each call."""
    return connect_client(lambda: os.environ.get(env), app_jwt, caller="redeliver")


def _pages(client: Client, path: str | None = _DELIVERIES) -> Iterator[list[dict]]:
    while path:
        reply = client("GET", path, None)
        if reply.status != 200:
            raise GitHubError(reply.status, path)
        yield reply.body.get("items", [])
        path = reply.next


def _ask(client: Client, lost: list[dict]) -> bool:
    """Ask GitHub to redeliver each of `lost`; whether it took every request."""
    taken = True
    for attempt in lost:
        asked = f"/app/hook/deliveries/{attempt['id']}/attempts"
        if not 200 <= client("POST", asked, None).status < 300:
            log.warning("github redelivery: %s was refused", asked)
            taken = False
    return taken


def redeliver(client: Client, cursor: Bucket, now: float) -> int:
    """Asks GitHub to redeliver each GUID with no 2xx attempt since the floor, and returns how many it asked for. The floor is `MARGIN_S` before the last finished pass's `now`, never earlier than
    `WINDOW_S` before this one's; a pass whose every request was accepted stores its `now` as the next floor's base. Raises
    `GitHubError` when the list cannot be read; a refused request, like that, leaves the floor where it was."""
    floor = now - WINDOW_S
    if last := cursor.get(_PASS):
        floor = max(floor, epoch(last.decode()) - MARGIN_S)
    attempts: list[dict] = []
    for page in _pages(client):
        fresh = [attempt for attempt in page if epoch(attempt["delivered_at"]) > floor]
        attempts += fresh
        if len(fresh) < len(page):
            break
    lost = redeliveries(attempts)
    if _ask(client, lost):
        cursor.put(_PASS, datetime.fromtimestamp(now, UTC).isoformat().encode())
    return len(lost)


def redeliver_on_start(client: Client, cursor: Bucket, now: float) -> None:
    """One `redeliver`, which leaves one log line with the count requested, or the failure that stopped it."""
    try:
        asked = redeliver(client, cursor, now)
    except Exception:
        log.exception("github start: redelivery failed")
        return
    log.info("github start: requested %d redeliveries", asked)


def _thread(check: Callable[[], None]) -> None:
    threading.Thread(target=check, name="github-redeliver-arrival", daemon=True).start()


class RedeliverOnArrival:
    """Called as each delivery arrives: at most once per `GAP_S`, and off the caller's thread, it asks GitHub to redeliver
    those that failed since the last check. It asks for a first attempt only, so a delivery the receiver refuses every time
    is not sent round again and again: a redelivery that fails, or a request GitHub refuses, waits for the next start."""

    def __init__(
        self,
        client: Client,
        clock: Callable[[], float] = time.time,
        spawn: Callable[[Callable[[], None]], None] = _thread,
    ) -> None:
        self._client, self._clock, self._spawn = client, clock, spawn
        started = clock()
        self._floor, self._due = started - SETTLE_S, started + GAP_S
        self._checking = threading.Lock()

    def __call__(self) -> None:
        if not self._checking.acquire(blocking=False):
            return
        if (now := self._clock()) < self._due:
            self._checking.release()
            return
        self._due = now + GAP_S
        self._spawn(partial(self._check, now - SETTLE_S))

    def _check(self, until: float) -> None:
        try:
            lost: list[dict] = []
            for page in _pages(self._client, _FAILED):
                fresh = [attempt for attempt in page if epoch(attempt["delivered_at"]) > self._floor]
                lost += [a for a in fresh if epoch(a["delivered_at"]) <= until and not a["redelivery"]]
                if len(fresh) < len(page):
                    break
            self._floor = until
            _ask(self._client, lost)
            if lost:
                log.info("github arrival: requested %d redeliveries", len(lost))
        except Exception:
            log.exception("github arrival: redelivery failed")
        finally:
            self._checking.release()
