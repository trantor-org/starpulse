"""The sessions' ledgers, advanced one export at a time and kept in a JetStream key-value bucket.

A session's key (`harness.session`) holds its `ledger` (`history.model.ledger`'s state, the one the next export
reads: the carry, the tail of signals not yet settled and what the settled stretch adds up to), and the `cost` and `calls`
results the series have counted so far (`counted`, `counted_calls`). No per-step result is stored. The value is
compressed JSON, so a long tail stays under the server's message limit, and the bucket expires a key 30 days after its
last put: a session that ends is not deleted, because one resumed under the same id (one in ten is) must find the ledger
it ended with.

An export is folded by the OTel intake's `session-ledger` consumer (`intake.telemetry.otel`), one at a time and in the order
published; a session's end (`close`) takes the same lock. It reads the session's key, folds, and writes in this order:
the Model steps' Stays in the event log (one transaction), then the key, then the series, and only then does the
consumer ack. A crash before the ack has the export delivered again; it folds against the key as it was, so the ledger
drops the signals it already holds by key. The write is named by the key's value before and after the fold, so a crash
between the event log's write and the key's, or a write whose answer was lost, has the delivery again name the same
write, which the store's writer counts once (a store with no writer gives the steps again). A crash between the key's write and the series' leaves the series short by that
export's growth, for good: the delivery again folds against the new key and counts nothing, and a series that only rises
is not rewound.

It also notes the session's last record time and open tool calls under its task (`event_log.sessions.activity`), once its key is put.

The same write observes each case the export ended (`history.adapters.outbound.skill_cases`) once its key is put;
an `ended` export settles the whole tail and observes the case still open, as unfinished. It also adds each Model step
the export brought, and each compaction of a bound session, to its task's Trajectory points
(`history.adapters.outbound.stays`), once: the ledger keeps under `given` the steps past its settle cut it already
gave out, and under `pending` those no task took, so a later export that names one gives it once.
"""

import hashlib
import json
import logging
import threading
import time
import uuid
import zlib
from collections import defaultdict
from collections.abc import Iterable
from typing import Any, NamedTuple

from starpulse.contracts.sessions.signals import Signal
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.sessions.activity import Activity
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.state.kept import keep_entry, load_map, swap_entry
from starpulse.history.adapters.outbound import skill_cases, stays
from starpulse.history.model import ledger
from starpulse.history.model.ledger import SPENT, Counting
from starpulse.history.model.steps import session_totals

__all__ = ["SessionLedger", "SpentTasks", "decode", "encode", "key_of"]

log = logging.getLogger(__name__)

#: One advance at a time in a process: an export's fold and a session's end read and write the same key.
_ADVANCING = threading.Lock()

#: An entry of the `SPENT` map older than this is dropped, so it holds only the tasks spending lately.
_SPENT_KEPT_S = 7 * 24 * 3600.0

#: How many sessions' raw tails a ledger keeps built between exports.
_TAILS_KEPT = 128


class SpentTasks:
    """The `SPENT` map of one writer of spend: its entries are read once, at its first write."""

    def __init__(self, state: Bucket) -> None:
        self._state = state
        self._at: dict[str, float] | None = None

    def note(self, tasks: set[str]) -> None:
        """Keep each of `tasks` in the map at now, and drop any entry older than seven days."""
        if not tasks:
            return
        now = time.time()
        if self._at is None:
            self._at = load_map(self._state, SPENT)
        for task in tasks:
            keep_entry(self._state, SPENT, task, now)
            self._at[task] = now
        cutoff = now - _SPENT_KEPT_S
        # copied: hook requests note from several threads
        for task in [task for task, at in self._at.copy().items() if at <= cutoff]:
            # another writer may have refreshed it since this one read it: drop it only while its stored time is old
            swap_entry(self._state, SPENT, task, lambda at: None if not isinstance(at, float) or at <= cutoff else at)
            self._at.pop(task, None)


def key_of(harness: str, session: str) -> str:
    return f"{harness}.{session}"


def encode(held: dict[str, Any]) -> bytes:
    return zlib.compress(json.dumps(held).encode(), 1)


def decode(value: bytes) -> dict[str, Any]:
    return json.loads(zlib.decompress(value))


class _Fold(NamedTuple):
    finished: tuple[dict[str, Any], ...]
    cut_short: list[dict[str, Any]]
    """The case still open when the session ended: none while it runs."""
    taken: list[dict[str, Any]]
    untaken: list[dict[str, Any]]
    compacted: tuple[float, ...]
    held: dict[str, Any]
    """What the session's key holds from now on."""
    tail: dict[str, Signal]
    task: str | None
    """The task the session's spend counts on: the one it is bound to, else the one its export names to spend on."""


