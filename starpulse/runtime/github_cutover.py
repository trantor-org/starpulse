"""The one-shot GitHub cutover `starpulse migrate` runs on a store that still holds the inbox.

It moves what the inbox held to the stream, then removes it, in this order:

1. Creates the adapter's durable consumers, so a message published now is held for each (interest retention).
2. Publishes every delivery no consumer has finished (one with a `pending` state row, or newer than every state row) to
   `intake.github.<event>` under its own delivery id, again for each delivery that landed meanwhile, until a pass finds none.
3. Copies each `github_reconcile_state` row (cursor and ETag) into the `github-reads` bucket and reads it back equal.
4. In one write transaction that first takes the write lock, checks that nothing new arrived, and drops
   `github_inbox`, `github_inbox_state` and `github_reconcile_state`; a delivery that lands later is refused by the
   missing table, and GitHub redelivers it.
5. Records `compact-requested`, which the 00:20 `starpulse compact` run (after the snapshot) takes as a reason to `VACUUM`
   whatever the free ratio.

No fact table is written: the deliveries reach the consumers, which apply them as they apply any delivery. A store
without the inbox tables is left alone, so a second run does nothing.
"""

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, inspect, text

from starpulse.github.model.cursor import Cursor
from starpulse.github.ports.cursor import Cursors
from starpulse.intake import envelope
from starpulse.intake.port import Delivery
from starpulse.runtime.compact import COMPACT_REQUESTED

__all__ = ["BEFORE_DROP", "COMPACT_REQUESTED", "Report", "cut_over", "holds_rows"]

log = logging.getLogger(__name__)

TABLES = ("github_inbox", "github_inbox_state", "github_reconcile_state")
#: The revision before the one that drops `TABLES`: the cutover reads them at this shape, whatever revision the store was at.
BEFORE_DROP = "c5f7a1d3b9e2"

_UNFINISHED = """
SELECT delivery_id, event, repository, body FROM github_inbox AS i
WHERE (EXISTS (SELECT 1 FROM github_inbox_state s WHERE s.delivery_id = i.delivery_id AND s.status = 'pending')
   OR (NOT EXISTS (SELECT 1 FROM github_inbox_state s WHERE s.delivery_id = i.delivery_id)
       AND i.seq > coalesce((SELECT max(x.seq) FROM github_inbox x
                             WHERE EXISTS (SELECT 1 FROM github_inbox_state s WHERE s.delivery_id = x.delivery_id)), 0)))
ORDER BY i.seq
"""


@dataclass(frozen=True)
class Report:
    drained: int
    copied: int


class Stream:
    """What the cutover asks of the intake stream."""

    def enable(self, adapter: str, consumers: Mapping[str, Sequence[str]]) -> None: ...

    def publish(self, subject: str, body: bytes, msg_id: str) -> object: ...


def holds_rows(engine: Engine) -> bool:
    """Whether any inbox table holds a row, so a store with none (a new one, or one already cut over) needs no stream."""
    with engine.connect() as db:
        kept = set(TABLES) & set(inspect(db).get_table_names())
        return any(db.execute(text(f"SELECT 1 FROM {table} LIMIT 1")).first() for table in sorted(kept))  # noqa: S608


def cut_over(
    engine: Engine,
    intake: Stream,
    cursors: Cursors,
    consumers: Mapping[str, Sequence[str]],
    clock: Callable[[], float] = time.time,
) -> Report | None:
    """Run the cutover; `None` for a store with no inbox table. Raises `Unavailable` when the stream does not answer, and
    `RuntimeError` when a cursor reads back unequal, the store unchanged either way."""
    if not set(TABLES) & set(inspect(engine).get_table_names()):
        return None
    intake.enable("github", consumers)
    published: set[str] = set()
    while True:
        _drain(engine, intake, published)
        copied = _copy(engine, cursors)
        with engine.begin() as db:
            db.execute(
                text("DELETE FROM github_inbox WHERE 0")
            )  # the write lock: nothing lands between the check and the drop
            if _unfinished(db, published):
                continue
            for table in TABLES:
                db.execute(text(f"DROP TABLE IF EXISTS {table}"))
            db.execute(
                text(
                    "INSERT INTO checkpoints (name, position, state, saved_at) VALUES (:n, 0, NULL, :t)"
                    " ON CONFLICT (name) DO UPDATE SET saved_at = :t"
                ),
                {"n": COMPACT_REQUESTED, "t": clock()},
            )
        log.info("github cutover: %d deliveries moved to the stream, %d cursors to the bucket", len(published), copied)
        return Report(len(published), copied)


def _unfinished(db: Connection, published: set[str]) -> list[tuple[str, str, str, bytes]]:
    if not inspect(db).has_table("github_inbox"):
        return []
    return [tuple(row) for row in db.execute(text(_UNFINISHED)) if row[0] not in published]  # type: ignore[misc]


def _drain(engine: Engine, intake: Stream, published: set[str]) -> int:
    """Publish every unfinished delivery not yet published, then look again: one that landed during the pass goes next."""
    total = 0
    while True:
        with engine.connect() as db:
            rows = _unfinished(db, published)
        if not rows:
            return total
        for delivery_id, event, repository, body in rows:
            intake.publish(
                f"intake.github.{event}",
                envelope.encode("github", Delivery(delivery_id, event, repository), bytes(body), "application/json"),
                f"github/{delivery_id}",
            )
            published.add(delivery_id)
            total += 1


def _copy(engine: Engine, cursors: Cursors) -> int:
    if not inspect(engine).has_table("github_reconcile_state"):
        return 0
    with engine.connect() as db:
        rows = db.execute(text("SELECT name, cursor, etag FROM github_reconcile_state")).all()
    for name, cursor, etag in rows:
        cursors.put(name, Cursor(cursor, etag))
        if cursors.get(name) != Cursor(cursor, etag):
            raise RuntimeError(f"github cutover: cursor {name} read back unequal")
    return len(rows)
