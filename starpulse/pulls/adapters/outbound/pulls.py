"""The pull requests StarPulse keeps in its own store, projected from lifecycle events, and serves through the GraphQL `task.prs` and `pull` queries."""

import threading
from collections.abc import Callable, Collection, Iterable
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any

from prometheus_client import CollectorRegistry, Histogram, generate_latest
from sqlalchemy import Engine, or_, select, tuple_
from sqlalchemy.dialects import postgresql, sqlite

from starpulse.board.model.rollup import checks_verdict
from starpulse.event_log import changes
from starpulse.event_log.migrate import require_migrated
from starpulse.event_log.pull_links import attach
from starpulse.event_log.tables import pull_requests

__all__ = ["HOLD_WINDOW", "WRITE_METRIC", "PullStore", "stored_head", "stored_updated_at"]

#: The dialect's `INSERT` that takes an `ON CONFLICT` clause.
INSERTS = {"sqlite": sqlite.insert, "postgresql": postgresql.insert}
#: The GraphQL names a record is served under, by column.
_FIELDS = {
    "repo": "repo",
    "number": "number",
    "state": "state",
    "is_draft": "isDraft",
    "mergeable": "mergeable",
    "base": "baseRefName",
    "head": "headRefOid",
    "body": "body",
    "checks": "checks",
    "required": "requiredChecks",
    "threads": "threads",
    "updated_at": "updatedAt",
    "merged_at": "mergedAt",
    "merge_sha": "mergeSha",
    "fetched_at": "fetchedAt",
}
#: The names of columns an older refresh did not fill: a record may lack them, and is served with them null.
_LATER = {
    "head_ref": "headRefName",
    "unresolved": "unresolvedThreads",
    "title": "title",
    "rollup": "rollup",
    "verdict": "verdict",
}


#: How long after its last update a closed or merged pull request stays in memory: about 250 a day, 12 KB each.
HOLD_WINDOW = timedelta(hours=24)


def _plain(value: Any) -> Any:
    """A stored time as the epoch seconds a record keeps it as."""
    return value.timestamp() if isinstance(value, datetime) else value


WRITE_METRIC = "starpulse_pulls_write_seconds"
WRITE_PHASES = ("lock", "save", "announce")
#: Buckets for a write that takes milliseconds when the store is idle and seconds when the host is loaded.
WRITE_BUCKETS_S = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)


