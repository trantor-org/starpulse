"""The `pulls` consumer: each saved delivery the spec's Field Sources table names writes the PR store's record, whether
or not a task cites it.

A `pull_request` delivery carries the whole pull request, but each action writes only the fields the spec's Field Sources table
names for it. Each row ends in what an edit writes (title, body, base) and the head, so an `edited` or `synchronize`
delivery lost or late leaves the record at what the next delivery carries, and the lost one's redelivery, older than it,
writes nothing. An action with no row (`labeled`,
`assigned`) leaves the record alone. A pull request the store lacks is made from the whole payload first, as the machine
events make one. A `push` of GitHub's own merge commit to a base branch marks the pull request it names merged,
since GitHub can first send the `closed` delivery minutes after it. The other events (`pull_facts`) write the checks,
threads and CI trail.

Every `pull_request` action also writes its payload's state and draft where they differ from the record (`_current`).
"""

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

from sqlalchemy.engine import Engine

from starpulse.contracts.stamps import iso_utc
from starpulse.github.adapters.inbound.consumer import follow
from starpulse.github.adapters.outbound.app_jwt import app_jwt
from starpulse.github.adapters.outbound.cursors import SqlCursors
from starpulse.github.adapters.outbound.queue import SqlQueue
from starpulse.github.adapters.outbound.rest import connect_client
from starpulse.github.model.delivery import Delivery
from starpulse.github.model.reconcile import epoch
from starpulse.github.ports.events import OpenWake, Queue, Stop
from starpulse.pulls.adapters.inbound.pull_facts import FACTS, Kept, forced_push, unkept
from starpulse.pulls.adapters.outbound.pull_events import Record, bare_detail, opened, reopened, unjudged
from starpulse.pulls.adapters.outbound.pull_reads import (
    PULL_READS,
    READ_EVENTS,
    Judged,
    PullReads,
    kept_required,
    refresh,
)
from starpulse.pulls.adapters.outbound.pulls import PullStore

__all__ = [
    "CONSUMER",
    "HANDLED",
    "READS",
    "SETTLE_S",
    "URGENT",
    "apply",
    "apply_merge",
    "consume",
    "consume_reads",
    "handle",
    "head_moved",
    "read",
    "start",
]

logger = logging.getLogger(__name__)

CONSUMER = "pulls"
#: The consumer of the `READ_EVENTS` deliveries: a push's compare read per open pull request takes minutes under load, and
#: an `opened` or `synchronize`'s files and compare reads take seconds, so they run on a cursor and thread of their own,
#: never ahead of a delivery that writes.
READS = "pull-reads"
#: Seconds a base push waits before its open pull requests are read again: each push of a merge burst inside one window
#: comes due at the window's end, so the burst reads each open pull request once, at its last base tip.
SETTLE_S = 300.0
#: The `(event, action)` deliveries claimed ahead of every older one: a merge moves its task at once.
URGENT = (("pull_request", "closed"),)
#: The login GitHub commits its own merges under, and the number a merge commit's subject ends in.
_MERGER = "web-flow"
_NAMED = re.compile(r"\(#(\d+)\)$")

Delta = Callable[[Record, Mapping[str, Any], float], Record]


def _detail(record: Record, at: float) -> Record:
    return record["detail"] or bare_detail(at)


def _created(record: Record, pull: Mapping[str, Any], at: float) -> Record:
    detail = _detail(record, at)
    return {"detail": detail | {"ci": detail["ci"] | {"createdAt": pull["created_at"]}}}


def _state(_record: Record, pull: Mapping[str, Any], _at: float) -> Record:
    if pull.get("merged"):
        return {"state": "MERGED"}
    if "state" not in pull:  # a body without a state says nothing about it: the stored one stands
        return {}
    return {"state": str(pull["state"]).upper()}


def _draft(record: Record, pull: Mapping[str, Any], at: float) -> Record:
    # stamped so the store refuses a read begun before this delivery, saved after it, that still says draft
    return {"isDraft": bool(pull["draft"])} | _stamped(record, pull, at)


