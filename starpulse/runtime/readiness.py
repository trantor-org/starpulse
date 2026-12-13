"""Whether `serve` can serve the board, as `GET /api/health` and `starpulse rehearse` read it.

A server is ready when the event log opened at the schema head or past it (a store a newer release's migrate moved
ahead stays ready: migrations only add, so the release being replaced still reads it), the Board is assembled, the Board context (the writer of
the Start Criteria dating) has started and every other supervised context has started. Each context records its start
in the `ready:<boot>` worker state of the boot token `serve` handed it (`hold.BOOT_ENV`), so a stamp an earlier `serve` left in
the store, or one a rehearsal copied from the live store, never counts, and another `serve` on the same store never
replaces this one's. A `serve` that re-executes and adopts a
child the old image started keeps that child's token; it drops that boot's stamps (`forget_starts`) unless it adopts
the `contexts` child, whose stamps stay true. A re-exec hands over every child, replaced ones included, so it drops none
unless a child had died before it. A server started without `serve` has no token and checks no context.
"""

import os
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from starpulse.event_log import lock_holders
from starpulse.event_log.migrate import StoreNotMigrated
from starpulse.runtime.hold import RESTARTED_ENV

if TYPE_CHECKING:
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.event_log.event_log import EventLog

#: The worker state of one boot (`ready:<boot>`) holds, by context, the restart time (`hold.RESTARTED_ENV`) that context
#: started under: a reload keeps the boot token, so only this tells its replacements from the contexts they replace.
READY_STATE = "ready"


def _row(boot: str) -> str:
    return f"{READY_STATE}:{boot}"


def forget_starts(url: str, boot: str) -> None:
    """Drop every context's stamp of `boot` in the store at `url`: a `serve` that keeps its boot token across a re-exec
    (`hold.boot_token`) counts only the contexts its new image starts. Raises on a database error."""
    from starpulse.event_log.event_log import EventLog

    EventLog(url).delete_state(_row(boot))


#: The worker state holding, by worker, `[boot, exit code]` of a worker that exited non-zero soon after it started in
#: that boot (`serve`'s supervisor writes it, `null` once the restart has run stable). Readiness names it `CRASHED`, apart
#: from a context still starting, so a release that crashes is told from one that is slow.
EXITED_STATE = "exited"
CRASHED = "crashed"


def record_exit(url: str, boot: str, worker: str, code: int | None) -> None:
    """Record that `worker` exited with `code` in boot `boot`, or with `None` that its restart has run stable. Raises on a
    database error."""
    from starpulse.event_log.event_log import EventLog

    EventLog(url).put_state_entry(EXITED_STATE, worker, None if code is None else [boot, code])


#: The context whose process is the one writer of the Board's dating; `/api/health` names it apart from the others.
WRITER = "board"


def stamp(log: EventLog, context: str, boot: str) -> None:
    """Record that `context` started in the boot `boot`."""
    log.put_state_entry(_row(boot), context, os.environ.get(RESTARTED_ENV, boot))


def _part(ready: bool, detail: str) -> dict[str, Any]:
    return {"ready": ready, "detail": detail}


def _store(log: EventLog) -> dict[str, Any]:
    try:
        _ = (
            log.engine
        )  # an open refuses a store below the head; one a newer release's migrate moved ahead stays readable
    except StoreNotMigrated as exc:
        return _part(False, str(exc))
    return _part(True, "opened at or past the schema head")


def _started(log: EventLog, expected: Sequence[str], boot: str, restart: str | None) -> list[str]:
    """The contexts of `expected` that did not stamp `boot`, or, with `restart`, not under that restart."""
    try:
        _, kept = log.state(_row(boot))
    except SQLAlchemyError:  # no `worker_state` table: the store component names why
        kept = None
    stamps = kept if isinstance(kept, dict) else {}
    return [c for c in expected if c not in stamps or (restart is not None and stamps[c] != restart)]


def _crashed(log: EventLog, boot: str) -> list[str]:
    """Each worker that exited non-zero in `boot` and has not run stable since, as `name (exit code)`."""
    try:
        _, kept = log.state(EXITED_STATE)
    except SQLAlchemyError:  # no `worker_state` table: the store component names why
        return []
    exits = kept if isinstance(kept, dict) else {}
    return [
        f"{worker} (exit {value[1]})" for worker, value in exits.items() if isinstance(value, list) and value[0] == boot
    ]


def readiness(
    log: EventLog, feed: BoardFeed, contexts: Sequence[str], boot: str | None, restart: str | None = None
) -> Callable[[], dict[str, Any]]:
    """The reader of the report `{ready, components}`, each component `{ready, detail}`; it reads, never writes.

    `contexts` is every context `serve` supervises, `boot` the token they stamp, or `None` when no `serve` started this
    process. With `restart`, a context counts only once it started under that restart."""

    def report() -> dict[str, Any]:
        if boot is None:
            writer = contexts_part = _part(True, "not supervised")
        else:
            missing = _started(log, contexts, boot, restart)
            writer = (
                _part(False, "not started")
                if WRITER in missing
                else _part(True, "started" if WRITER in contexts else "not run here")
            )
            others = [context for context in missing if context != WRITER]
            crashed = _crashed(log, boot)
            details = [f"{CRASHED}: {', '.join(crashed)}"] if crashed else []
            details += [f"not started: {', '.join(others)}"] if others else []
            contexts_part = _part(False, "; ".join(details)) if details else _part(True, "all started")
        components = {
            "store": _store(log),
            "board": _part(feed.ready.is_set(), "assembled" if feed.ready.is_set() else "not assembled"),
            "writer": writer,
            "contexts": contexts_part,
        }
        judged = {"ready": all(part["ready"] for part in components.values()), "components": components}
        database = make_url(log.url).database
        if database and (named := lock_holders.migration(database)):  # asked by a client whose write timed out
            judged["migration"] = named
        return judged

    return report