class Timings:
    """The seconds each phase of a store write took, as one histogram with a `phase` label."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self._seconds = Histogram(
            WRITE_METRIC,
            "Seconds each pull request store write took, by phase.",
            ["phase"],
            buckets=WRITE_BUCKETS_S,
            registry=self.registry,
        )
        for phase in WRITE_PHASES:
            self._seconds.labels(phase)

    def time(self, phase: str) -> Any:
        """A context that observes the seconds its block takes in `phase`, however it ends."""
        return self._seconds.labels(phase).time()

    def exposition(self) -> str:
        return generate_latest(self.registry).decode()


#: How many listings of the records only the database holds a store keeps, and the most records one may hold.
LISTINGS_KEPT = 4
LISTING_ROWS = 2000
#: The most records a listing without bodies may hold and still be kept: a body is most of a record's size.
BODILESS_ROWS = 10 * LISTING_ROWS
#: The most records (or absences) of point lookups of what only the database holds that a store keeps.
LOOKUPS_KEPT = 1000
MERGE_WEBHOOKS_KEPT = 1000
#: The most pull requests one `cited` statement names, within SQLite's bound on a statement's variables.
_KEYS_A_READ = 500


class PullStore:
    """Pull request records by (repository, number), in the database `engine` opens.

    Reads are served from memory: `sqlite3` gives up the GIL at every row step, and beside a thread that computes, each
    step waits its turn again, so a 1,968-row read took 12-45 s on a busy server. Memory holds the open
    records, those updated within `window` and each one saved since; `find` reads the rest from the database only when
    a query can reach them. Every write passes through `save`, which keeps the copy current; a record a caller changes
    in place changes what a later read serves."""

    def __init__(self, engine: Engine, window: timedelta = HOLD_WINDOW) -> None:
        self._engine = engine
        #: Counts saves, so a reader holding an answer knows when it is stale.
        self.rev = 0
        self._lock = threading.Lock()
        self._saving = threading.RLock()
        #: Orders each read of rows with the taking of them into memory, so a read begun before a save never lands after
        #: the read of that save and puts the record from before it back.
        self._holding = threading.Lock()
        self._listeners: list[Callable[[], None]] = []
        self._save_listeners: list[Callable[[list[tuple[str, int]]], None]] = []
        #: Seconds each write took, by phase: `lock` the first write statement of a save (where a busy database makes it
        #: wait for the writer lock), `save` the whole transaction, `announce` each announce of saves (`announce_saves`).
        self.timings = Timings()
        require_migrated(engine)
        self._held: dict[tuple[str, int], dict[str, Any]] = {}
        #: The records only the database held that a listing of a repository (or all) in a state found, without their
        #: `detail`, once `keep_listings` says every save reaches this store: a record saved or refreshed since is
        #: held, which the listing leaves out, so a save needs no re-read. At most `LISTINGS_KEPT` listings of at most
        #: `LISTING_ROWS` records each (`BODILESS_ROWS` without bodies), the oldest dropped first, so a long history or
        #: a stream of distinct `?repo=` values never grows it.
        self._listed: dict[tuple[str | None, str | None, bool], list[dict[str, Any]]] = {}
        self._keep_listings = False
        #: The answer of each point lookup (repository, number, bodies) of a record only the database holds, an empty
        #: one for a record it lacks, once `keep_lookups` says every write reaches this store: a save or refresh holds
        #: the record, which then shadows the answer, so a derivation that cites an old pull request reads it once, not
        #: at every derivation. At most `LOOKUPS_KEPT`, the oldest dropped first.
        self._keep_lookups = False
        self._looked: dict[tuple[str, int, bool], list[dict[str, Any]]] = {}
        #: When the first merge webhook of each pull request arrived, for the newest `MERGE_WEBHOOKS_KEPT` of them.
        self._merge_webhooks: dict[tuple[str, int], float] = {}
        since = (datetime.now(UTC) - window).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._hold(
            select(pull_requests).where(or_(pull_requests.c.state == "OPEN", pull_requests.c.updated_at >= since))
        )

    def _read(self, query: Any) -> list[dict[str, Any]]:
        """The records of the rows `query` selects, with their `detail` when the query selects it (None otherwise)."""
        with self._engine.connect() as db:
            return [
                {name: _plain(row[column]) for column, name in (_FIELDS | _LATER).items() if column in row}
                | {"detail": row["detail"] if "detail" in row else None}
                for row in db.execute(query).mappings()
            ]

    def _hold(self, query: Any) -> None:
        """Take the rows `query` selects into memory, replacing each held record of the same repository and number."""
        with self._holding:
            rows = self._read(query)
            with self._lock:
                self._held.update({(row["repo"], row["number"]): row for row in rows})

    def save(self, records: Iterable[dict[str, Any]]) -> None:
        """Replace each record (served names, as `find` returns them, and a `detail` when it has one) by its repository
        and number, except one that would take a merged pull request back from MERGED or a closed one back to OPEN
        from before the close (`_takes_back`). An open record's `checks` are its head's rollup (`checks_verdict`),
        whatever the record says. A record the database already holds as it is writes and announces nothing."""
        rows = [
            {
                **{column: record[name] for column, name in _FIELDS.items()},
                **{column: record.get(name) for column, name in _LATER.items()},
                "detail": record.get("detail"),
            }
            for record in records
        ]
        if not rows:
            return
        with self._saving:
            with self.timings.time("save"), self._engine.begin() as db:
                rows = [self._guarded(db, row) for row in rows]
                rows = [
                    row
                    | {
                        "checks": checks_verdict(
                            row["state"], row["checks"], row["head"], row["rollup"], row["required"]
                        )
                    }
                    for row in rows
                    if row
                ]
                rows = [row for row in rows if not self._same(db, row)]
                if rows:
                    upsert = INSERTS[db.dialect.name](pull_requests)
                    values = {name: upsert.excluded[name] for name in rows[0] if name not in ("repo", "number")}
                    with self.timings.time("lock"):
                        db.execute(upsert.on_conflict_do_update(index_elements=["repo", "number"], set_=values), rows)
                        attach(db, [(row["repo"], row["number"]) for row in rows])
                    changes.raise_change(db, changes.PULLS, {"pulls": [[row["repo"], row["number"]] for row in rows]})
            keys = [(row["repo"], row["number"]) for row in rows]
            if keys:
                self._take(keys)  # inside the lock, so `amend` never reads the record from before this save
        if keys:
            self._notify()
            for announce in self._save_listeners:
                announce(keys)

    def note_merge_webhook(self, repo: str, number: int, received_at: float) -> None:
        """Keep in memory when the pull request's first merge webhook arrived; call it before the merge is saved."""
        with self._lock:
            self._merge_webhooks.setdefault((repo, number), received_at)
            while len(self._merge_webhooks) > MERGE_WEBHOOKS_KEPT:
                del self._merge_webhooks[next(iter(self._merge_webhooks))]

    def merge_webhook_at(self, repo: str, number: int) -> float | None:
        """When the pull request's first merge webhook arrived, None when this process noted none."""
        return self._merge_webhooks.get((repo, number))

    def amend(self, repo: str, number: int, change: Callable[[dict[str, Any] | None], dict[str, Any] | None]) -> bool:
        """Save what `change` returns from the record held now (None when there is none), and say whether it saved.
        The read and the save share `save`'s lock, so another writer's save between them is never written over by a
        record read before it; `change` returning None saves nothing."""
        with self._saving:
            found = self.find(repo, number, detailed=True)
            record = change(found[0] if found else None)
            if record is not None:
                self.save([record])
            return record is not None

    @staticmethod
    def _same(db: Any, row: dict[str, Any]) -> bool:
        """Whether the database already holds `row` as it is: a save of it would change no served field."""
        stored = (
            db.execute(select(pull_requests).where(*(pull_requests.c[key] == row[key] for key in ("repo", "number"))))
            .mappings()
            .first()
        )
        return stored is not None and all(_plain(stored[column]) == value for column, value in row.items())

    @staticmethod
    def _guarded(db: Any, row: dict[str, Any]) -> dict[str, Any] | None:
        """`row` as it may be saved, or None when it would undo a pull request's end. A merged record never changes
        state, whichever writer saves: a read begun before the merge, or an event or job entry built from the record
        before it, lands after it. A closed one goes back to open only for a write no older than the close (a reopen).
        A ready one goes back to draft only for a write no older than the ready event. A write older than the stored
        record of the same head keeps its required checks and `fetched_at`: a read begun while Validate ran, saved after
        the job result event, must not put the check back to pending. A row with no rollup, or an older one than the stored, keeps
        the stored one: a `pr-checks` rollup event writes it, and so does a read that sees every required check of its
        head pass (a `passed` rollup at the read's start), which a stored `pending` or other-head rollup, or an older
        `failing` one, never outvotes a second time; a snapshot taken before a rollup never does. A read of the rollup's head begun before the rollup
        passed it never leaves a required check unposted: the push's read can land after the rollup, which names the new
        head before the record holds it, and no later rollup event comes to settle them."""
        stored = db.execute(
            select(
                *(
                    pull_requests.c[name]
                    for name in ("state", "fetched_at", "is_draft", "head", "required", "rollup", "verdict")
                )
            ).where(*(pull_requests.c[key] == row[key] for key in ("repo", "number")))
        ).first()
        if stored is None:
            return row
        fetched = stored.fetched_at.timestamp()
        if row["verdict"] is None:  # a writer that never saw the verdict record leaves it as it was
            row = row | {"verdict": stored.verdict}
        if row["rollup"] is None or (stored.rollup or {}).get("at", 0) > row["rollup"].get("at", 0):
            row = row | {"rollup": stored.rollup}
        rolled = row["rollup"] or {}

        def settled(checks: list[dict[str, Any]], fetched_at: float) -> list[dict[str, Any]]:
            if rolled.get("state") != "passed" or rolled.get("sha") != row["head"] or fetched_at >= rolled.get("at", 0):
                return checks
            return [{**c, "result": "pass"} if c["result"] in {"pending", "missing"} else c for c in checks]

        row = row | {"required": settled(row["required"], row["fetched_at"])}
        if stored.state == "MERGED":
            return row if row["state"] == "MERGED" else None
        if stored.state == "OPEN" and not stored.is_draft and row["is_draft"] and row["fetched_at"] < fetched:
            return None  # a read begun while the PR was draft, saved after the ready event
        if stored.state == "CLOSED" and row["state"] == "OPEN" and row["fetched_at"] < fetched:
            return None
        if stored.head == row["head"] and row["fetched_at"] < fetched:
            return row | {"required": settled(stored.required, fetched), "fetched_at": fetched}
        return row

    def refresh(self, keys: Iterable[tuple[str, int]]) -> None:
        """Take the database's rows of `keys` (repository, number) into memory, as after a save: the way a process that
        does not write the store sees what another one saved."""
        self._take(keys)
        self._notify()

    def _take(self, keys: Iterable[tuple[str, int]]) -> None:
        self._hold(select(pull_requests).where(tuple_(pull_requests.c.repo, pull_requests.c.number).in_(list(keys))))

    def _notify(self) -> None:
        self.rev += 1
        for listener in self._listeners:
            listener()

    def keep_listings(self) -> None:
        """Keep each listing of the records only the database holds until the process ends, for a store that refreshes
        every save another process makes (`refresh_on_save`): a store that does not would miss a row written since."""
        self._keep_listings = True

    def keep_lookups(self) -> None:
        """Keep the answer of each point lookup of a record only the database holds until the process ends, for the store
        that makes every write (the pulls worker's): a store another process writes would miss a row saved since."""
        self._keep_lookups = True

    def subscribe(self, listener: Callable[[], None]) -> None:
        """Call `listener` in the refreshing thread after each save or refresh, so an answer built from the store is
        ready before a reader asks for it."""
        self._listeners.append(listener)

    def subscribe_saves(self, listener: Callable[[list[tuple[str, int]]], None]) -> None:
        """Call `listener` with the keys of each save this store makes, never of a refresh, so the other processes
        holding the store can refresh them."""
        self._save_listeners.append(listener)

    def repos(self) -> list[str]:
        """The repositories the store holds a record of."""
        with self._engine.connect() as db:
            return list(db.execute(select(pull_requests.c.repo).distinct().order_by(pull_requests.c.repo)).scalars())

    def find(
        self,
        repo: str | None = None,
        number: int | None = None,
        state: str | None = None,
        body_contains: str | None = None,
        detailed: bool = False,
        bodies: bool = True,
    ) -> list[dict[str, Any]]:
        """The records matching every given filter, by repository then number; `body_contains` is a body substring.

        `detailed` adds each record's `detail`, which is not served: None for a record saved before it was kept.
        `bodies=False` leaves out each record's `body`, and the database never selects it, though `body_contains` still filters on it."""
        needle = body_contains.lower() if body_contains else None  # SQLite's LIKE ignores ASCII case
        with self._lock:
            if repo is not None and number is not None:  # a point lookup by key, never a walk of every held record
                point = self._held.get((repo, number))
                held = {} if point is None else {(repo, number): point}
            else:
                held = dict(self._held)
        found = [
            record
            for record in held.values()
            if repo in (None, record["repo"])
            and number in (None, record["number"])
            and state in (None, record["state"])
            and (needle is None or needle in record["body"].lower())
        ]
        if state != "OPEN" and (repo is None or number is None or (repo, number) not in held):
            found += self._stored(held, repo, number, state, needle, detailed, bodies)
        return [
            {
                name: value
                for name, value in record.items()
                if (detailed or name != "detail") and (bodies or name != "body")
            }
            for record in sorted(found, key=lambda record: (record["repo"], record["number"]))
        ]

    def cited(self, keys: Collection[tuple[str, int]]) -> dict[tuple[str, int], dict[str, Any]]:
        """The record of each (repository, number) of `keys` the store has, without its `body` and `detail`; those memory
        lacks are read together."""
        with self._lock:
            found = {key: self._held[key] for key in keys if key in self._held}
        columns = [column for column in pull_requests.c if column.name not in ("body", "detail")]
        for missing in batched(set(keys) - found.keys(), _KEYS_A_READ, strict=False):
            query = select(*columns).where(tuple_(pull_requests.c.repo, pull_requests.c.number).in_(missing))
            found |= {(record["repo"], record["number"]): record for record in self._read(query)}
        return {
            key: {name: value for name, value in record.items() if name not in ("body", "detail")}
            for key, record in found.items()
        }

    def _stored(
        self,
        held: dict[tuple[str, int], dict[str, Any]],
        repo: str | None,
        number: int | None,
        state: str | None,
        needle: str | None,
        detailed: bool,
        bodies: bool,
    ) -> list[dict[str, Any]]:
        """The records in the database matching the filters that are not in `held`; a pull request is read by its key,
        an indexed lookup, and a listing without `detail` or a body filter is kept (see `_listed`): a save or refresh
        holds each record it changes. Only a read of `detail` pays to decode it."""
        listing = self._keep_listings and number is None and not needle and not detailed
        rows = self._listed.get((repo, state, bodies)) if listing else None
        point = (
            (repo, number, bodies)
            if self._keep_lookups and repo and number is not None and state is None and not needle and not detailed
            else None
        )
        if point and (looked := self._looked.get(point)) is not None:
            return looked
        if rows is None:
            filters = {"repo": repo, "number": number, "state": state}
            columns = [
                column
                for column in pull_requests.c
                if (detailed or column.name != "detail") and (bodies or column.name != "body")
            ]
            query = select(*columns).where(
                *(pull_requests.c[name] == value for name, value in filters.items() if value is not None)
            )
            if needle:
                query = query.where(pull_requests.c.body.contains(needle, autoescape=True))
            rows = self._read(query)
            if point:
                with self._lock:
                    while len(self._looked) >= LOOKUPS_KEPT:
                        del self._looked[next(iter(self._looked))]
                    self._looked[point] = rows
            if listing and len(rows) <= (LISTING_ROWS if bodies else BODILESS_ROWS):
                with self._lock:
                    while len(self._listed) >= LISTINGS_KEPT:
                        del self._listed[next(iter(self._listed))]
                    self._listed[(repo, state, bodies)] = rows
        return [record for record in rows if (record["repo"], record["number"]) not in held]


def stored_head(engine: Engine, repo: str, number: int) -> str | None:
    """The head the database holds for `repo`'s pull request `number`, None when it holds none: read from the database,
    not a `PullStore`'s memory, which a save in another process leaves behind."""
    return _stored(engine, pull_requests.c.head, repo, number)


def stored_updated_at(engine: Engine, repo: str, number: int) -> str | None:
    """The `updatedAt` the database holds for `repo`'s pull request `number`, None when it holds none, read as
    `stored_head` reads the head."""
    return _stored(engine, pull_requests.c.updated_at, repo, number)


def _stored(engine: Engine, column: Any, repo: str, number: int) -> str | None:
    with engine.connect() as db:
        query = select(column).where(pull_requests.c.repo == repo, pull_requests.c.number == number)
        return db.execute(query).scalar()
