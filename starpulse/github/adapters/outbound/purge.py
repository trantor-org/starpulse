"""The inbox purge, whole-inbox rather than per consumer: no consumer's own rows can pin another's body.

Past `RETENTION` a delivery no consumer has pending leaves the live inbox, and a dead row naming it loses its body. A delivery every consumer finished or skipped keeps no body once
`SKIP_GRACE` has let a slow consumer seed it, except for the events a reader or the reconcile reads back. A delivery no
consumer holds a row for (one none handles) counts as skipped once a consumer holds a row at or past it.
"""

from collections.abc import Callable
from typing import Any

from sqlalchemy import Engine, and_, delete, exists, func, select, update

from starpulse.github.adapters.outbound.inbox import github_inbox as inbox
from starpulse.github.adapters.outbound.queue import github_inbox_state, state
from starpulse.github.model.events import RETENTION

__all__ = ["SKIP_GRACE", "purge"]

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


def purge(engine: Engine, clock: Callable[[], float]) -> None:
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
            rows = db.execute(select(inbox).where(old, inbox.c.seq > last).order_by(inbox.c.seq).limit(_BATCH)).all()
        if not rows:
            return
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
