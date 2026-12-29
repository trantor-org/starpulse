"""The GitHub adapter on the shared receiver's port: a signed delivery reaches the `events`, `pulls` and `pull-reads`
consumers from `intake.github.>`, each as a durable consumer of its own.

`verify` is the listener's `admit` (signature, event and repository allowlists); the consumers are the inbox consumers'
handlers, one delivery at a time. The core owns what the queue did: a failed apply is delivered again after
`retry.delay_s` and dead-lettered at `retry.attempts`: 40 attempts, 30 seconds
apart. A pull request's close is written to its record even when only archived or finished tasks link it, and wakes
nothing. Any other delivery about one pull request that no open task links is dropped before any consumer reads it (`events` only forgets what `HeadChecks` read of
its head): nothing is stored, retried or logged, and the pull request's next delivery after a task links it writes its record (the task actor's `pull_reader` reads one that
gets none, and a policy that asks for its changed files reads those). A delivery waits no `SETTLE_S` window
and merges with no burst, so each push reads its own paths, and a quota spent is an ordinary failed attempt, not a
deferral.
"""

import json
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

from sqlalchemy import Engine, Table

from starpulse.github.adapters.inbound.consumer import one
from starpulse.github.adapters.inbound.github_route import GitHubRoute
from starpulse.github.adapters.inbound.head_checks import HeadChecks
from starpulse.github.adapters.inbound.pull.deliveries import HANDLED as PULLS_HANDLED
from starpulse.github.adapters.inbound.pull.deliveries import apply as write
from starpulse.github.adapters.inbound.pull.deliveries import handle, note_merges, read
from starpulse.github.adapters.inbound.pull.facts import Kept, unkept
from starpulse.github.adapters.outbound.pull.conflicts import Conflicts
from starpulse.github.adapters.outbound.pull.reads import PULL_READS, READ_EVENTS, PullReads
from starpulse.github.adapters.outbound.pull.threads import Threads
from starpulse.github.model import delivery as github
from starpulse.github.model.events import HANDLED as EVENTS_HANDLED
from starpulse.github.ports.events import Entry, EveryLink, Ingest
from starpulse.intake.receiving.port import Event, PermanentError, RetryPolicy
from starpulse.pulls.ports.stored_pulls import DeliveredPulls

__all__ = ["GitHubAdapter", "consumer_types", "external_types"]


def external_types(names: Sequence[str]) -> dict[str, list[str]]:
    """The consumers another process pulls (`external_consumers`), to the event types each reads: every event the adapter
    accepts. StarPulse creates them with the others and never runs them, so the stream keeps a delivery until that process acked it."""
    return {name: sorted(github.EVENTS) for name in names}


class _Failed(Exception):
    """An attempt the core delivers again."""


class _Settle:
    """The queue `one` reports to, as the core's outcomes: done and skipped return, a failed attempt raises."""

    def complete(self, delivery_id: str) -> None:
        """Nothing to record: the core acks the message once `apply` returns."""

    def skip(self, delivery_id: str, reason: str) -> None:
        """Nothing to record, as for `complete`."""

    def defer(self, delivery_id: str, error: str, until: float) -> None:
        raise _Failed(error)

    def fail(self, delivery_id: str, error: str, *, fatal: bool = False) -> str:
        if fatal:
            raise PermanentError(error)
        raise _Failed(error)


def _kinds(handled: Sequence[str | tuple[str, str]]) -> list[str]:
    return sorted({kind if isinstance(kind, str) else kind[0] for kind in handled})


def consumer_types(reads: bool) -> dict[str, list[str]]:
    """Each durable consumer StarPulse runs for the adapter, to the event types it reads; `pull-reads` only with `reads`."""
    return {
        "events": _kinds(EVENTS_HANDLED),
        "pulls": _kinds(PULLS_HANDLED),
        **({"pull-reads": sorted(READ_EVENTS)} if reads else {}),
    }


#: The events that name one pull request, as `pull_request.number`: the pull request itself and its review threads.
_ONE_PULL = frozenset({"pull_request", "pull_request_review_comment", "pull_request_review_thread"})


def _number(event: Event) -> int | None:
    """The number of the one pull request the delivery names, None for a delivery about no single pull request (a push,
    a workflow run, a check)."""
    pull = event.data.get("pull_request") if event.type in _ONE_PULL and isinstance(event.data, dict) else None
    number = pull.get("number") if isinstance(pull, dict) else None
    return number if isinstance(number, int) and not isinstance(number, bool) else None


def _reads_files(delivery: github.Delivery) -> bool:
    if delivery.action != "edited":
        return delivery.action in PULL_READS
    return "base" in (json.loads(delivery.body).get("changes") or {})


def _delivery(event: Event) -> github.Delivery:
    data = event.data
    if not isinstance(data, dict):
        raise PermanentError(f"{event.id} is no JSON object")
    return github.Delivery(
        event.id, event.type, str(data.get("action") or ""), event.subject, json.dumps(data).encode()
    )


