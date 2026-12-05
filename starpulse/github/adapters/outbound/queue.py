"""The `github_inbox_state` table and the SQLAlchemy `Queue` of one consumer over it.

A row is one delivery's state for one consumer: `pending` until it is `done`, `skipped` (nothing to do) or `dead` (the
operator requeues or dismisses it). A delivery the consumer has not seen has no row; `claim` makes it one, for the
deliveries above the consumer's oldest row. A consumer with no row starts at the newest delivery, which gets a `skipped`
row as its anchor, or at the newest `backfill` deliveries when it declares a cap.
"""

import json
import time
import uuid
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from typing import NamedTuple

from sqlalchemy import (
    Column,
    Float,
    Index,
    Integer,
    String,
    Table,
    UniqueConstraint,
    and_,
    bindparam,
    exists,
    func,
    literal,
    not_,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.engine import Engine, Row

from starpulse.github.adapters.outbound.inbox import INSERTS
from starpulse.github.adapters.outbound.inbox import github_inbox as inbox
from starpulse.github.adapters.outbound.inbox import metadata
from starpulse.github.model.delivery import Delivery
from starpulse.github.model.events import BUDGET, RETENTION, backoff
from starpulse.github.ports.events import Entry

__all__ = ["Backlog", "SqlQueue", "backlogs", "github_inbox_state"]

#: Inbox positions one seeding transaction covers.
_SEED_WINDOW = 500

github_inbox_state = Table(
    "github_inbox_state",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("github_inbox_id", String),  # no foreign key: a dead row outlives the delivery the purge archived
    Column("delivery_id", String, nullable=False),
    Column("consumer", String, nullable=False),
    Column("status", String, nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("next_attempt_at", Float, nullable=False),
    Column("last_error", String),
    Column("updated_at", Float, nullable=False),
    Index("ix_github_inbox_state_due", "consumer", "status", "next_attempt_at"),
    UniqueConstraint("delivery_id", "consumer"),
)
state = github_inbox_state.c


#: The deliveries that move a head's `pr-checks` rollup.
CHECK_EVENTS = ("check_run", "check_suite", "status")


class Backlog(NamedTuple):
    """One consumer's rows: how many wait, how long the oldest due one has, how many are dead, and how long the oldest
    pending check delivery not ended `no-task` has been saved."""

    pending: int
    oldest_due_s: float
    dead: int
    oldest_check_s: float = 0.0


def backlogs(engine: Engine, clock: Callable[[], float] = time.time) -> dict[str, Backlog]:
    """Every consumer's `Backlog`, read in one pass over the due index."""
    with engine.connect() as db:
        rows = db.execute(
            select(state.consumer, state.status, func.count(), func.min(state.next_attempt_at)).group_by(
                state.consumer, state.status
            )
        ).all()
        # one probe of the inbox per pending row: a join lets SQLite build a bloom filter over the whole inbox
        saved = (
            select(inbox.c.received_at)
            .where(inbox.c.delivery_id == state.delivery_id, inbox.c.event.in_(CHECK_EVENTS))
            .scalar_subquery()
        )
        waiting = db.execute(
            select(state.consumer, func.min(saved))
            .where(state.status == "pending", state.last_error.is_(None) | (state.last_error != "no-task"))
            .group_by(state.consumer)
        ).all()
    now = clock()
    found: dict[str, Backlog] = {}
    for consumer, status, count, earliest in rows:
        pending, oldest, dead, _ = found.get(consumer, Backlog(0, 0.0, 0))
        found[consumer] = (
            Backlog(count, max(0.0, now - earliest), dead)
            if status == "pending"
            else Backlog(pending, oldest, count)
            if status == "dead"
            else Backlog(pending, oldest, dead)
        )
    for consumer, received in waiting:
        if received is not None:
            found[consumer] = found[consumer]._replace(oldest_check_s=max(0.0, now - received))
    return found


def _entry(row: Row) -> Entry:
    delivery = Delivery(row.delivery_id, row.event, row.action, row.repository, bytes(row.body))
    return Entry(delivery, row.attempts, row.received_at)


class SqlQueue:
    """The deliveries of `consumer`: claim the due ones, then complete, skip or fail each. `backfill` is the most
    earlier deliveries its first claim takes; none by default. A due delivery whose `(event, action)` is in `urgent` is
    claimed ahead of every older one. With `only`, the consumer holds a row for the deliveries of those events, or of those
    `(event, action)` pairs, alone: any other costs it no write. `batch` records its block's outcomes in one transaction."""

    def __init__(
        self,
        engine: Engine,
        consumer: str,
        clock: Callable[[], float] = time.time,
        backfill: int = 0,
        urgent: Collection[tuple[str, str]] = (),
        only: Collection[str | tuple[str, str]] = (),
    ) -> None:
        self._engine, self._consumer, self._clock, self._backfill = engine, consumer, clock, backfill
        self._insert = INSERTS[engine.dialect.name]
        self._sqlite = engine.dialect.name == "sqlite"
        self._seeded = 0  # the newest inbox `seq` this queue has seeded: a claim looks only past it
        self._floor: int | None = (
            None  # the newest inbox `seq` the consumer holds a row for: a claim seeds only past it
        )
        self._urgent = (
            or_(*(and_(inbox.c.event == event, inbox.c.action == action) for event, action in urgent))
            if urgent
            else None
        )
        self._only = (
            or_(
                inbox.c.event.in_([name for name in only if isinstance(name, str)]),
                *(
                    and_(inbox.c.event == name[0], inbox.c.action == name[1])
                    for name in only
                    if not isinstance(name, str)
                ),
            )
            if only
            else true()
        )
        self._held_outcomes: dict[tuple[str, str | None], list[str]] | None = (
            None  # `batch`'s: (status, error) to delivery ids
        )
        self._held = exists().where(state.delivery_id == inbox.c.delivery_id, state.consumer == consumer)
        self._narrowed = bool(only)  # a row an earlier, wider `only` seeded may be pending: the first claim skips it

    def _mine(self, delivery_id: str):  # noqa: ANN202
        return and_(state.delivery_id == delivery_id, state.consumer == self._consumer)

    def _set(self, delivery_id: str, *, only: str | None = None, **values: object) -> bool:
        where = self._mine(delivery_id) if only is None else and_(self._mine(delivery_id), state.status == only)
        with self._engine.begin() as db:
            return (
                db.execute(update(github_inbox_state).where(where).values(updated_at=self._clock(), **values)).rowcount
                == 1
            )

    def _seed(self, deliveries: Collection[Row], status: str, now: float) -> None:
        """A `status` row of this consumer for each of `deliveries` (inbox `delivery_id`) it holds none for."""
        if not deliveries:
            return
        row = {
            "consumer": self._consumer,
            "status": status,
            "attempts": 0,
            "next_attempt_at": now,
            "updated_at": now,
        }
        # Read from the inbox by the insert itself: a delivery purged since the caller's read gets no row.
        found = select(
            bindparam("new_id", type_=String), inbox.c.id, inbox.c.delivery_id, *(literal(v) for v in row.values())
        ).where(inbox.c.delivery_id == bindparam("delivery"))
        insert = self._insert(github_inbox_state).from_select(["id", "github_inbox_id", "delivery_id", *row], found)
        with self._engine.begin() as db:
            db.execute(
                insert.on_conflict_do_nothing(),
                [{"new_id": str(uuid.uuid7()), "delivery": delivery.delivery_id} for delivery in deliveries],
            )

    def _start(self, now: float) -> int:
        """The inbox `seq` a claim seeds past: the newest delivery the consumer holds a row for, which is the newest delivery
        (or the newest `backfill`) for a consumer with no row: the empty inbox starts it at 0. Every older delivery was
        seeded or never will be, and a walk from the oldest row after each restart held the lock for minutes. Postgres
        commits positions out of order, so there it is the oldest row: a lower one can still land after a higher one."""
        newest_first = inbox.c.seq.desc() if self._sqlite else inbox.c.seq
        with self._engine.connect() as db:
            floor = db.execute(
                select(inbox.c.seq)
                .where(
                    exists().where(state.consumer == self._consumer), self._held
                )  # no row of its own: no walk of the inbox
                .order_by(newest_first)
                .limit(1)
            ).scalar_one_or_none()
        if floor is None and self._floor is None:
            newest = select(inbox.c.seq, inbox.c.delivery_id).order_by(inbox.c.seq.desc()).limit(self._backfill or 1)
            with self._engine.connect() as db:
                anchors = db.execute(newest).all()
            self._seed(anchors, "pending" if self._backfill else "skipped", now)
            floor = min((anchor.seq for anchor in anchors), default=0)
        self._floor = self._floor if floor is None else floor
        return self._floor or 0

    def _skip_unclaimable(self) -> None:
        """Skip the pending rows `only` excludes: a claim never takes them, so each would hold the lag gauge up for good."""
        self._narrowed = False
        mine = exists().where(inbox.c.delivery_id == state.delivery_id, self._only)
        with self._engine.begin() as db:
            db.execute(
                update(github_inbox_state)
                .where(state.consumer == self._consumer, state.status == "pending", not_(mine))
                .values(status="skipped", last_error="unhandled", updated_at=self._clock())
            )

    def claim(self, limit: int = 100) -> list[Entry]:
        if self._narrowed:
            self._skip_unclaimable()
        now = self._clock()
        newest = select(func.coalesce(func.max(inbox.c.seq), 0))
        due = (
            select(inbox, state.attempts)
            .join(github_inbox_state, state.delivery_id == inbox.c.delivery_id)
            .where(
                state.consumer == self._consumer, state.status == "pending", state.next_attempt_at <= now, self._only
            )
            .order_by(inbox.c.seq)
            .limit(limit)
        )
        with self._engine.connect() as db:
            seeded = db.execute(newest).scalar_one()
        # SQLite has one writer, so positions commit in order; Postgres does not, and always looks from the start.
        # An inbox that lost its newest rows reuses their positions.
        after = self._seeded if self._sqlite and self._seeded <= seeded else 0
        after = max(after, self._start(now) if after == 0 else self._floor or 0)
        # A delivery older than `RETENTION` is never seeded: `purge` dropped its row once it was done, and a restart that
        # seeded it again replayed a week of deliveries ahead of the fresh ones.
        # A first claim over a multi-GB inbox in one transaction held SQLite's one write lock for over a minute and dropped
        # the listener's saves, so each window of positions is its own transaction and the listener writes between them.
        window = _SEED_WINDOW if self._sqlite else max(seeded - after, 1)
        for start in range(after, seeded, window):
            unseen = select(inbox.c.delivery_id).where(
                inbox.c.seq > start,
                inbox.c.seq <= min(start + window, seeded),
                inbox.c.received_at >= now - RETENTION,
                ~self._held,
                self._only,
            )
            with self._engine.connect() as db:
                found = db.execute(unseen).all()
            self._seed(found, "pending", now)
        with self._engine.connect() as db:
            # an urgent delivery waits behind no backlog: the batch holds it alone, and the next claim the older ones
            rows = db.execute(due.where(self._urgent)).all() if self._urgent is not None else []
            rows = rows or db.execute(due).all()
        self._seeded = seeded
        return [_entry(row) for row in rows]

    def waiting(self, like: Collection[str]) -> list[tuple[Entry, str, float]]:
        """The pending deliveries not yet due whose last error is `like` one of these patterns, oldest first, each with
        that error and the epoch second it is due."""
        later = (
            select(inbox, state.attempts, state.last_error, state.next_attempt_at)
            .join(github_inbox_state, state.delivery_id == inbox.c.delivery_id)
            .where(
                state.consumer == self._consumer,
                state.status == "pending",
                state.next_attempt_at > self._clock(),
                or_(*(state.last_error.like(pattern) for pattern in like)),
            )
            .order_by(inbox.c.seq)
        )
        with self._engine.connect() as db:
            return [(_entry(row), row.last_error, row.next_attempt_at) for row in db.execute(later)]

    @property
    def signal(self) -> str:
        """A statement whose value moves when `look` may have: a new inbox row, or a pending row's due time."""
        consumer = self._consumer.replace("'", "''")
        return (
            f"SELECT (SELECT coalesce(max(seq), 0) FROM {inbox.name}), "
            f"(SELECT min(next_attempt_at) FROM {github_inbox_state.name} WHERE consumer = '{consumer}' AND status = 'pending')"
        )

    def look(self) -> tuple[int, float | None]:
        """The newest inbox `seq` and `due_in`, in one read: a consumer whose last look saw neither move has nothing to claim."""
        with self._engine.connect() as db:
            head = db.execute(select(func.coalesce(func.max(inbox.c.seq), 0))).scalar_one()
            earliest = db.execute(
                select(func.min(state.next_attempt_at)).where(
                    state.consumer == self._consumer, state.status == "pending"
                )
            ).scalar_one()
        return head, None if earliest is None else max(0.0, earliest - self._clock())

    def due_in(self) -> float | None:
        """Seconds until the earliest pending delivery is due (0 when one is due now), or `None` with none pending."""
        return self.look()[1]

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Hold each `complete` and `skip` made in the block, and record them in one transaction when it ends, however it ends."""
        self._held_outcomes = held = {}
        try:
            yield
        finally:
            self._held_outcomes = None
            if held:
                with self._engine.begin() as db:
                    for (status, error), ids in held.items():
                        db.execute(
                            update(github_inbox_state)
                            .where(state.consumer == self._consumer, state.delivery_id.in_(ids))
                            .values(status=status, last_error=error, updated_at=self._clock())
                        )

    def _outcome(self, delivery_id: str, status: str, error: str | None) -> None:
        if self._held_outcomes is None:
            self._set(delivery_id, status=status, last_error=error)
        else:
            self._held_outcomes.setdefault((status, error), []).append(delivery_id)

    def complete(self, delivery_id: str) -> None:
        self._outcome(delivery_id, "done", None)

    def skip(self, delivery_id: str, reason: str) -> None:
        self._outcome(delivery_id, "skipped", reason)

    def fail(self, delivery_id: str, error: str, *, fatal: bool = False, exhausted: str = "dead") -> str:
        with self._engine.begin() as db:
            spent = db.execute(select(state.attempts).where(self._mine(delivery_id))).scalar_one() + 1
            status = "dead" if fatal else exhausted if spent >= BUDGET else "pending"
            db.execute(
                update(github_inbox_state)
                .where(self._mine(delivery_id))
                .values(
                    status=status,
                    attempts=spent,
                    last_error=error,
                    updated_at=self._clock(),
                    next_attempt_at=self._clock() + backoff(spent),
                )  # fmt: skip
            )
        return status

    def defer(self, delivery_id: str, error: str, until: float) -> None:
        self._set(delivery_id, status="pending", last_error=error, next_attempt_at=until)

    def requeue(self, delivery_id: str) -> bool:
        """Make a dead row pending again with its attempts spent anew; `False` for a row that is not dead or whose body
        the purge archived (`restore` it first)."""
        with (
            self._engine.begin() as db
        ):  # one statement, so a purge cannot take the body between the check and the move
            return (
                db.execute(
                    update(github_inbox_state)
                    .where(
                        self._mine(delivery_id),
                        state.status == "dead",
                        exists().where(inbox.c.delivery_id == delivery_id),
                    )
                    .values(
                        status="pending",
                        attempts=0,
                        next_attempt_at=self._clock(),
                        last_error=None,
                        updated_at=self._clock(),
                    )
                ).rowcount
                == 1
            )

    def replay(self, repository: str, number: int) -> list[str]:
        """Make this consumer's rows for the newest 20 deliveries of pull request `number` pending again with attempts
        spent anew, whatever their status, and return their ids: a consumer that dropped one reads it again. A delivery
        the consumer holds no row for is left alone."""
        names = (
            inbox.c.repository == repository,
            or_(inbox.c.event.like("pull_request%"), inbox.c.event.in_(("check_run", "check_suite"))),
            func.length(inbox.c.body) > 0,  # a purge empties a skipped delivery's body
        )
        found: list[str] = []
        with self._engine.begin() as db:
            for row in db.execute(select(inbox.c.delivery_id, inbox.c.body).where(*names).order_by(inbox.c.seq.desc())):
                if len(found) == 20:
                    break
                payload = json.loads(row.body)
                body = payload.get("check_run") or payload.get("check_suite") or {}
                named = {payload.get("number"), (payload.get("pull_request") or {}).get("number")}
                if number in named | {pull["number"] for pull in body.get("pull_requests", [])}:
                    found.append(row.delivery_id)
            now = self._clock()
            replayed = db.execute(
                update(github_inbox_state)
                .where(state.consumer == self._consumer, state.delivery_id.in_(found), state.status != "pending")
                .values(status="pending", attempts=0, next_attempt_at=now, last_error=None, updated_at=now)
                .returning(state.delivery_id)
            )
            return [row.delivery_id for row in replayed]

    def dismiss(self, delivery_id: str) -> bool:
        """Skip a dead row for good, keeping its last error; `False` for a row that is not dead."""
        return self._set(delivery_id, only="dead", status="skipped")

    def retire(self, before: float, window: int = 5000) -> int:
        """Skip this consumer's pending deliveries never tried and saved before `before`, `window` rows a transaction:
        a backlog the consumer would only claim to refresh pull requests already read since. An urgent delivery stays
        pending, so a merge the backlog holds still moves its task, and so does one a failure or `defer` left an
        error on: its retry is scheduled. The count skipped."""
        untried = and_(
            state.consumer == self._consumer, state.status == "pending", state.attempts == 0, state.last_error.is_(None)
        )
        old = select(inbox.c.delivery_id).where(inbox.c.received_at < before)
        old = old if self._urgent is None else old.where(~self._urgent)
        retired = 0
        while True:  # one window a transaction, so the listener saves between them
            ids = select(state.delivery_id).where(untried, state.delivery_id.in_(old)).limit(window).scalar_subquery()
            with self._engine.begin() as db:
                count = db.execute(
                    update(github_inbox_state)
                    .where(untried, state.delivery_id.in_(ids))
                    .values(status="skipped", last_error="retired: backlog", updated_at=self._clock())
                ).rowcount
            retired += count
            if count < window:
                return retired
