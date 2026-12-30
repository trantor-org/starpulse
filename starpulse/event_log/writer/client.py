"""A worker's side of the writer: send a named write over the socket `serve` holds beside the store, and answer as the
writer did. A write the writer may have made with no answer is sent again only when it is safe to repeat."""

import copy
import json
import os
import socket
import sqlite3
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from opentelemetry import trace
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from starpulse.event_log.database.location import WRITER_WAIT_S, writer_socket_path
from starpulse.event_log.database.pinned import writing
from starpulse.event_log.metrics import write_timing
from starpulse.event_log.outbox import outbox
from starpulse.event_log.writer.writes import Write

__all__ = [
    "WAIT_S",
    "Held",
    "WriteFailed",
    "WriteInvalid",
    "WriteOutcomeUnknown",
    "WriteRefused",
    "holding",
    "once_sent",
    "route_to_writer",
    "routes",
    "send",
    "serves",
    "write",
]

WAIT_S = WRITER_WAIT_S
_clock = time.monotonic
_routed = False
_UNHELD = object()


class Held(list[Write]):
    """The writes `holding` keeps unsent, and the steps that wait for them to land."""

    def __init__(self) -> None:
        super().__init__()
        self.then: list[Callable[[], object]] = []


_held: ContextVar[Held | None] = ContextVar("held_writes", default=None)


class WriteOutcomeUnknown(RuntimeError):
    """The writer did not answer, so the write may have been saved."""


class WriteFailed(RuntimeError):
    """The writer's write raised, so none of it landed."""


class WriteRefused(ValueError):
    """The writer refused the request without touching the store."""


class WriteInvalid(ValueError):
    """The writer judged the write and its rules refuse it, so none of it was kept. `code` is the API's code for the
    refusal, `chosen` the harness that cannot start sessions, `faults` a body's faults as Pydantic reports them and
    `skill` the one a broken board rule names, under its key `rule`."""

    def __init__(
        self,
        code: str,
        error: str,
        chosen: str = "",
        faults: list[dict[str, Any]] | None = None,
        skill: str = "",
        rule: str = "",
    ) -> None:
        super().__init__(error)
        self.code, self.chosen, self.faults, self.skill, self.rule = code, chosen, faults or [], skill, rule


def route_to_writer() -> None:
    """Send this process's writes to the writer of a store that has one: a supervised worker calls this as it starts. The
    migration, the backup and the offline verbs never do, and keep their own access."""
    global _routed
    _routed = True


def routes(database: str | None) -> bool:
    """Whether this process sends the writes of the store file `database` to its writer."""
    return _routed and database not in (None, "", ":memory:")


def serves(database: str | None) -> bool:
    """Whether `serve` holds a writer's socket for the store file `database`, whose writes this process leaves to it: a
    socket file that refuses a connection is one a killed `serve` left."""
    if database is None or not routes(database):
        return False
    with socket.socket(socket.AF_UNIX) as probe:
        probe.setblocking(False)
        try:
            probe.connect(str(writer_socket_path(database)))
        except BlockingIOError:  # held, with its backlog full
            return True
        except FileNotFoundError, ConnectionRefusedError:
            return False
    return True


def write(engine: Engine, change: Write, direct: Callable[[], Write | None] | None = None) -> Any:
    """Make `change` on `engine`'s store: by its writer when this process routes to one that `serve` holds a socket
    for, which judges it, else here. Here `direct`, the Python rules, judges it and names the write to apply, None for one
    that only judged; without it `change` applies as it is. Answers what the write answers."""
    if (answer := send(engine.url.database, change, _UNHELD)) is not _UNHELD:
        return answer
    if (here := change if direct is None else direct()) is None:
        return None
    with writing(engine) as db:
        return here.apply(db)


@contextmanager
def holding() -> Generator[Held]:
    """Keep each write this thread sends while the block runs, unsent, answering it the `held` its class declares. The
    writes are the caller's to send as one `WriteTogether`, and to run `then` once they land; a block that raises sends
    nothing."""
    token = _held.set(held := Held())
    try:
        yield held
    finally:
        _held.reset(token)


def once_sent(step: Callable[[], object]) -> None:
    """Run `step`, which reads what this thread's writes left: now, or inside `holding` once they have been sent."""
    if (held := _held.get()) is None:
        step()
    else:
        held.then.append(step)