def _stamped(record: Record, _pull: Mapping[str, Any], at: float) -> Record:
    """The delivery's time as the record's read time, so the store refuses a read begun before it that lands after it."""
    return {"fetchedAt": max(at, record["fetchedAt"])}


def _text(_record: Record, pull: Mapping[str, Any], _at: float) -> Record:
    if "body" not in pull:  # a reduced reconcile body says nothing about the text
        return {}
    return {"title": pull["title"], "body": pull["body"] or "", "updatedAt": pull["updated_at"]}


def _base(_record: Record, pull: Mapping[str, Any], _at: float) -> Record:
    return {"baseRefName": pull["base"]["ref"]} if "base" in pull else {}


def _head_ref(_record: Record, pull: Mapping[str, Any], _at: float) -> Record:
    return {"headRefName": pull["head"]["ref"]}


def head_moved(record: Record, pull: Mapping[str, Any], at: float) -> Record:
    """What a pull request's head sha in `pull` changes in `record`: nothing for the head it holds."""
    sha = pull["head"]["sha"]
    if sha == record["headRefOid"]:
        return {"headRefOid": sha}  # a resent head keeps its stamp, so it hides no later push
    # `headAt` is when a delivery named a new head: a push's `PUSHED` from before it, projected after it, leaves it alone
    named = {"headRefOid": sha, "detail": _detail(record, at) | {"headAt": at}}
    forgotten = [
        {"name": check["name"], "result": "pending"} for check in record["requiredChecks"]
    ]  # the old head's verdicts
    return named | {"requiredChecks": forgotten} | unjudged(record)


def _merge(record: Record, pull: Mapping[str, Any], at: float) -> Record:
    merged = bool(pull.get("merged"))
    # A reduced reconcile body may name no merge time: the stored one stands.
    stamp, sha = (
        (pull.get("merged_at", record["mergedAt"]), pull.get("merge_commit_sha", record["mergeSha"]))
        if merged
        else (None, None)
    )
    detail = _detail(record, at)
    shut = record["state"] == "CLOSED"  # `_state` ran first; an open pull request is not closed
    closed = {"closed": shut, "closedAt": pull["closed_at"] if shut else None}
    ci = detail["ci"] | {"merged": merged, "mergedAt": stamp} | closed
    return {"mergedAt": stamp, "mergeSha": sha, "detail": detail | {"mergedAt": stamp, "mergeSha": sha, "ci": ci}}


def apply_merge(
    store: PullStore, repo: str, number: int, pull: Mapping[str, Any], at: float, base: str | None = None
) -> bool:
    """Write the merge `pull` reports, learned somewhere other than its `closed` delivery, to the record if it is open
    (on `base`, when given), and say whether it wrote."""

    def change(found: Record | None) -> Record | None:
        if not found or found["state"] != "OPEN" or base not in (None, found["baseRefName"]):
            return None
        for delta in (_state, _merge, _stamped):
            found = found | delta(found, pull, at)
        return found

    return store.amend(repo, number, change)


_OPENED: tuple[Delta, ...] = (_created, _state, _draft, _text, _base, _head_ref, head_moved)
#: The fields each action writes, by the Field Sources rows of its `pull_request` event. Each carries `_EDITED`: the delivery
#: the stale guard in `apply` lets through is the newest one, so its text, base and head are GitHub's even when its action
#: is neither an edit nor a push.
_EDITED: tuple[Delta, ...] = (_text, _base, head_moved)
_ACTIONS: dict[str, tuple[Delta, ...]] = {
    "opened": _OPENED,
    "reopened": (reopened, *_EDITED),
    "edited": _EDITED,
    "synchronize": _EDITED,
    "ready_for_review": (_draft, *_EDITED),
    "converted_to_draft": (_draft, *_EDITED),
    "closed": (_state, _merge, _stamped, *_EDITED),
    "reconciled": (
        _state,
        _draft,
        _text,
        _base,
        _head_ref,
        head_moved,
        _merge,
    ),  # a reconcile row: the whole listing, not one action
}

#: The deliveries the consumer holds a row for: a `push` (its force push), each fact event and each `pull_request` action
#: with a row of `_ACTIONS`. Any other has nothing to apply, so it gets no row and no write.
HANDLED: tuple[str | tuple[str, str], ...] = ("push", *FACTS, *(("pull_request", action) for action in _ACTIONS))


