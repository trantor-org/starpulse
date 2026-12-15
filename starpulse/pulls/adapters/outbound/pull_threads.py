"""The `github-pull-request` THREADS_CHANGED of a pull request a review comment arrived on.

The pulls consumer keeps the unresolved threads from the deliveries themselves, so the event carries the stored count.
Its id names the delivery, so a delivery read again collapses on it.
"""

import json
from typing import Any

from starpulse.github.model.delivery import Delivery
from starpulse.github.model.events import Fact, cloudevent
from starpulse.github.ports.events import Ingest, Links

__all__ = ["Threads"]


class Threads:
    """Posts it for a pull request linked to a task. A resolve posts nothing: the holder resolves its own threads, and
    the event wakes it. A refused or unreachable ingest raises, so the delivery is read again."""

    def __init__(self, ingest: Ingest, links: Links, pulls: Any) -> None:
        self._ingest, self._links, self._pulls = ingest, links, pulls

    def __call__(self, delivery: Delivery) -> None:
        if delivery.event != "pull_request_review_comment":
            return
        number = json.loads(delivery.body)["pull_request"]["number"]
        records = self._pulls.find(delivery.repository, number)
        task = self._links.task_for(delivery.repository, number) if records else None
        if task is None:
            return
        event = cloudevent(Fact("THREADS_CHANGED", delivery.repository, number, delivery.delivery_id), task)
        event["data"]["unresolved"] = records[0]["threads"]
        if (status := self._ingest.post(event)) != 201:
            raise OSError(f"{delivery.repository}#{number}: the ingest answered {status} to THREADS_CHANGED")
