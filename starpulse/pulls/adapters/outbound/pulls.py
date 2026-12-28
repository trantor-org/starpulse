"""The pull requests StarPulse keeps in its own store: one verdict record (`pulls.model.verdict`) each, under its
repository, number and state. A forge adapter that keeps working values of its own extends `PullStore` with them; the
verdict record is all a reader of this store gets. `StoredPulls` reads them for a process that does not write the
store, keeping none."""

import json
import threading
from collections.abc import Callable, Collection, Iterable
from datetime import UTC, datetime, timedelta
from functools import cache, cached_property
from itertools import batched
from typing import Any

from prometheus_client import CollectorRegistry, Histogram, generate_latest
from sqlalchemy import Engine, Executable, Select, Table, bindparam, or_, select, tuple_
from sqlalchemy.dialects import postgresql, sqlite

from starpulse.event_log.database.migrate import require_migrated
from starpulse.event_log.database.pinned import connected
from starpulse.event_log.log import changes
from starpulse.event_log.metrics import series
from starpulse.event_log.schema.tables import pull_requests
from starpulse.event_log.tasks.pull_links import attach

__all__ = ["HOLD_WINDOW", "WRITE_METRIC", "PullStore", "StoredPulls", "stored_head", "stored_updated_at"]

#: The dialect's `INSERT` that takes an `ON CONFLICT` clause.
INSERTS = {"sqlite": sqlite.insert, "postgresql": postgresql.insert}
#: How long after its last update a closed or merged pull request stays in memory: about 250 a day, 12 KB each.
HOLD_WINDOW = timedelta(hours=24)


WRITE_METRIC = "starpulse_pulls_write_seconds"
WRITE_PHASES = ("lock", "save", "announce")
#: Buckets for a write that takes milliseconds when the store is idle and seconds when the host is loaded.
WRITE_BUCKETS_S = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)


@cache
def upsert_of(dialect: str, table: Table, conflict: tuple[str, ...], replaced: tuple[str, ...]) -> Executable:
    """The `INSERT` into `table` that on a `conflict` replaces the `replaced` columns, built once: each new `excluded`
    registers SQLAlchemy listeners for every column, which a save on every event would keep churning."""
    insert = INSERTS[dialect](table)
    values = {name: insert.excluded[name] for name in replaced}
    return insert.on_conflict_do_update(index_elements=list(conflict), set_=values)


@cache
def _write_seconds() -> tuple[CollectorRegistry, Histogram]:
    registry = series.registry("pulls_write")
    seconds = Histogram(
        WRITE_METRIC,
        "Seconds each pull request store write took, by phase.",
        ["phase"],
        buckets=WRITE_BUCKETS_S,
        registry=registry,
    )
    for phase in WRITE_PHASES:
        seconds.labels(phase)
    return registry, seconds


class Timings:
    """The seconds each phase of a store write took, as one histogram with a `phase` label. Every store of a process
    observes into the one, so a second store takes none of the first's counts out of the process's exposition."""

    def __init__(self) -> None:
        self.registry, self._seconds = _write_seconds()

    def time(self, phase: str) -> Any:
        """A context that observes the seconds its block takes in `phase`, however it ends."""
        return self._seconds.labels(phase).time()

    def exposition(self) -> str:
        return generate_latest(self.registry).decode()