def _outdated(record: Record, pull: Mapping[str, Any]) -> bool:
    """Whether a listing snapshot says open for a record closed or merged at or after the snapshot's own `updated_at`."""
    if record["state"] == "OPEN" or str(pull.get("state", "")).upper() != "OPEN":
        return False
    closed = record["mergedAt"] or record["detail"]["ci"].get("closedAt")
    return bool(closed) and epoch(pull["updated_at"]) <= epoch(closed)


def _branch(delivery: Delivery) -> tuple[str, str]:
    try:
        ref = json.loads(delivery.body)["ref"]
    except ValueError, KeyError, TypeError:
        ref = None
    return delivery.repository, ref if isinstance(
        ref, str
    ) else delivery.delivery_id  # `refresh` fails an unreadable one alone


def _main_checked(delivery: Delivery) -> bool:
    """Whether the delivery reports a finished workflow run or check suite on the repository's default branch."""
    if delivery.event not in ("workflow_run", "check_suite") or delivery.action != "completed":
        return False
    try:
        body = json.loads(delivery.body)
        return body[delivery.event]["head_branch"] == body["repository"]["default_branch"]
    except KeyError, TypeError, ValueError:
        return False


def _pushed_merges(store: PullStore, delivery: Delivery, payload: Mapping[str, Any], now: float) -> bool:
    """Mark merged each open pull request that GitHub's own commit, pushed to its base branch, names."""
    ref, pushed = str(payload.get("ref")), (payload.get("repository") or {}).get("pushed_at")
    if not ref.startswith("refs/heads/") or not isinstance(pushed, int | float):
        return False
    base, wrote = ref.removeprefix("refs/heads/"), False
    for commit in payload.get("commits", ()):
        named = _NAMED.search(commit["message"].partition("\n")[0])
        if named and commit["committer"].get("username") == _MERGER:
            pull = {"merged": True, "merged_at": iso_utc(pushed), "merge_commit_sha": commit["id"]}
            wrote |= apply_merge(store, delivery.repository, int(named[1]), pull, now, base)
    return wrote


def _current(record: Record, pull: Mapping[str, Any], at: float) -> Record:
    """The state and draft `pull` names where `record` differs, whatever the action: a close or draft change retried behind
    this delivery writes nothing. A snapshot older than the record's close does not reopen it."""
    said = _state(record, pull, at).get("state", record["state"])
    if said != record["state"] and not _outdated(record, pull):
        for delta in (_state, _merge, _stamped):
            record = record | delta(record, pull, at)
    if "draft" in pull and bool(pull["draft"]) != record["isDraft"]:
        record = record | _draft(record, pull, at)
    return record


def apply(
    store: PullStore,
    delivery: Delivery,
    now: float,
    amended: Callable[[], None] | None = None,
    kept: Kept = unkept,
) -> bool:
    """Write the fields `delivery`'s event and action name, and a pull request's changed state and draft, to the records they
    concern, and say whether it wrote. `amended` is
    called once the record is written; `kept` names a base's required checks for a result the record does not list yet.
    The reads that refresh it are `consume_reads`'s."""
    if delivery.event == "repository_ruleset":
        return False
    if delivery.event == "push":
        payload = json.loads(delivery.body)
        if payload.get("forced"):
            return forced_push(store, delivery, payload, now)
        if not _pushed_merges(store, delivery, payload, now):
            return False
        if amended is not None:
            amended()
        return True
    if (fact := FACTS.get(delivery.event)) is not None:
        return fact(store, delivery, json.loads(delivery.body), now, kept)
    deltas = _ACTIONS.get(delivery.action)
    if delivery.event != "pull_request" or deltas is None:
        return False
    pull = json.loads(delivery.body)["pull_request"]

    def change(found: Record | None) -> Record | None:
        if not found and "created_at" not in pull:  # a reduced reconcile body cannot open a record
            logger.info("github pulls: %s: no record and a reduced body", delivery.delivery_id)
            return None
        if found and delivery.action == "opened" and found["state"] != "OPEN":
            return None  # an `opened` applied late: only `reopened` moves a closed or merged record back to open
        if found and delivery.action == "reconciled" and _outdated(found, pull):
            return None  # a listing read before the close, applied after it: only a later snapshot reopens
        stamp = pull.get("updated_at")
        seen = (
            _detail(found, now).get("deliveredAt") if found else None
        )  # GitHub's clock only: `updatedAt` also takes machine events' own
        if stamp and seen and epoch(stamp) < epoch(seen):
            return (
                None  # a delivery older than the last one applied, arriving late: it must not roll a newer field back
            )
        record = found or opened(delivery.repository, pull["number"], pull["body"] or "", now)
        for delta in deltas if found else (*_OPENED, *deltas):
            record = record | delta(record, pull, now)
        record = _current(record, pull, now)
        if stamp:
            record = record | {"detail": _detail(record, now) | {"deliveredAt": stamp}}
        return record

    if not store.amend(delivery.repository, pull["number"], change):
        return False
    if amended is not None:
        amended()
    return True


