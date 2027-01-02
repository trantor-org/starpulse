"""The signals a running `starpulse serve` takes, and the `starpulse reload` verb that sends them.

`serve` reloads on `SIGHUP` and holds (stops every child until the next reload) on `SIGUSR1`. A signal carries no reply, so
it keeps a state file beside its history store (`<database file>.serve.json`): its process id and start time, an id of the
image now running, and the result of the last reload and the last hold. `starpulse reload` reads the same config for the
store, signals the process the file names and waits for the result of a run that began after it asked. Only a user
allowed to signal that process can reload it.
"""

import argparse
import json
import logging
import os
import select
import signal
import sys
import threading
import time
import tomllib
import uuid
from pathlib import Path
from queue import SimpleQueue
from typing import Any, Protocol

import psutil

from starpulse.event_log.database.location import database_url, sqlite_file
from starpulse.event_log.wakes.watch import DirectoryWatch, open_directory_watch
from starpulse.runtime.config.file import SETTINGS, discover, from_environment
lazy from starpulse.runtime.supervising.closure import ReloadError

logger = logging.getLogger(__name__)

_TIMEOUT = 120.0  # a reload replaces every child together
NOT_RUNNING, FAILED = 1, 2  # `starpulse reload` exit codes; success is 0
LISTENING = "serve takes reload signals as pid"  # logged once a reload can reach this image
_VERBS = {signal.SIGHUP: "reload", signal.SIGUSR1: "hold"}
_SIGNALS = {verb: number for number, verb in _VERBS.items()}
_CHECK_S = 1.0  # how often a caller looks for a supervisor that died without writing
_NO_WATCH_S = 0.05  # the same on a platform with no file watch


class Reloadable(Protocol):
    def reload(self) -> dict[str, Any]: ...

    def hold(self) -> None: ...

    def reexec(self) -> None: ...


def state_file(url: str) -> Path:
    """The state file of the `serve` whose history store `url` names. Raises `ValueError` for a URL that is no SQLite
    file."""
    database = sqlite_file(url)
    return database.with_name(f"{database.name}.serve.json")


class Control:
    """The signal handling of one supervisor, whose state it keeps in `state`.

    `listen` is called first, on the main thread and before any child starts: a child would inherit the signals a
    re-executing `serve` blocked. `start` runs what was asked since, and everything after, one at a time on a thread."""

    def __init__(self, state: Path, supervisor: Reloadable) -> None:
        self._state = state
        self._supervisor = supervisor
        self._requests: SimpleQueue[str | None] = SimpleQueue()
        self._previous: dict[int, Any] = {}
        self._written: dict[str, Any] = {}

    def listen(self) -> None:
        for number, verb in _VERBS.items():  # `SimpleQueue.put` is safe to call from a signal handler
            self._previous[number] = signal.signal(number, lambda _number, _frame, verb=verb: self._requests.put(verb))
        signal.pthread_sigmask(signal.SIG_UNBLOCK, _VERBS)

    def start(self) -> None:
        process = psutil.Process()
        identity = {"pid": process.pid, "process": process.create_time()}
        held = _read(self._state)
        kept = held["results"] if held and all(held[key] == value for key, value in identity.items()) else {}
        if not kept and (other := _running(self._state)) and other["pid"] != process.pid:
            logger.warning("serve %d takes the reload signals of this history store: this one takes none", other["pid"])
            return
        self._written = {**identity, "image": uuid.uuid4().hex, "results": kept}
        self._write()
        logger.info("%s %d", LISTENING, process.pid)
        threading.Thread(target=self._run, name="starpulse-control", daemon=True).start()

    def queued(self) -> bool:
        """Whether a request waits behind the one now running."""
        return not self._requests.empty()

    def hand_over(self) -> None:
        """Block the signals in this thread, which is about to replace the process: the next image inherits the block, so
        a signal that arrives before it listens waits for it instead of killing it."""
        signal.pthread_sigmask(signal.SIG_BLOCK, _VERBS)

    def stop(self) -> None:
        self._requests.put(None)
        if threading.current_thread() is threading.main_thread():
            for number, handler in self._previous.items():
                signal.signal(number, handler)

    def _run(self) -> None:
        while (verb := self._requests.get()) is not None:
            try:
                self._serve(verb)
            except Exception:  # a state file that cannot be written must not end the thread the next signal needs
                logger.exception("could not %s", verb)

    def _serve(self, verb: str) -> None:
        began = time.monotonic_ns()  # one clock for every process of the machine
        try:
            if verb == "hold":
                self._supervisor.hold()
                report: dict[str, Any] = {"supervisor": "held"}
            else:
                report = self._supervisor.reload()
        except ReloadError as exc:
            self._answer(verb, {"began": began, "error": str(exc)})
            return
        except Exception as exc:  # noqa: BLE001 - any reload fault is a failed reload the caller must hear of
            logger.exception("%s failed", verb)
            self._answer(verb, {"began": began, "error": f"{verb} failed: {exc!r}"})
            return
        try:
            self._answer(verb, {"began": began, "report": report})
        finally:  # an unwritten answer must not leave the halted supervisor without its children
            if report["supervisor"] == "re-executed":
                self._supervisor.reexec()  # after the answer: the next image keeps it for a caller still reading

    def _answer(self, verb: str, result: dict[str, Any]) -> None:
        self._written["results"][verb] = result
        self._write()

    def _write(self) -> None:
        partial = self._state.with_name(f"{self._state.name}.{os.getpid()}")
        partial.write_text(json.dumps(self._written))
        os.replace(partial, self._state)


