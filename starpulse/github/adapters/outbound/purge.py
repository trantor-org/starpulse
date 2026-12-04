"""The inbox purge, whole-inbox rather than per consumer: no consumer's own rows can pin another's body.

Past `RETENTION` a delivery no consumer has pending leaves the live inbox, archived first when a dead row still names
it (`restore` brings it back for a `requeue`). A delivery every consumer finished or skipped keeps no body once
`SKIP_GRACE` has let a slow consumer seed it, except for the events a reader or the reconcile reads back. A delivery no
consumer holds a row for (one none handles) counts as skipped once a consumer holds a row at or past it.
"""

import base64
import gzip
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, and_, delete, exists, func, select, update

from starpulse.github.adapters.outbound.inbox import INSERTS, github_inbox as inbox
from starpulse.github.adapters.outbound.queue import github_inbox_state, state
from starpulse.github.model.events import RETENTION

__all__ = ["SKIP_GRACE", "purge", "restore"]

#: How long a settled delivery keeps its body, so a consumer that seeds late still reads it.
SKIP_GRACE = 6 * 3600

#: The events whose bodies a reader (`inbox_reader`) or the reconcile reads, skipped or not.
_READ = ("pull_request", "check_run", "check_suite", "deployment_status")

_BATCH = 2000  # rows a transaction, so the listener saves between them


def _has(*status: str):  # noqa: ANN202
    named = state.delivery_id == inbox.c.delivery_id
    return exists().where(and_(named, state.status.in_(status)) if status else named)


def _newest_held():  # noqa: ANN202
    """The newest inbox `seq` some consumer holds a row for: a consumer seeds only past its own newest row, so a rowless
    delivery at or below it was seen and is not owed a body."""
    other = inbox.alias()
    return (
        select(other.c.seq)
        .where(exists().where(state.delivery_id == other.c.delivery_id))
        .order_by(other.c.seq.desc())
        .limit(1)
        .scalar_subquery()
    )


def purge(engine: Engine, archive: Path, clock: Callable[[], float]) -> None:
    """Empty the bodies every consumer finished or skipped, then delete the deliveries past `RETENTION` that none has pending.

    The newest inbox row stays: the next save takes `max(seq) + 1`, so a purge that emptied the table would
    reuse positions below a claim's cursor, in any process, and that claim would never seed the new deliveries.
    """
    now = clock()
    skipped = and_(
        inbox.c.received_at < now - SKIP_GRACE,
        inbox.c.event.not_in(_READ),
        func.length(inbox.c.body) > 0,
        ~_has("pending", "dead"),
        inbox.c.seq <= _newest_held(),
    )
    old = and_(
        inbox.c.received_at < now - RETENTION,
        ~_has("pending"),
        inbox.c.seq < select(func.max(inbox.c.seq)).scalar_subquery(),
    )
    last = 0
    while seqs := _seqs(engine, skipped, last):
        with engine.begin() as db:
            db.execute(update(inbox).where(inbox.c.seq.in_(seqs), skipped).values(body=b""))
        last = seqs[-1]
    last = 0
    while True:
        with engine.connect() as db:
            rows = db.execute(
                select(inbox, _has("dead").label("dead"))
                .where(old, inbox.c.seq > last)
                .order_by(inbox.c.seq)
                .limit(_BATCH)
            ).all()
        if not rows:
            return
        if dead := [row for row in rows if row.dead]:
            _archive(archive, dead)
        with engine.begin() as db:
            # a dead row requeued since the read is pending now: its body stays
            db.execute(delete(inbox).where(inbox.c.seq.in_([row.seq for row in rows]), ~_has("pending")))
            gone = ~exists().where(inbox.c.delivery_id == state.delivery_id)
            db.execute(
                delete(github_inbox_state).where(
                    state.delivery_id.in_([row.delivery_id for row in rows]),
                    state.status.in_(("done", "skipped")),
                    gone,
                )
            )
        last = rows[-1].seq


def _seqs(engine: Engine, where: Any, after: int) -> list[int]:
    with engine.connect() as db:
        query = select(inbox.c.seq).where(where, inbox.c.seq > after).order_by(inbox.c.seq).limit(_BATCH)
        return list(db.scalars(query))


def _archive(directory: Path, rows: list[Any]) -> None:
    """Append each row to the gzip JSONL file of its UTC day and fsync, before the caller deletes it; a failed append is cut back."""
    days: dict[str, list[str]] = {}
    for row in rows:
        entry = {
            name: getattr(row, name)
            for name in ("id", "delivery_id", "source", "event", "action", "repository", "received_at")
        }
        entry["body"] = base64.b64encode(row.body).decode()
        day = datetime.fromtimestamp(row.received_at, UTC).strftime("%Y-%m-%d")
        days.setdefault(day, []).append(json.dumps(entry, separators=(",", ":")) + "\n")
    directory.mkdir(parents=True, exist_ok=True)
    for day, lines in days.items():
        with (directory / f"{day}.jsonl.gz").open("ab") as raw:
            size = raw.tell()
            try:
                with gzip.GzipFile(fileobj=raw, mode="wb") as member:  # a gzip file may hold several members
                    member.write("".join(lines).encode())
                raw.flush()
                os.fsync(raw.fileno())
            except BaseException:
                raw.truncate(size)  # a failed append leaves no torn member for the next one to follow
                raise


def restore(engine: Engine, archive: Path, delivery_id: str) -> bool:
    """Put an archived delivery back into the live inbox at a new `seq`; `False` when no archive file holds it."""
    for path in sorted(archive.glob("*.jsonl.gz")):
        with gzip.open(path, "rt") as lines:
            for line in lines:
                if delivery_id not in line:
                    continue
                entry = json.loads(line)
                if entry["delivery_id"] != delivery_id:
                    continue
                if isinstance(entry["id"], int):  # archived while the id was the inbox position
                    del entry["id"]
                entry["body"] = base64.b64decode(entry["body"])
                with engine.begin() as db:
                    db.execute(
                        INSERTS[engine.dialect.name](inbox)
                        .values(**entry)
                        .on_conflict_do_nothing(index_elements=["delivery_id"])
                    )
                    held = select(inbox.c.id).where(inbox.c.delivery_id == delivery_id).scalar_subquery()
                    db.execute(
                        update(github_inbox_state).where(state.delivery_id == delivery_id).values(github_inbox_id=held)
                    )
                return True
    return False