def handle(
    store: PullStore,
    delivery: Delivery,
    received_at: float,
    clock: Callable[[], float] = time.time,
    merged: Callable[[float], None] | None = None,
    checked: Callable[[], None] | None = None,
    kept: Kept = unkept,
) -> bool:
    """Apply one delivery received at `received_at`, and say whether it wrote, or was a finished main checks run handed to
    `checked`; a merge is handed to `merged` as `consume` says."""
    merges = delivery.event == "push" or (delivery.event, delivery.action) in URGENT
    handover = partial(merged, received_at) if merged is not None and merges else None
    if checked is not None and _main_checked(delivery):
        checked()
        return True
    return apply(store, delivery, clock(), handover, kept)


def consume(
    queue: Queue,
    store: PullStore,
    clock: Callable[[], float] = time.time,
    merged: Callable[[float], None] | None = None,
    checked: Callable[[], None] | None = None,
    kept: Kept = unkept,
) -> None:
    """Apply each delivery due now once, then return: a delivery that applies is done, one that writes nothing is skipped,
    one that cannot be read is retried and then dead, and the pass records the done and skipped in one transaction. An
    `URGENT` delivery's write, and a push's merge, is handed to `merged` with the time it was received, before the next
    delivery. A finished checks run on the default branch calls `checked`. No delivery makes a read here (`consume_reads`
    does)."""
    entries = queue.claim()
    with queue.batch():
        for entry in entries:
            delivery = entry.delivery
            delivery_id = delivery.delivery_id
            try:
                wrote = handle(store, delivery, entry.received_at, clock, merged, checked, kept)
            except Exception:
                logger.exception("github pulls: %s", delivery_id)
                queue.fail(delivery_id, "consumer error")
                continue
            if wrote:
                queue.complete(delivery_id)
            else:
                queue.skip(delivery_id, "no-field")


def read(
    store: PullStore,
    reads: PullReads,
    delivery: Delivery,
    now: float,
    clock: Callable[[], float] = time.time,
    burst: Sequence[Delivery] = (),
    judged: Judged | None = None,
) -> None:
    """Make the reads `delivery` names (`refresh`), first opening the record of a `pull_request` delivery whose write never landed."""
    if delivery.event == "pull_request" and not store.find(
        delivery.repository, json.loads(delivery.body)["pull_request"]["number"]
    ):
        apply(store, delivery, now)
    refresh(store, reads, delivery, clock(), burst, judged)