def send(database: str | None, change: Write, unheld: Any = None) -> Any:
    """What the writer of the store file `database` answered for making `change`, True for a write that answers nothing
    more; `unheld` when no writer holds it, so the caller makes it itself. Raises `WriteOutcomeUnknown`, `WriteFailed`,
    `WriteRefused`, `WriteInvalid`, and `OperationalError` for a store the writer could not write, as a write of the
    caller's own would."""
    if database is None or not routes(database):
        return unheld
    if (held := _held.get()) is not None:
        if change.held is None:  # sent now, it would land ahead of the writes it goes with, and outlive their refusal
            raise WriteFailed(f"{change.name} is not made with other writes")
        held.append(change)
        return copy.deepcopy(change.held)
    path, message = writer_socket_path(database), change.message()
    sent = _clock()
    deadline = sent + WAIT_S
    taken = False  # a writer may hold an earlier send of it
    while (left := deadline - _clock()) > 0:
        try:
            reply, sending = _exchange(path, message, left)
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            if not taken:
                return unheld
            raise WriteOutcomeUnknown("the writer is gone") from exc
        except BlockingIOError:  # the socket's backlog is full
            time.sleep(0.01)  # adr-exempt: retry
            continue
        except TimeoutError as exc:
            raise WriteOutcomeUnknown(f"the writer did not answer in {WAIT_S:.0f} s") from exc
        except (ConnectionError, EOFError) as exc:
            taken = True
            if change.repeatable:
                continue
            raise WriteOutcomeUnknown("the writer went before answering") from exc
        if "resend" not in reply:
            _record(reply.get("timed"))
            if lock := reply.get("lock"):  # what the writer timed, recorded here since it serves no metrics
                # the whole exchange less its work; a writer of the release before names none, only the wait for its start
                took = _clock() - sent
                waited = took - lock["worked"] if "worked" in lock else lock["waited"]
                write_timing.observe("writer", waited, lock.get("held"))
                _trace(change.name, took, waited, lock, sending)
            answer = _answered(reply)
            return change.resent(answer) if taken else answer
    raise WriteOutcomeUnknown(f"the writer did not answer in {WAIT_S:.0f} s")


def _trace(name: str, took: float, waited: float, lock: dict[str, float], sending: float) -> None:
    """Add a write that `took` seconds, ending now, to the trace of the request that made it, as a span of its own."""
    if not trace.get_current_span().is_recording():  # a write outside a request is no span of its own
        return
    ended = time.time_ns()
    attributes = {"starpulse.write": name, "starpulse.writer_wait_seconds": waited}
    if "held" in lock:
        attributes["starpulse.writer_hold_seconds"] = lock["held"]
    if "answered" in lock:  # a writer of the release before names none
        queued, answering = lock["waited"], max(0.0, ended / 1e9 - lock["answered"])
        attributes["starpulse.writer_send_seconds"] = sending
        attributes["starpulse.writer_unread_seconds"] = max(0.0, waited - sending - queued - answering)
        attributes["starpulse.writer_queue_seconds"] = queued
        attributes["starpulse.writer_answer_seconds"] = answering
    span = trace.get_tracer("starpulse").start_span(
        "store_write", start_time=ended - int(took * 1e9), attributes=attributes
    )
    span.end(end_time=ended)


def _record(timed: dict[str, list] | None) -> None:
    """Record what the writer timed of its own publishes and deletes, which it hands one caller's answer."""
    if timed is None:
        return
    for seconds in timed["published"]:
        outbox.LATENCY.labels("writer").observe(seconds)
    for waited, held in timed["writes"]:
        write_timing.observe("writer", waited, held)


def _exchange(path: Path, message: bytes, wait: float) -> tuple[dict[str, Any], float]:
    """The writer's reply to `message`, over a connection of its own, and the seconds it took to hand it over."""
    started = _clock()
    if path.stat().st_uid != os.getuid():  # `/tmp` is every user's: another's socket must not take a write
        raise PermissionError(f"{path} is another user's socket")
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(wait)
        connection.connect(str(path))
        with suppress(BrokenPipeError):  # answered and closed before it read the whole request: the reply is waiting
            connection.sendall(message)
        sending = _clock() - started
        received = bytearray()
        while not received.endswith(b"\n"):
            if not (chunk := connection.recv(65536)):
                raise EOFError
            received += chunk
    return json.loads(received), sending


def _answered(reply: dict[str, Any]) -> Any:
    if "ok" in reply:
        return reply["ok"]
    if "refused" in reply:
        raise WriteRefused(reply["refused"])
    if "invalid" in reply:
        raise WriteInvalid(**reply["invalid"])
    failed = reply["failed"]
    if failed["type"] == "OperationalError":
        raise OperationalError(None, None, sqlite3.OperationalError(failed["error"]))
    raise WriteFailed(f"{failed['type']}: {failed['error']}")
