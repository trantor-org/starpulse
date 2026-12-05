"""The deltas the Board writer's feed published, kept in the instance store so the API's streams replay what a page
missed."""

from collections.abc import Sequence

from pydantic_core import from_json
from sqlalchemy import Engine, delete, func, insert, select

from starpulse.event_log.event_log import unpooled_engine
from starpulse.event_log.readmodel.tables import SNAPSHOT_TABLES, snapshot_deltas
from starpulse.event_log.table_registry import empty_unless_stamped, stamped

_HEAD = f'SELECT max("seq") FROM "{snapshot_deltas.name}"'
# One row however many deltas are replayed: the driver releases the GIL around every row it steps. Stored JSON holds no
# raw U+001E, so it separates the deltas' texts.
_SINCE = (
    'SELECT json_group_array(json_array("seq", "kind") ORDER BY "seq"), group_concat("data", char(30) ORDER BY "seq") '
    f'FROM "{snapshot_deltas.name}" WHERE "seq" > :seq'
)

#: The deltas kept behind the newest, so a page that read the board a moment ago still replays what followed; a cursor
#: older than that reads a fresh board.
KEEP = 500


def build(engine: Engine) -> None:
    """Empty the stored deltas when they were not stored under this table definition: the Board writer stores a
    `snapshot` delta again at its start. A machine or fold change leaves them as they are."""
    empty_unless_stamped(engine, "snapshots", SNAPSHOT_TABLES)


def built(engine: Engine) -> bool:
    """Whether the stored deltas are the ones `build` leaves: stored under this table definition."""
    return stamped(engine, "snapshots", SNAPSHOT_TABLES)


class SnapshotStore:
    def __init__(self, engine: Engine, keep: int = KEEP) -> None:
        self._engine, self.keep = engine, keep
        self._writer = unpooled_engine(engine)

    def save(self, changes: Sequence[tuple[str, dict]]) -> int:
        """Append `changes` as deltas and prune the deltas behind the window, in one transaction. Returns the sequence of
        the newest."""
        with self._writer.begin() as db:
            head = db.execute(select(func.max(snapshot_deltas.c.seq))).scalar() or 0
            if changes:
                db.execute(
                    insert(snapshot_deltas),
                    [{"seq": head + n, "kind": kind, "data": data} for n, (kind, data) in enumerate(changes, 1)],
                )
                head += len(changes)
            db.execute(delete(snapshot_deltas).where(snapshot_deltas.c.seq <= head - self.keep))
        return head

    def head(self) -> int:
        """The sequence of the newest delta, 0 while there is none."""
        with self._engine.connect() as db:
            return db.exec_driver_sql(_HEAD).scalar() or 0

    def since(self, seq: int) -> list[tuple[int, str, dict]]:
        """The retained deltas after `seq`, oldest first, as (seq, kind, data)."""
        with self._engine.connect() as db:
            held, texts = db.exec_driver_sql(_SINCE, {"seq": seq}).one()
        stored = texts.split("\x1e") if texts else []
        return [(at, kind, from_json(data)) for (at, kind), data in zip(from_json(held), stored, strict=True)]