def consume_reads(
    queue: Queue,
    store: PullStore,
    reads: PullReads,
    clock: Callable[[], float] = time.time,
    judged: Judged | None = None,
) -> None:
    """Make the reads each `READ_EVENTS` delivery due now names, once, then return: a pull request action with no read is
    skipped, one GitHub refuses, or one read ahead of its record's write, is retried and then dead. A push reads the branch
    as GitHub holds it now, so only the newest push of a branch in the claim reads, and a push waits for the end of its
    `SETTLE_S` window, when every push of the window comes due in one claim: a merge burst costs one compare per open pull
    request, and one or two mergeable reads per open pull request whose files it changed, per window, not per merge."""
    entries = queue.claim()
    newest = {
        _branch(entry.delivery): entry.delivery.delivery_id for entry in entries if entry.delivery.event == "push"
    }
    older: dict[tuple[str, str], list[str]] = {}  # per branch, the pushes the newest push supersedes
    for entry in entries:
        if entry.delivery.event == "push" and newest[_branch(entry.delivery)] != entry.delivery.delivery_id:
            older.setdefault(_branch(entry.delivery), []).append(entry.delivery.delivery_id)
    settled = {}  # per branch, the end of the earliest window its pushes in the claim fall in
    for entry in entries:
        if entry.delivery.event == "push":
            end = (entry.received_at // SETTLE_S + 1) * SETTLE_S
            settled[_branch(entry.delivery)] = min(end, settled.get(_branch(entry.delivery), end))
    now = clock()
    with queue.batch():
        for entry in entries:
            if entry.delivery.event == "pull_request" and entry.delivery.action not in PULL_READS:
                queue.skip(entry.delivery.delivery_id, "no-read")
                continue
            if entry.delivery.event == "push" and now < settled[_branch(entry.delivery)]:
                # each push waits, so the read at the window's end still knows the paths every push of the burst changed
                queue.defer(entry.delivery.delivery_id, "settling", settled[_branch(entry.delivery)])
                continue
            if entry.delivery.event == "push" and newest[_branch(entry.delivery)] != entry.delivery.delivery_id:
                continue  # settled with the newest push, so a refused read retries the whole burst
            try:
                burst = (
                    [
                        other.delivery
                        for other in entries
                        if other.delivery.event == "push"
                        and other.delivery.delivery_id != entry.delivery.delivery_id
                        and _branch(other.delivery) == _branch(entry.delivery)
                    ]
                    if entry.delivery.event == "push"
                    else []
                )
                read(store, reads, entry.delivery, now, clock, burst, judged)
            except Exception:
                logger.exception("github pull reads: %s", entry.delivery.delivery_id)
                for delivery_id in [*older.get(_branch(entry.delivery), []), entry.delivery.delivery_id]:
                    queue.fail(delivery_id, "consumer error")
            else:
                for delivery_id in [*older.get(_branch(entry.delivery), []), entry.delivery.delivery_id]:
                    queue.complete(delivery_id)


def start(
    config: Any,
    engine: Engine,
    stop: Stop,
    store: PullStore,
    open_wake: OpenWake,
    merged: Callable[[float], None] | None = None,
    checked: Callable[[], None] | None = None,
    judged: Judged | None = None,
) -> None:
    """Follow the inbox in the main store `engine` opens on a thread until `stop` is set, with a cursor of its own beside the
    `events` one, handing each `URGENT` delivery's write to `merged` and each finished main checks run to `checked` (`consume`). With a token, a second
    thread and cursor (`READS`) make the pull request, push and ruleset reads (`consume_reads`, which tells `judged` each mergeability a push read) with a client of its own; the store's owner disposes `engine`."""
    token_env = config.github.reconcile_token_env

    def thread(name: str, queue: SqlQueue, step: Callable[[], None]) -> None:
        wake = open_wake(queue.signal) if engine.dialect.name == "sqlite" else None
        threading.Thread(
            target=follow, args=(queue, stop, wake, step, name), name=name.replace(" ", "-"), daemon=True
        ).start()

    def connected() -> PullReads:
        return PullReads(
            connect_client(lambda: os.environ.get(token_env or ""), app_jwt, caller="pull_deliveries"),
            SqlCursors(engine),
        )

    reads = connected() if token_env else None
    queue = SqlQueue(engine, CONSUMER, urgent=URGENT, only=HANDLED)
    kept = partial(kept_required, SqlCursors(engine))
    thread("github pulls", queue, lambda: consume(queue, store, merged=merged, checked=checked, kept=kept))
    if reads is not None:
        reading, own = SqlQueue(engine, READS, only=READ_EVENTS), connected()
        thread("github pull reads", reading, lambda: consume_reads(reading, store, own, judged=judged))