class GitHubAdapter(GitHubRoute):
    """GitHub's webhook deliveries at `/ingest/github`, cut to the paths `KEEPS` declares. `settings` and `secret` are the listener's: the allowlists and
    the App's webhook secret. The consumers' collaborators are the inbox consumers': `ingest` and `links` for the machine
    events (`checks` for a head's rollup), `pulls` for the pull request records (`merged` and `checked` tell the task actor
    of a merge and a finished main checks run, `kept` names a base's required checks), `arrived` is called as each signed
    delivery arrives and must not block, and `reads` for the reads of a pull request and a push, whose mergeability of an open pull request is posted as its
    CONFLICTED or MERGEABLE; without `reads` there is no `pull-reads` consumer. `labelled` is told each label added to
    or removed from a pull request a task links."""

    tables: Sequence[Table] = ()
    keys: Mapping[str, Sequence[str]] = {}
    retry = RetryPolicy(attempts=40, delay_s=30.0)

    def __init__(
        self,
        settings: github.GitHub,
        secret: bytes,
        ingest: Ingest,
        links: EveryLink,
        pulls: DeliveredPulls,
        *,
        reads: PullReads | None = None,
        checks: HeadChecks | None = None,
        merged: Callable[[float], None] | None = None,
        checked: Callable[[], None] | None = None,
        kept: Kept = unkept,
        arrived: Callable[[], None] | None = None,
        labelled: Callable[[str, int, str, bool], None] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(settings, secret, arrived)
        self._ingest, self._links, self._pulls, self._reads, self._checks = ingest, links, pulls, reads, checks
        self._merged, self._checked, self._kept, self._clock = merged, checked, kept, clock
        self._labelled = labelled
        # `events` and `pull-reads` run on their own threads and share `checks`: a rollup is planned, posted and settled
        # whole, or one planned under an older required set lands after the failing one
        self._rollups = threading.Lock()
        self._conflicts, self._threads = Conflicts(ingest, links), Threads(ingest, links, pulls)
        self.consumers: Mapping[str, Sequence[str]] = consumer_types(reads is not None)
        self.external: Mapping[str, Sequence[str]] = external_types(settings.external_consumers)

    def _label(self, delivery: github.Delivery, event: Event) -> None:
        if self._labelled is None or delivery.event != "pull_request":
            return
        if delivery.action not in ("labeled", "unlabeled"):
            return
        data: Any = event.data
        number, name = data["pull_request"]["number"], data["label"]["name"]
        self._labelled(delivery.repository, number, name, delivery.action == "labeled")

    def _turned_failing(
        self,
        checks: HeadChecks,
        key: str,
        record: dict[str, Any],
        head: str,
        required: frozenset[str],
        results: Mapping[str, str],
    ) -> None:
        """Post the rollup a ruleset delivery turned failing; a refused ingest raises, so the delivery is read again."""
        repository, number = record["repo"], record["number"]
        if (task := self._links.task_for(repository, number)) is None:
            return
        pull = repository, number, record["baseRefName"]
        with self._rollups:
            plan = checks.turned_failing(task, pull, head, required, results, key)
            for rolled in plan.events:
                if (status := self._ingest.post(rolled)) != 201:
                    raise OSError(f"{repository}#{number}: the ingest answered {status} to {rolled['type']}")
            plan.settle()

    def apply(self, consumer: str, event: Event, store: Engine) -> None:
        delivery = _delivery(event)
        if (number := _number(event)) is not None and self._links.task_for(delivery.repository, number) is None:
            if consumer == "events" and self._checks:  # a check read before the opening may have kept "no pull request"
                with self._rollups:
                    self._checks.forget(delivery.event, delivery.body)
            closed = (delivery.event, delivery.action) == ("pull_request", "closed")
            if consumer == "pulls" and closed and self._links.linked(delivery.repository, number):
                write(self._pulls, delivery, self._clock())  # only archived or finished tasks link it: none to wake
            return
        if consumer != "pulls":  # `handle` notes its own; either of the others can land the merge first
            note_merges(self._pulls, delivery, self._clock())
        if consumer == "events":
            entry = Entry(delivery, event.attempt, self._clock())
            with self._rollups:
                one(_Settle(), self._ingest, self._links, entry, self._checks)
        elif consumer == "pulls":
            handle(self._pulls, delivery, self._clock(), self._clock, self._merged, self._checked, self._kept)
            self._threads(delivery)
            self._label(delivery, event)
        elif self._reads is not None and (delivery.event != "pull_request" or _reads_files(delivery)):
            read(
                self._pulls,
                self._reads,
                delivery,
                self._clock(),
                self._clock,
                judged=self._conflicts,
                head_required=self._settings.required_of_head,
                failed=partial(self._turned_failing, self._checks, delivery.delivery_id) if self._checks else None,
            )
