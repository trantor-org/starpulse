"""Whether `serve` can serve the board, as `GET /api/v1/health` reads it.

A server is ready when the event log opened at the schema head or past it (a store a newer release's migrate moved
ahead stays ready: migrations only add, so the release being replaced still reads it), the Board is assembled, the Board context (the writer of
the Start Criteria dating) has started and every other supervised context has started. Each context records its start
in the `ready.<boot>` map of the `state` bucket (`kept`), under the boot token `serve` handed it (`hold.BOOT_ENV`), so a stamp an earlier `serve` left in
the store, or one copied from another store, never counts, and another `serve` on the same store never
replaces this one's. A `serve` that re-executes and adopts a
child the old image started keeps that child's token; it drops that boot's stamps (`forget_starts`) unless it adopts
the `contexts` child, whose stamps stay true. A re-exec hands over every child, replaced ones included, so it drops none
unless a child had died before it. A server started without `serve` has no token and checks no context.
"""

import logging
import os
import threading
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy.engine import make_url

from starpulse.event_log.database import lock_holders
from starpulse.event_log.database.migrate import StoreNotMigrated
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.state import kept
from starpulse.event_log.wakes.wake import RETRY_DELAY
from starpulse.runtime.supervising.hold import RESTARTED_ENV

if TYPE_CHECKING:
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.event_log.log.event_log import EventLog
    from starpulse.event_log.state.bucket import Bucket

logger = logging.getLogger(__name__)

#: The map of one boot (`ready.<boot>`) holds, by context, the restart time (`hold.RESTARTED_ENV`) that context
#: started under: a reload keeps the boot token, so only this tells its replacements from the contexts they replace.
READY_STATE = "ready"


def _row(boot: str) -> str:
    return f"{READY_STATE}.{kept.token(boot)}"


def forget_starts(state: Bucket, boot: str) -> None:
    """Drop every context's stamp of `boot`: a `serve` that keeps its boot token across a re-exec (`hold.boot_token`)
    counts only the contexts its new image starts. Raises `stream.Unavailable`."""
    for context in kept.load_map(state, _row(boot)):
        kept.keep_entry(state, _row(boot), context, None)


#: The map holding, by worker, `[boot, exit code]` of a worker that exited non-zero soon after it started in
#: that boot (`serve`'s supervisor writes it, `null` once the restart has run stable). Readiness names it `CRASHED`, apart
#: from a context still starting, so a release that crashes is told from one that is slow.
EXITED_STATE = "exited"
CRASHED = "crashed"


def record_exit(state: Bucket, boot: str, worker: str, code: int | None) -> None:
    """Record that `worker` exited with `code` in boot `boot`, or with `None` that its restart has run stable. Raises
    `stream.Unavailable`."""
    kept.keep_entry(state, EXITED_STATE, worker, None if code is None else [boot, code])


#: The context whose process is the one writer of the Board's dating; `/api/v1/health` names it apart from the others.
WRITER = "board"


def stamp(state: Bucket, context: str, boot: str) -> None:
    """Record that `context` started in the boot `boot`. A bucket that does not answer yet (the NATS server `serve`
    supervises still starting) is asked again on a thread until it takes the stamp, so the context starts anyway."""
    started = os.environ.get(RESTARTED_ENV, boot)
    try:
        kept.keep_entry(state, _row(boot), context, started)
    except Unavailable:
        threading.Thread(
            target=_stamp_later, args=(state, context, boot, started), name="ready-stamp", daemon=True
        ).start()


def _stamp_later(state: Bucket, context: str, boot: str, started: str) -> None:
    while True:
        time.sleep(RETRY_DELAY)  # adr-exempt: retry
        try:
            kept.keep_entry(state, _row(boot), context, started)
            return
        except Unavailable as exc:
            logger.warning("readiness: the start of %s was not stamped yet, retrying: %s", context, exc)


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


def _started(state: Bucket, expected: Sequence[str], boot: str, restart: str | None) -> list[str]:
    """The contexts of `expected` that did not stamp `boot`, or, with `restart`, not under that restart; all of them while
    the bucket cannot be read."""
    try:
        stamps = kept.load_map(state, _row(boot))
    except Exception:
        stamps = {}
    return [c for c in expected if c not in stamps or (restart is not None and stamps[c] != restart)]


def _crashed(state: Bucket, boot: str) -> list[str]:
    """Each worker that exited non-zero in `boot` and has not run stable since, as `name (exit code)`."""
    try:
        exits = kept.load_map(state, EXITED_STATE)
    except Exception:  # the bucket that cannot be read leaves the contexts not started
        return []
    return [
        f"{worker} (exit {value[1]})" for worker, value in exits.items() if isinstance(value, list) and value[0] == boot
    ]


def readiness(
    log: EventLog,
    state: Bucket,
    feed: BoardFeed,
    contexts: Sequence[str],
    boot: str | None,
    restart: str | None = None,
) -> Callable[[], dict[str, Any]]:
    """The reader of the report `{ready, components}`, each component `{ready, detail}`; it reads, never writes.

    `contexts` is every context `serve` supervises, `boot` the token they stamp, or `None` when no `serve` started this
    process. With `restart`, a context counts only once it started under that restart."""

    def report() -> dict[str, Any]:
        if boot is None:
            writer = contexts_part = _part(True, "not supervised")
        else:
            missing = _started(state, contexts, boot, restart)
            writer = (
                _part(False, "not started")
                if WRITER in missing
                else _part(True, "started" if WRITER in contexts else "not run here")
            )
            others = [context for context in missing if context != WRITER]
            crashed = _crashed(state, boot)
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
