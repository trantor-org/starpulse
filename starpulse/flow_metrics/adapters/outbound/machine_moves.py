"""`starpulse_machine_moves_total` and `starpulse_machine_move_seconds_total` of the machines that keep only their latest
event, counted as each move is recorded.

Each process that records a move keeps its own counts and writes them, in the move's transaction, to the state row
`machine_moves.<ROLE>`; the Page API sums every role's row on `/metrics`. A restart starts its role's counts at zero.
"""

import sys
import time
from collections import defaultdict
from pathlib import Path

from sqlalchemy import Connection
from sqlalchemy.dialects import sqlite

from starpulse.event_log.tables import worker_state

__all__ = ["PREFIX", "ROLE", "add"]

PREFIX = "machine_moves."
#: The command that started this process, which names the row it keeps its counts in.
ROLE = ".".join([Path(sys.argv[0]).stem, *(a for a in sys.argv[1:3] if not a.startswith("-"))])

#: This process's counts per role and database, so a store opened twice on one file keeps one row.
_counts: defaultdict[tuple[str, str], defaultdict[tuple[str, str, str], list[float]]] = defaultdict(
    lambda: defaultdict(lambda: [0, 0.0])
)


#: Built once: `add` runs in a move's transaction, under the store's write lock.
_INSERT = sqlite.insert(worker_state)
_KEEP = _INSERT.on_conflict_do_update(
    index_elements=[worker_state.c.name],
    set_={
        "state": _INSERT.excluded.state,
        "version": worker_state.c.version + 1,
        "updated_at": _INSERT.excluded.updated_at,
    },
)


def add(db: Connection, machine: str, before: str, after: str, seconds: float) -> None:
    """Count one move of `machine` from `before` to `after` ('' when unknown), `seconds` after the one before, and keep
    this process's counts in `db`'s transaction."""
    counts = _counts[ROLE, str(db.engine.url)]
    cell = counts[machine, before, after]
    cell[0] += 1
    cell[1] += max(seconds, 0.0)
    rows = [[*key, n, total] for key, (n, total) in counts.items()]
    db.execute(_KEEP, {"name": PREFIX + ROLE, "state": rows, "version": 1, "updated_at": time.time()})