def _read(state: Path) -> dict[str, Any] | None:
    try:
        return json.loads(state.read_text())
    except OSError, ValueError:
        return None


def _running(state: Path) -> dict[str, Any] | None:
    """What `state` holds while the process that wrote it runs: a pid another process took since is not it."""
    if (held := _read(state)) is None:
        return None
    try:
        process = psutil.Process(held["pid"])
        # a zombie keeps its pid and start time until its parent reaps it, and answers nothing
        gone = process.create_time() != held["process"] or process.status() == psutil.STATUS_ZOMBIE
    except psutil.Error:
        return None
    return None if gone else held


def main(argv: list[str]) -> int:
    """`starpulse reload`: ask the running supervisor to replace what changed and print what it did (JSON)."""
    parser = argparse.ArgumentParser(
        prog="starpulse reload",
        description="Replace the serve children whose code changed, reload in place those whose config changed, and "
        "re-execute serve when its own code changed. Prints what each did as JSON.",
    )
    parser.add_argument("--config", type=Path, default=None, help="the config serve was started with")
    parser.add_argument("--hold", action="store_true", help="stop every child until the next reload instead")
    args = parser.parse_args(argv)
    try:
        state = _state_of(args.config)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"starpulse reload: {args.config or SETTINGS}: {exc}\n")
        return FAILED
    return _ask(state, "hold" if args.hold else "reload")


def _state_of(config: Path | None) -> Path:
    # read alone: loading the whole config imports pydantic and SQLAlchemy, a second of a deploy's reload, and the
    # replacement children load and check it whole anyway
    config = discover(config)
    configured = from_environment("database_url") or (
        tomllib.loads(config.read_text()).get("database_url") if config else None
    )
    if configured is not None and not isinstance(configured, str):
        raise ValueError(f"database_url {configured!r} is not a string")
    return state_file(database_url(configured, config.parent if config else Path.cwd()))


def _ask(state: Path, verb: str) -> int:
    """Signal the supervisor `state` names to `verb`, and print the answer of a run that began after this asked. A
    re-execution drops what its old image had queued, so an image that appears with no answer is signalled again."""
    since = time.monotonic_ns()
    held = _running(state)
    if held is None:
        sys.stderr.write(f"starpulse reload: no supervisor is running ({state})\n")
        return NOT_RUNNING
    watch = open_directory_watch([state.parent])
    try:
        return _await(state, verb, since, held, watch)
    finally:
        if watch:
            watch.close()


def _await(state: Path, verb: str, since: int, held: dict[str, Any] | None, watch: DirectoryWatch | None) -> int:
    signalled = None
    while held is not None:
        if (result := held["results"].get(verb)) and result["began"] >= since:
            return _print(result)
        if time.monotonic_ns() - since >= _TIMEOUT * 1e9:
            sys.stderr.write(f"starpulse reload: the supervisor did not answer in {_TIMEOUT:.0f} s ({state})\n")
            return FAILED
        if held["image"] != signalled:
            signalled = held["image"]
            try:
                os.kill(held["pid"], _SIGNALS[verb])
            except ProcessLookupError:
                pass  # the next look finds it gone
            except PermissionError:
                sys.stderr.write(f"starpulse reload: not allowed to signal serve, pid {held['pid']}\n")
                return FAILED
        _wait(watch)
        held = _running(state)
    # a supervisor that re-executes reads as gone for a moment after it answered: the answer it wrote still stands
    if (result := ((_read(state) or {}).get("results") or {}).get(verb)) and result["began"] >= since:
        return _print(result)
    sys.stderr.write("starpulse reload: serve is stopping: the supervisor exited before it answered\n")
    return FAILED


def _wait(watch: DirectoryWatch | None) -> None:
    """Until the store's directory changes, or a short while: a supervisor that died wrote nothing."""
    if watch is None:
        # adr-exempt: handshake
        time.sleep(_NO_WATCH_S)
        return
    if select.select([watch], [], [], _CHECK_S)[0]:
        watch.drain()


def _print(result: dict[str, Any]) -> int:
    if "error" in result:
        sys.stderr.write(f"starpulse reload: {result['error']}\n")
        return FAILED
    sys.stdout.write(json.dumps(result["report"]) + "\n")
    if refused := result["report"].get("refused"):  # the rest of the reload stands
        sys.stderr.write(f"starpulse reload: {refused}\n")
        return FAILED
    return 0