class SessionLedger:
    """Advances the ledgers of the sessions an export names, `reviewers` being the project's `[analytics] reviewers`."""

    def __init__(
        self,
        events: EventLog,
        ledgers: Bucket,
        state: Bucket,
        counting: Counting | None = None,
        *,
        reviewers: tuple[str, ...],
    ) -> None:
        self._reviewers = reviewers
        self._events = events
        self._ledgers = ledgers
        self._state = state
        self._counting = counting
        self._spent_tasks = SpentTasks(state)
        #: The signals each session's last fold kept raw, so the next export builds only the signals it brings.
        self._tails: dict[str, dict[str, Signal]] = {}
        self._activity = Activity(state)

    def apply(self, found: Iterable[Signal]) -> list[dict[str, Any]]:
        """Fold `found` into the ledger of each session it names, adding each Model step new to them to its task's
        Stays; return the new steps no Stay takes, as they name no task. A session whose fold raises is logged and
        keeps its stored ledger; a database or bucket error raises."""
        sessions: dict[tuple[str, str], list[Signal]] = defaultdict(list)
        for signal in found:
            sessions[signal.harness, signal.session].append(signal)
        untaken: list[dict[str, Any]] = []
        for (harness, session), batch in sessions.items():
            untaken += self.advance(harness, session, batch)
        return untaken

    def close(self, harness: str, session: str) -> None:
        """Settle the whole tail of `session`, which ended, so the case it left open is stored as unfinished."""
        self.advance(harness, session, [], ended=True)

    def advance(self, harness: str, session: str, batch: list[Signal], ended: bool = False) -> list[dict[str, Any]]:
        """Fold `batch`, the signals an export brought of one session, into its ledger, settling the whole tail when the
        session `ended`; return the new steps no Stay takes. A fold that raises is logged and leaves the ledger as it was;
        a database or bucket error raises, so the export is delivered again."""
        with _ADVANCING:
            return self._advance(harness, session, batch, ended)

    def _advance(self, harness: str, session: str, batch: list[Signal], ended: bool) -> list[dict[str, Any]]:
        key = key_of(harness, session)
        value = self._ledgers.get(key)
        held = decode(value) if value else None
        if ended and not held:
            return []
        with self._events.engine.connect() as db:
            bound = session_tasks.bound(db, harness, session)[0]
        try:
            fold = self._fold(held, bound, batch, ended, self._tails.pop(key, None))
        except Exception:
            log.exception("fold of %s session %s failed", harness, session)
            return []
        self._tails[key] = fold.tail
        if len(self._tails) > _TAILS_KEPT:
            del self._tails[next(iter(self._tails))]
        stored = encode(fold.held)
        # The key before and after this fold name it: the export delivered again folds the same way, and a later fold
        # starts from the key this one puts.
        digest = hashlib.sha256(b"\0".join((key.encode(), value or b"", stored))).hexdigest()
        operation = str(uuid.uuid5(uuid.NAMESPACE_OID, digest))
        stays.add_spend(
            self._events.engine,
            fold.taken,
            [(fold.task, at) for at in fold.compacted] if fold.task else [],
            operation=operation,
        )
        if bound:
            self._seen(harness, session, batch)
        self._ledgers.put(key, stored)
        if bound:
            try:
                self._activity.note(bound, batch)
            except Exception:
                log.exception("the activity of %s session %s was not noted", harness, session)
        compacted = {fold.task} if fold.task and fold.compacted else set()
        try:
            self._spent({step["task"] for step in fold.taken} | compacted)
        except Exception:  # noqa: BLE001 - the spend is written; delivering the export again would add nothing
            log.exception("the tasks %s session %s spent in were not published", harness, session)
        # A crash after the put and before these observations loses them; observing first would count them twice when
        # the export is delivered again. A case metric may miss a case, never count one twice.
        skill_cases.observe(fold.finished, unfinished=False)
        skill_cases.observe(fold.cut_short, unfinished=True)
        if self._counting:
            try:
                self._counting(
                    (held or {}).get("counted", []),
                    fold.held["counted"],
                    (held or {}).get("counted_calls"),
                    fold.held["counted_calls"],
                )
            except Exception:  # noqa: BLE001 - the fold is written; delivering the export again would count nothing
                log.exception("the series of %s session %s were not counted", harness, session)
        return fold.untaken

    def _seen(self, harness: str, session: str, batch: list[Signal]) -> None:
        """Note each model and effort the session's main-thread requests of `batch` ran on, in the order they ran."""
        last: tuple[str | None, str | None] | None = None
        requests = [s for s in batch if s.kind == "request" and s.origin == "main"]
        for signal in sorted(requests, key=lambda s: s.time):
            model = signal.model if signal.model and not signal.model.startswith("<") else None
            pair = (model, signal.effort or None)
            if model and pair != last:
                session_tasks.change_profile(
                    self._events.engine, harness, session, *pair, "operator_changed", signal.time
                )
                last = pair

    def _spent(self, tasks: set[str]) -> None:
        self._spent_tasks.note(tasks)

    def _fold(
        self,
        held: dict[str, Any] | None,
        bound: str | None,
        batch: list[Signal],
        ended: bool,
        built: dict[str, Signal] | None,
    ) -> _Fold:
        state = held and held["ledger"]
        folded = ledger.apply(state, batch, ended, bound=bound, built=built, reviewers=self._reviewers)
        taken, untaken, given, pending = ledger.given(state, folded)
        keeping = {
            "ledger": {**folded.state, "given": given, "pending": pending},
            "counted": ledger.cost_of(folded.rows, folded.done["cost"]),
            "counted_calls": session_totals(ledger.steps_of(folded.rows), folded.done["calls"]),
        }
        cut_short = [folded.cut_short] if folded.cut_short else []
        return _Fold(folded.closed, cut_short, taken, untaken, folded.compacted, keeping, folded.tail, folded.task)
