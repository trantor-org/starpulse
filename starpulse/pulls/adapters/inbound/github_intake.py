"""The GitHub adapter on the shared receiver's port: a signed delivery reaches the `events`, `pulls` and `pull-reads`
consumers from `intake.github.>`, each as a durable consumer of its own.

`verify` is the listener's `admit` (signature, event and repository allowlists); the consumers are the inbox consumers'
handlers, one delivery at a time. The core owns what the queue did: a failed apply is delivered again after
`retry.delay_s` and dead-lettered at `retry.attempts`, which is the old budget of ten attempts backing off to five
minutes; a pull request still unlinked is skipped sooner, at `unlinked_attempts`. A delivery waits no `SETTLE_S` window
and merges with no burst, so each push reads its own paths, and a quota spent is an ordinary failed attempt, not a
deferral.
"""

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence

from sqlalchemy import Engine, Table

from starpulse.github.adapters.inbound.consumer import one
from starpulse.github.adapters.inbound.head_checks import HeadChecks
from starpulse.github.model import delivery as github
from starpulse.github.model.events import HANDLED as EVENTS_HANDLED
from starpulse.github.ports.events import Entry, Ingest, Links
from starpulse.intake.port import Delivery, Event, PermanentError, Refusal, RetryPolicy
from starpulse.pulls.adapters.inbound.pull_deliveries import HANDLED as PULLS_HANDLED
from starpulse.pulls.adapters.inbound.pull_deliveries import handle, note_merges, read
from starpulse.pulls.adapters.inbound.pull_facts import Kept, unkept
from starpulse.pulls.adapters.outbound.pull_conflicts import Conflicts
from starpulse.pulls.adapters.outbound.pull_reads import PULL_READS, READ_EVENTS, PullReads
from starpulse.pulls.adapters.outbound.pulls import PullStore

__all__ = ["GitHubAdapter", "consumer_types", "external_types"]

log = logging.getLogger("starpulse.github")


def external_types(names: Sequence[str]) -> dict[str, list[str]]:
    """The consumers another process pulls (`external_consumers`), to the event types each reads: every event the adapter
    accepts. StarPulse creates them with the others and never runs them, so the stream keeps a delivery until that process acked it."""
    return {name: sorted(github.EVENTS) for name in names}


class _Failed(Exception):
    """An attempt the core delivers again."""


class _Settle:
    """The queue `one` reports to, as the core's outcomes: done and skipped return, a failed attempt raises, and the
    `last` wait of a delivery whose pull request is not linked to a task is skipped, as the queue's `exhausted` says."""

    def __init__(self, last: bool) -> None:
        self._last = last

    def complete(self, delivery_id: str) -> None:
        """Nothing to record: the core acks the message once `apply` returns."""

    def skip(self, delivery_id: str, reason: str) -> None:
        """Nothing to record, as for `complete`."""

    def defer(self, delivery_id: str, error: str, until: float) -> None:
        raise _Failed(error)

    def fail(self, delivery_id: str, error: str, *, fatal: bool = False, exhausted: str = "dead") -> str:
        if fatal:
            raise PermanentError(error)
        if self._last and exhausted == "skipped":
            log.info("github events: %s skipped: %s", delivery_id, error)
            return "skipped"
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


def _delivery(event: Event) -> github.Delivery:
    data = event.data
    if not isinstance(data, dict):
        raise PermanentError(f"{event.id} is no JSON object")
    return github.Delivery(
        event.id, event.type, str(data.get("action") or ""), event.subject, json.dumps(data).encode()
    )


class GitHubAdapter:
    """GitHub's webhook deliveries at `/ingest/github`. `settings` and `secret` are the listener's: the allowlists and
    the App's webhook secret. The consumers' collaborators are the inbox consumers': `ingest` and `links` for the machine
    events (`checks` for a head's rollup), `pulls` for the pull request records (`merged` and `checked` tell the task actor
    of a merge and a finished main checks run, `kept` names a base's required checks), and `reads` for the reads of a pull request and a push, whose mergeability of an open pull request is posted as its
    CONFLICTED or MERGEABLE; without `reads` there is no `pull-reads` consumer."""

    name = "github"
    tables: Sequence[Table] = ()
    keys: Mapping[str, Sequence[str]] = {}
    retry = RetryPolicy(attempts=40, delay_s=30.0)
    #: Attempts an unlinked pull request's delivery waits for its link before it is skipped. A link lands by the second, and
    #: a longer wait holds the delivery unacked past the consumer lag alert.
    unlinked_attempts = 8

    def __init__(
        self,
        settings: github.GitHub,
        secret: bytes,
        ingest: Ingest,
        links: Links,
        pulls: PullStore,
        *,
        reads: PullReads | None = None,
        checks: HeadChecks | None = None,
        merged: Callable[[float], None] | None = None,
        checked: Callable[[], None] | None = None,
        kept: Kept = unkept,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings, self._secret = settings, secret
        self._ingest, self._links, self._pulls, self._reads, self._checks = ingest, links, pulls, reads, checks
        self._merged, self._checked, self._kept, self._clock = merged, checked, kept, clock
        self._conflicts = Conflicts(ingest, links)
        self.consumers: Mapping[str, Sequence[str]] = consumer_types(reads is not None)
        self.external: Mapping[str, Sequence[str]] = external_types(settings.external_consumers)

    def verify(self, header: Callable[[str], str | None], body: bytes) -> Delivery | Refusal:
        outcome = github.admit(self._settings, self._secret, header, body)
        if isinstance(outcome, github.Refusal):
            return Refusal(outcome.status, outcome.verdict)
        return Delivery(outcome.delivery_id, outcome.event, outcome.repository)

    def apply(self, consumer: str, event: Event, store: Engine) -> None:
        delivery = _delivery(event)
        if consumer != "pulls":  # `handle` notes its own; either of the others can land the merge first
            note_merges(self._pulls, delivery, self._clock())
        if consumer == "events":
            entry = Entry(delivery, event.attempt, self._clock())
            one(_Settle(event.attempt >= self.unlinked_attempts), self._ingest, self._links, entry, self._checks)
        elif consumer == "pulls":
            handle(self._pulls, delivery, self._clock(), self._clock, self._merged, self._checked, self._kept)
        elif self._reads is not None and (delivery.event != "pull_request" or delivery.action in PULL_READS):
            read(
                self._pulls,
                self._reads,
                delivery,
                self._clock(),
                self._clock,
                judged=self._conflicts,
                head_required=self._settings.required_of_head,
            )
