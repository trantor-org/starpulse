"""The `pull-request` CONFLICTED and MERGEABLE of a pull request whose mergeability a push to its base moved.

GitHub sends no delivery when a base push makes an open pull request conflict, so the push's pull reads judge each
one it may have moved (`reads.refresh`) and hand the answer here. An answer both the record and its verdict
already hold for its head is no news, so only a change posts, or any answer for a head whose merge was refused; the
event id names the head and the base tip it was judged at, so a retried push collapses on it. While the verdict is
unknown the id also names when it became so: the same head can return at the same tip, and its answer must not collapse
on the one given before the reset. A refused merge's id names the refusal for the same reason.
"""

from collections.abc import Mapping
from typing import Any

from starpulse.contracts.values.pull_values import Conflict
from starpulse.github.adapters.outbound.pull.reads import merge_refused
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
        refused = merge_refused(record)
        if not refused and told and record["mergeable"] == answer and judged[0] == head:
            return
        task = self._links.task_for(record["repo"], record["number"])
        if task is None:
            return
        key = f"{head}@{tip}"
        if verdict is not None and verdict["conflict"] == Conflict.UNKNOWN:
            held = (record["detail"] or {}).get("verdictAt")
            # a record kept with one time for all fields holds a number, as `verdict_said` reads it
            if reset_at := held.get("conflict") if isinstance(held, Mapping) else held:
                key = f"{key}@{reset_at}"
        if refused:
            key = f"{key}@{record['detail']['mergeRefused'][1]}"
        status = self._ingest.post(cloudevent(Fact(EVENTS[answer], record["repo"], record["number"], key), task))
        if status != 201:
            raise OSError(f"{record['repo']}#{record['number']}: the ingest answered {status} to {EVENTS[answer]}")
