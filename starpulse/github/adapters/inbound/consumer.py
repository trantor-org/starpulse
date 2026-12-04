"""The `events` consumer: each saved delivery that reports a pull request fact becomes one machine event, and one that reports a workflow run
becomes one run event.

`consume` makes one pass over the deliveries due; `run` repeats it on each commit to the store until it is told to stop.
A delivery is done once the ingest accepts its event (a repeat of the fact is accepted and collapses on the event id),
is retried with a growing wait while the ingest is out of reach or the pull request, or a check's open pull request, is
not yet linked to a task (as while the read model refolds), and is
dead at once when the ingest refuses the event for good.
"""

import logging
import os
import threading
from collections.abc import Callable
from itertools import batched
from typing import Any

from sqlalchemy.engine import Engine

from starpulse.github.adapters.inbound.head_checks import MACHINE as CHECKS_MACHINE
from starpulse.github.adapters.inbound.head_checks import HeadChecks, UnreadChecks
from starpulse.github.adapters.outbound.head_reader import GitHubReader
from starpulse.github.adapters.outbound.queue import SqlQueue
from starpulse.github.adapters.outbound.rest import RateLimited, connect
from starpulse.github.model.events import CONSUMER, HANDLED, REFUSED, cloudevent, facts_of, run_event_of
from starpulse.github.ports.events import Entry, Ingest, Links, OpenWake, Published, Queue, Stop, Wake

__all__ = ["consume", "follow", "run", "start"]

logger = logging.getLogger(__name__)

RETRY_S = 1.0
FALLBACK_S = 3600.0
#: How many deliveries' outcomes one transaction records: a worker replaced mid-pass replays at most these.
RECORD_EVERY = 10


def _post(queue: Queue, ingest: Ingest, delivery_id: str, events: list[dict[str, Any]]) -> bool:
    for event in events:
        status = ingest.post(event)
        if status != 201:
            queue.fail(
                delivery_id, f"ingest answered {status}" if status else "ingest unreachable", fatal=status in REFUSED
            )
            return False
    queue.complete(delivery_id)
    return True


def _one(
    queue: Queue,
    ingest: Ingest,
    links: Links,
    entry: Entry,
    checks: HeadChecks | UnreadChecks | None = None,
    resync: Callable[[str, bytes], None] | None = None,
) -> None:
    delivery_id = entry.delivery.delivery_id
    if resync is not None:
        resync(entry.delivery.event, entry.delivery.body)
    run = run_event_of(entry.delivery.event, entry.delivery.body)
    if run is not None:
        _post(queue, ingest, delivery_id, [run])
        return
    facts = facts_of(entry.delivery.event, entry.delivery.body)
    planned = None
    if checks is not None:
        try:
            planned = checks.plan(entry.delivery.event, entry.delivery.body, links)
        except RateLimited as exc:  # the quota is spent: no attempt is spent, and no read is made until it resets
            queue.defer(delivery_id, f"github rate limited: {exc}", exc.until)
            return
        except OSError as exc:  # GitHub refused a read the rollup needs: retried, nothing posted
            queue.fail(delivery_id, f"github read failed: {exc}")
            return
        facts = [fact for fact in facts if fact.event != "CHECKS_PASSED"]  # a suite's success is not the required set's
    extra = planned.events if planned else []
    bots = bool(facts) and all(fact.bot for fact in facts)
    if bots:
        facts = []
    if not facts and not extra and (bots or not (planned and planned.unlinked)):
        queue.skip(delivery_id, "no-task" if bots else "no-fact")
        return
    tasks = [(fact, links.task_for(fact.repository, fact.number)) for fact in facts]
    linked = [(fact, task) for fact, task in tasks if task is not None]
    if not linked and not extra:
        queue.fail(delivery_id, "no-task", exhausted="skipped")
        return
    if _post(queue, ingest, delivery_id, [cloudevent(fact, task) for fact, task in linked] + extra) and planned:
        planned.settle()


def consume(
    queue: Queue,
    ingest: Ingest,
    links: Links,
    checks: HeadChecks | UnreadChecks | None = None,
    resync: Callable[[str, bytes], None] | None = None,
) -> None:
    """Try each delivery due now once, then return; the pass records its outcomes `RECORD_EVERY` deliveries to a transaction."""
    for entries in batched(queue.claim(), RECORD_EVERY, strict=False):
        with queue.batch():
            for entry in entries:
                try:
                    _one(queue, ingest, links, entry, checks, resync)
                except Exception:
                    logger.exception("github events: %s", entry.delivery.delivery_id)
                    queue.fail(entry.delivery.delivery_id, "consumer error")