#: How many listings of the records only the database holds a store keeps, and the most records one may hold.
LISTINGS_KEPT = 4
LISTING_ROWS = 2000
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
        #: `LISTING_ROWS` records each, the oldest dropped first, so a long history or
        #: a stream of distinct `?repo=` values never grows it.
        self._listed: dict[tuple[str | None, str | None], list[dict[str, Any]]] = {}
        self._keep_listings = False
        #: The answer of each point lookup (repository, number) of a record only the database holds, an empty
        #: one for a record it lacks, once `keep_lookups` says every write reaches this store: a save or refresh holds
        #: the record, which then shadows the answer, so a derivation that cites an old pull request reads it once, not
        #: at every derivation. At most `LOOKUPS_KEPT`, the oldest dropped first.
        self._keep_lookups = False
        self._looked: dict[tuple[str, int], list[dict[str, Any]]] = {}
        #: When the first merge webhook of each pull request arrived, for the newest `MERGE_WEBHOOKS_KEPT` of them.
        self._merge_webhooks: dict[tuple[str, int], float] = {}
        since = (datetime.now(UTC) - window).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._hold(self._query(True).where(or_(pull_requests.c.state == "OPEN", pull_requests.c.updated_on >= since)))

    def _query(self, detailed: bool) -> Select:
        """The rows records are read from; an extending store joins its own, and leaves its bulk out unless `detailed`."""
        return select(pull_requests)

    def _record(self, row: Any) -> dict[str, Any]:
        """A row as a record: the pull request's key and state, and its verdict record."""
        return {
            "repo": row["repo"],
            "number": row["number"],
            "state": row["state"],
            "updatedAt": row["updated_on"],
            "verdict": row["verdict"],
            "detail": None,
        }

    @cached_property
    def _point(self) -> Select:
        """A pull request's row by its key, without its bulk; built once, since a Detail read asks it each time."""
        columns = pull_requests.c
        return self._query(False).where(columns.repo == bindparam("repo"), columns.number == bindparam("number"))

    def _read(self, query: Any, bound: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        with connected(self._engine) as db:
            return [self._record(row) for row in db.execute(query, bound).mappings()]

    def _hold(self, query: Any) -> None:
        """Take the rows `query` selects into memory, replacing each held record of the same repository and number."""
        with self._holding:
            rows = self._read(query)
            with self._lock:
                self._held.update({(row["repo"], row["number"]): row for row in rows})

    def save(self, records: Iterable[dict[str, Any]]) -> None:
        """Replace each record (as `find` returns them) by its repository and number, except one `_admitted` refuses. A
        record the database already holds as it is writes and announces nothing."""
        records = list(records)
        if not records:
            return
        with self._saving:
            with self.timings.time("save"):
                keys = self._persist(records)
            if keys:
                self._take(keys)  # inside the lock, so `amend` never reads the record from before this save
        if keys:
            self._notify()
            for announce in self._save_listeners:
                announce(keys)

    def _persist(self, records: list[dict[str, Any]]) -> list[tuple[str, int]]:
        """Write the records that `_admitted` allows and the database does not hold as they are, and the change that tells
        the other processes, in one transaction; the (repository, number) of each written."""
        with self._engine.begin() as db:
            records = [admitted for record in records if (admitted := self._admitted(db, record))]
            records = [record for record in records if not self._same(db, record)]
            keys = [(record["repo"], record["number"]) for record in records]
            if records:
                with self.timings.time("lock"):
                    self._write(db, records)
                    attach(db, keys)
                changes.raise_change(db, changes.PULLS, {"pulls": [list(key) for key in keys]})
        return keys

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

    def _admitted(self, db: Any, record: dict[str, Any]) -> dict[str, Any] | None:
        """`record` as it may be saved, None when it may not: an extending store guards what its writers race on."""
        return record

    @staticmethod
    def _row(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "repo": record["repo"],
            "number": record["number"],
            "state": record["state"],
            "updated_on": record["updatedAt"],
            "verdict": record["verdict"],
        }

    def _same(self, db: Any, record: dict[str, Any]) -> bool:
        """Whether the database already holds `record` as it is: a save of it would change nothing."""
        row = self._row(record)
        stored = (
            db.execute(select(pull_requests).where(*(pull_requests.c[key] == row[key] for key in ("repo", "number"))))
            .mappings()
            .first()
        )
        return stored is not None and all(stored[column] == value for column, value in row.items())

    def _write(self, db: Any, records: list[dict[str, Any]]) -> None:
        rows = [self._row(record) for record in records]
        replaced = tuple(name for name in rows[0] if name not in ("repo", "number"))
        db.execute(upsert_of(db.dialect.name, pull_requests, ("repo", "number"), replaced), rows)

    def refresh(self, keys: Iterable[tuple[str, int]]) -> None:
        """Take the database's rows of `keys` (repository, number) into memory, as after a save: the way a process that
        does not write the store sees what another one saved."""
        self._take(keys)
        self._notify()

    def _take(self, keys: Iterable[tuple[str, int]]) -> None:
        self._hold(self._query(True).where(tuple_(pull_requests.c.repo, pull_requests.c.number).in_(list(keys))))

    def _notify(self) -> None:
        self.rev += 1
        for listener in self._listeners:
            listener()

    def keep_listings(self) -> None:
        """Keep each listing of the records only the database holds until the process ends, for the store that makes
        every write (the pulls worker's): a store another process writes would miss a row written since."""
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
        """Call `listener` with the keys of each save this store makes, never of a refresh."""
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
        detailed: bool = False,
    ) -> list[dict[str, Any]]:
        """The records matching every given filter, by repository then number.

        `detailed` adds each record's `detail`, which only an extending store holds."""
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
        ]
        if state != "OPEN" and (repo is None or number is None or (repo, number) not in held):
            found += self._stored(held, repo, number, state, detailed)
        return [
            {name: value for name, value in record.items() if detailed or name != "detail"}
            for record in sorted(found, key=lambda record: (record["repo"], record["number"]))
        ]

    def carried(self, repo: str, branch: str, base: str) -> bool:
        """Whether a merged pull request of `repo` took `branch` into `base`. The database filters and returns one row
        at most: a task held on an integration branch asks this on every pass over its pull requests."""
        with self._lock:
            held = [record for (name, _), record in self._held.items() if name == repo and record["state"] == "MERGED"]
        if any(record["verdict"]["base"] == base and record["verdict"]["branch"] == branch for record in held):
            return True
        columns = pull_requests.c
        query = select(columns.number).where(
            columns.repo == repo,
            columns.state == "MERGED",
            columns.verdict["base"].as_string() == base,
            columns.verdict["branch"].as_string() == branch,
        )
        with connected(self._engine) as db:
            return db.execute(query.limit(1)).first() is not None

    def cited(self, keys: Collection[tuple[str, int]]) -> dict[tuple[str, int], dict[str, Any]]:
        """The record of each (repository, number) of `keys` the store has, without its `body` and `detail`; those memory
        lacks are read together."""
        with self._lock:
            found = {key: self._held[key] for key in keys if key in self._held}
        for missing in batched(set(keys) - found.keys(), _KEYS_A_READ, strict=False):
            query = self._query(False).where(tuple_(pull_requests.c.repo, pull_requests.c.number).in_(missing))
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
        detailed: bool,
    ) -> list[dict[str, Any]]:
        """The records in the database matching the filters that are not in `held`; a pull request is read by its key,
        an indexed lookup, and a listing without `detail` is kept (see `_listed`): a save or refresh holds each record it
        changes. Only a read of `detail` pays to decode it."""
        listing = self._keep_listings and number is None and not detailed
        rows = self._listed.get((repo, state)) if listing else None
        point = (
            (repo, number)
            if self._keep_lookups and repo and number is not None and state is None and not detailed
            else None
        )
        if point and (looked := self._looked.get(point)) is not None:
            return looked
        if rows is None:
            filters = {"repo": repo, "number": number, "state": state}
            if repo is not None and number is not None and state is None and not detailed:
                rows = self._read(self._point, {"repo": repo, "number": number})
            else:
                wanted = (pull_requests.c[name] == value for name, value in filters.items() if value is not None)
                rows = self._read(self._query(detailed).where(*wanted))
            if point:
                with self._lock:
                    while len(self._looked) >= LOOKUPS_KEPT:
                        del self._looked[next(iter(self._looked))]
                    self._looked[point] = rows
            if listing and len(rows) <= LISTING_ROWS:
                with self._lock:
                    while len(self._listed) >= LISTINGS_KEPT:
                        del self._listed[next(iter(self._listed))]
                    self._listed[(repo, state)] = rows
        return [record for record in rows if (record["repo"], record["number"]) not in held]


