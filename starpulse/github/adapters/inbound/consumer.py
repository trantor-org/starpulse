"""The `events` consumer: each saved delivery that reports a pull request fact becomes one machine event, and one that reports a workflow run
becomes one run event.

`one` settles one delivery on the `Settles` it is given. A delivery is done once the ingest accepts its event (a repeat of the fact is accepted and collapses on the event id),
is retried with a growing wait while the ingest is out of reach or the pull request, or a check's open pull request, is
not yet linked to a task (as while the read model refolds), and is
dead at once when the ingest refuses the event for good.
"""

from typing import Any

from starpulse.github.adapters.inbound.head_checks import HeadChecks
from starpulse.github.adapters.outbound.rest import RateLimited
from starpulse.github.model.events import REFUSED, cloudevent, facts_of, run_event_of
from starpulse.github.ports.events import Entry, Ingest, Links, Settles

__all__ = ["one"]


def _post(queue: Settles, ingest: Ingest, delivery_id: str, events: list[dict[str, Any]]) -> bool:
    for event in events:
        status = ingest.post(event)
        if status != 201:
            queue.fail(
                delivery_id, f"ingest answered {status}" if status else "ingest unreachable", fatal=status in REFUSED
            )
            return False
    queue.complete(delivery_id)
    return True


def one(
    queue: Settles,
    ingest: Ingest,
    links: Links,
    entry: Entry,
    checks: HeadChecks | None = None,
) -> None:
    delivery_id = entry.delivery.delivery_id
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