def run(
    queue: Queue,
    ingest: Ingest,
    links: Links,
    stop: Stop,
    wake: Wake | None,
    checks: HeadChecks | UnreadChecks | None = None,
    resync: Callable[[str, bytes], None] | None = None,
) -> None:
    """Consume once, then again whenever the inbox signal moves (`wake`) or a retry falls due, until `stop` is set."""
    follow(queue, stop, wake, lambda: consume(queue, ingest, links, checks, resync), "github events")


def follow(queue: Queue, stop: Stop, wake: Wake | None, step: Callable[[], None], name: str) -> None:
    """Call `step` once, then again whenever the inbox signal moves (`wake`) or a retry of `queue` falls due, until `stop`
    is set. `name` prefixes the log lines of the consumer.

    The signal moves on a new inbox row or a change of the earliest pending due time, so a commit that touched neither
    wakes no look, and a look reads without the write lock. A pass runs only when `queue.look` shows a newer inbox row
    than the last pass saw, or a delivery due now. Without a wake (a Postgres store, or a log with no file) no commit
    announces a row, so every wake runs a pass, one each `FALLBACK_S` or sooner when a retry falls due, and it says so
    once."""
    if wake is None:
        logger.warning("%s: no signal on the inbox; consuming every %ss", name, FALLBACK_S)
    seen = None
    while not stop.is_set():
        moved = wake.version() if wake else 0  # read before the look, so a commit during the pass wakes the next wait
        timeout = None if wake else FALLBACK_S
        try:
            head, due = queue.look()
            if wake is None or head != seen or due == 0:
                seen = head  # read before the pass, so a row saved during it runs the next
                step()
                due = queue.due_in()
            if due is not None:
                timeout = due if timeout is None else min(timeout, due)
        except Exception:
            logger.exception("%s: pass failed", name)
            seen, timeout = None, RETRY_S
        if wake:
            wake.wait(moved, stop, timeout)
        else:
            stop.wait(timeout)


def start(
    config: Any,
    stop: Stop,
    engine: Engine,
    ingest: Ingest,
    links: Links,
    open_wake: OpenWake,
    resync: Callable[[str, bytes], None] | None = None,
    published: Published = lambda *_: None,
) -> Callable[[], None]:
    """The `github-events` context: consume the inbox in the main store `engine` opens on a thread until `stop` is set; the store's owner disposes `engine`. The listener's
    container holds no producer token, so this runs apart from it, over the same store, with the `ingest` that holds it.

    The redelivery of failed deliveries runs at the listener's start and the retention purge (`starpulse github purge`) a daily command job, not a thread here. When the `github` producer may write
    the `pr-checks` machine it also publishes each check delivery and its head's rollup (`HeadChecks`), reading GitHub
    with `GITHUB_TOKEN` or `GH_TOKEN`, as the pull request adapter does; with neither set it reads and publishes none.

    `resync`, when given, sees each delivery's event and body before its facts are read: the runtime root passes the runs
    context's `Resync`, which turns a Woodpecker `status` into a `runs:resync` (`github` sits below `runs` and `event_log`).
    `published` reads back the last rollup published for a pull request, which `HeadChecks` forgets on a reload.

    Returns the context's reload, which has nothing to re-read."""
    if config.github is None:
        raise ValueError("no [github] table in the config")
    queue = SqlQueue(engine, CONSUMER, only=HANDLED)
    publishes_checks = any(CHECKS_MACHINE in p.machines for p in config.producers if p.name == "github")
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    checks: HeadChecks | UnreadChecks | None = None
    if publishes_checks:
        checks = (
            HeadChecks(GitHubReader(connect(token, caller="consumer")), published=published)
            if token
            else UnreadChecks()
        )

    wake = open_wake(queue.signal) if engine.dialect.name == "sqlite" else None

    def work() -> None:
        run(queue, ingest, links, stop, wake, checks, resync)

    threading.Thread(target=work, name="github-events", daemon=True).start()
    return lambda: None