#: One statement answering one packed row: SQLite gives up Python's interpreter lock at each row it steps.
_CITED = (
    "SELECT json_group_array(json_array(held.repo, held.number, held.state, held.updated_on, json(held.verdict))) "
    f"FROM json_each(:keys) AS asked CROSS JOIN {pull_requests.name} AS held "
    "ON held.repo = asked.value ->> 0 AND held.number = asked.value ->> 1"
)
_OPEN_COUNTS = (
    "SELECT json_group_object(repo, open) FROM "
    f"(SELECT repo, sum(state = 'OPEN') AS open FROM {pull_requests.name} GROUP BY repo)"
)


class StoredPulls:
    """Pull request records read from the database at each call, none kept, for a reader of what another process
    saves. Each call runs one statement answering one row, and reads only what it names."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def cited(self, keys: Collection[tuple[str, int]]) -> dict[tuple[str, int], dict[str, Any]]:
        """The record of each (repository, number) of `keys` the database has, as `PullStore.cited` answers it."""
        if not keys:
            return {}
        with connected(self._engine) as db:
            packed = db.exec_driver_sql(_CITED, {"keys": json.dumps(list(keys))}).scalar_one()
        return {
            (repo, number): {
                "repo": repo,
                "number": number,
                "state": state,
                "updatedAt": updated,
                "verdict": verdict,
            }
            for repo, number, state, updated, verdict in json.loads(packed)
        }

    def open_counts(self) -> dict[str, int]:
        """The open pull requests of each repository the database holds a record of, 0 for one with none."""
        with connected(self._engine) as db:
            return json.loads(db.exec_driver_sql(_OPEN_COUNTS).scalar_one())


def stored_head(engine: Engine, repo: str, number: int) -> str | None:
    """The head the database holds for `repo`'s pull request `number`, None when it holds none: read from the database,
    not a `PullStore`'s memory, which a save in another process leaves behind."""
    verdict = _stored(engine, pull_requests.c.verdict, repo, number)
    return None if verdict is None else verdict["head"]


def stored_updated_at(engine: Engine, repo: str, number: int) -> str | None:
    """The `updatedAt` the database holds for `repo`'s pull request `number`, None when it holds none, read as
    `stored_head` reads the head."""
    return _stored(engine, pull_requests.c.updated_on, repo, number)


def _stored(engine: Engine, column: Any, repo: str, number: int) -> Any:
    with engine.connect() as db:
        query = select(column).where(pull_requests.c.repo == repo, pull_requests.c.number == number)
        return db.execute(query).scalar()
