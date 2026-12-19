"""The `pull-request` CONFLICTED and MERGEABLE of a pull request whose mergeability a push to its base moved.

GitHub sends no delivery when a base push makes an open pull request conflict, so the push's pull reads judge each
one it may have moved (`pull_reads.refresh`) and hand the answer here. An answer both the record and its verdict
already hold for its head is no news, so only a change posts; the event id names the head and the base tip it was judged
at, so a retried push collapses on it.
"""

from collections.abc import Mapping
from typing import Any

from starpulse.github.model.events import Fact, cloudevent
from starpulse.github.model.verdict import CONFLICTS
from starpulse.github.ports.events import Ingest, Links

__all__ = ["Conflicts"]

#: GitHub's answer, as the machine event it is.
EVENTS = {"CONFLICTING": "CONFLICTED", "MERGEABLE": "MERGEABLE"}


class Conflicts:
    """Posts, for a pull request linked to a task, the event of its new mergeability. A refused or unreachable ingest
    raises, so the read is retried with the record still holding the old answer."""

    def __init__(self, ingest: Ingest, links: Links) -> None:
        self._ingest, self._links = ingest, links

    def __call__(self, record: Mapping[str, Any], answer: str, tip: str) -> None:
        head = record["headRefOid"]
        judged = (record["detail"] or {}).get("mergeableAt") or [None]
        if answer not in EVENTS:
            return
        verdict = record.get("said")  # none: the verdict is read off `mergeable`
        told = verdict is None or verdict["conflict"] == CONFLICTS[answer]
        if told and record["mergeable"] == answer and judged[0] == head:
            return
        task = self._links.task_for(record["repo"], record["number"])
        if task is None:
            return
        status = self._ingest.post(
            cloudevent(Fact(EVENTS[answer], record["repo"], record["number"], f"{head}@{tip}"), task)
        )
        if status != 201:
            raise OSError(f"{record['repo']}#{record['number']}: the ingest answered {status} to {EVENTS[answer]}")
