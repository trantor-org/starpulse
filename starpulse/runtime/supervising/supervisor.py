"""`serve` as a supervisor of its child processes: `writer` (the store's writes), `api` (the API,
`starpulse api`), `contexts` (every background context but one as a thread), `pulls` (the Pulls context and its task
actor); all but `api` run as `starpulse worker <name>`.

A child is started by `spawn` (`spawn_child`: a `subprocess`) with a pipe it exits on when `serve` dies, restarted with a growing delay when it exits and stopped with
`serve`. Past its soft memory limit a child is replaced (the Page API starts its replacement beside it; `contexts` and `pulls` start their replacement on standby, which prepares read-only and
takes the writer role and leases only once the old one has ended); past its hard
limit it is killed and restarted. The run adapters a `[[runs]]` instance configures are threads of `contexts`
(`starpulse.runtime.workers.contexts`), named by `adapter_contexts`.

`starpulse reload` (`starpulse.runtime.supervising.control`) calls `Supervisor.reload`: it replaces every child together from the
installed code and re-executes `serve`, as the ADR "StarPulse Supervises Its Own Context Workers" decides, reading and
hashing no code to choose which. A child in `keeps` (the NATS server) stays running: the next image replaces it only
when the stamp of what it was started on differs from its own release's.
"""

import logging
import os
import select
import selectors
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from starpulse.event_log.database.location import WRITER_WAIT_S
from starpulse.event_log.wakes.process_exit import ExitWatch
from starpulse.runs.model import opt_in
from starpulse.runtime.config.loading import Config, MemoryLimit, runs_adapter
from starpulse.runtime.nats_server.server import CHILD as NATS
from starpulse.runtime.supervising import launch
from starpulse.runtime.supervising.closure import ReloadError
from starpulse.runtime.supervising.control import Control
from starpulse.runtime.supervising.hold import (
    ADOPT_ENV,
    GO_FD_ENV,
    KEPT_ENV,
    LISTEN_FD_ENV,
    READY_FD_ENV,
    RESTARTED_ENV,
    SERVED,
    SERVES_LATER,
    Adopted,
    supervised_env,
)
from starpulse.runtime.supervising.memory import memory_reader

logger = logging.getLogger(__name__)


#: The children `serve` supervises, in start order: the writer first, since the others write through it.
WORKER_CONTEXTS = ("writer", "api", "contexts", "pulls")

_MB = 1024 * 1024

#: The least seconds a child gets to stop. The writer first commits and answers the write it has read, which waits out a
#: locked store as long as its caller does.
_LEAST_GRACE_S = {"writer": WRITER_WAIT_S}

#: Seconds `_run` sleeps at most when a child's exit cannot be watched, so `tick` still polls it.
_WATCH_RETRY = 1.0

#: Times a reload starts a replacement again that exited `EX_TEMPFAIL` (a store its old child still wrote) before serving.
_BUSY_RETRIES = 2


def adapter_contexts(config: Config) -> list[str]:
    """The opt-in worker of each run adapter a `[[runs]]` instance of `config` names, once each, in config order."""
    workers = [opt_in.worker_of(runs_adapter(instance.type)) for instance in config.runs if instance.type]
    return list(dict.fromkeys(worker for worker in workers if worker))


def worker_commands(config_path: Path | None) -> dict[str, list[str]]:
    """The command of each child `serve` supervises (`WORKER_CONTEXTS`): the writer, the Page API, the one `contexts` process,
    which runs the contexts the config names (`starpulse.runtime.workers.contexts.contexts_of`), the `pulls` process, which runs
    the Pulls context and its task actor alone so no other context's threads share its GIL."""
    tail = ["--config", str(config_path)] if config_path else []
    return {
        context: [launch.interpreter(), "-m", "starpulse", *([] if context == "api" else ["worker"]), context, *tail]
        for context in WORKER_CONTEXTS
    }


def spawn_child(
    command: Sequence[str],
    listening: socket.socket | None = None,
    ready: int | None = None,
    go: int | None = None,
    held: Mapping[str, socket.socket] | None = None,
) -> subprocess.Popen:
    """Start a child that dies with `serve` (its stdin pipe closes) and sits outside the terminal's process group.

    A `listening` socket is handed to it on the same descriptor number, named by `LISTEN_FD_ENV`; a `ready` descriptor
    (the write end of a pipe), likewise by `READY_FD_ENV`, and a `go` descriptor (the read end of a pipe `serve` closes the
    other end of when the child may take over from its predecessor), by `GO_FD_ENV`; each `held` socket likewise by the
    variable it is keyed by. It starts in the directory of the release its interpreter names, else in `serve`'s own."""
    env = supervised_env()
    if listening is not None:
        env[LISTEN_FD_ENV] = str(listening.fileno())
    if ready is not None:
        env[READY_FD_ENV] = str(ready)
    if go is not None:
        env[GO_FD_ENV] = str(go)
    for env_name, kept in (held or {}).items():
        env[env_name] = str(kept.fileno())
    return subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        env=env,
        cwd=launch.workdir(command[0]),
        start_new_session=True,
        pass_fds=tuple(
            fd
            for fd in (listening and listening.fileno(), ready, go, *(k.fileno() for k in (held or {}).values()))
            if fd is not None
        ),
    )


def _stdin_fd(proc: Any) -> int | None:
    """The descriptor of the stdin pipe `proc` exits on, which `serve` holds the write end of."""
    if isinstance(proc, Adopted):
        return proc.fd
    stdin = getattr(proc, "stdin", None)
    return None if stdin is None else stdin.fileno()


@dataclass
class _Child:
    command: Sequence[str]
    proc: Any = None
    started: float = 0.0
    failures: int = 0
    due: float = 0.0
    sampled: float = float("-inf")
    launches: int = 0
    crashed: bool = False  # a crash record may stand: a stable run clears it
    retry: float = 0.0  # no clear before this, after the record's store refused one


@dataclass
class _Beside:
    """A replacement started beside `old`: its readiness pipe's read end and its go pipe's write end."""

    name: str
    child: _Child
    old: Any  # None for a child `hold` ended: nothing to end once the replacement serves
    before: tuple[float, float, int]
    ready: int
    go: int
    deadline: float
    tries: int = 0


def _program(pid: int) -> str:
    """The name of the program process `pid` runs, empty for one that cannot be read."""
    try:
        return psutil.Process(pid).name()
    except psutil.Error:
        return ""


class Supervisor:
    """Keeps one child per command running, from `start` until `stop`."""

    def __init__(
        self,
        commands: Mapping[str, Sequence[str]],
        *,
        spawn: Callable[..., Any] = spawn_child,
        sockets: Mapping[str, socket.socket] | None = None,
        held: Mapping[str, Mapping[str, socket.socket]] | None = None,
        first_delay: float = 1.0,
        longest_delay: float = 60.0,
        stable_after: float = 60.0,
        grace: float = 10.0,
        warm: float = 30.0,
        execute: Callable[[], None] = launch.exec_self,
        control: Path | None = None,
        limits: Mapping[str, MemoryLimit] | None = None,
        memory: Callable[[int], int] | None = memory_reader(),
        sample_every: float = 5.0,
        adopted: Mapping[str, Adopted] | None = None,
        keeps: Mapping[str, str] | None = None,
        holds_through: Collection[str] = (),
        refuse: Callable[[str], None] | None = None,
        standby: Collection[str] = (),
        on_exit: Callable[[str, int | None], None] | None = None,
        tells: Mapping[str, str] | None = None,
    ) -> None:
        self._tells = dict(tells or {})  # each child a reload hears the start of, with the program it then becomes
        self._standby = frozenset(standby)
        self._on_exit = on_exit
        self._refuse = refuse
        self._refused = False
        self._paused = False  # by `hold`, until the next `reload`
        self._adopted = dict(adopted or {})
        self._handed: set[str] = set()
        self._keeps: dict[str, str | None] = dict(keeps or {})
        self._holds_through = frozenset(holds_through)
        self._children = {name: _Child(command) for name, command in commands.items()}
        self._spawn = spawn
        self._sockets = dict(sockets or {})
        self._held = dict(held or {})
        self._first_delay = first_delay
        self._longest_delay = longest_delay
        self._stable_after = stable_after
        self._grace = grace
        self._warm = warm
        self._limits = dict(limits or {})
        self._memory = memory
        self._sample_every = sample_every
        if self._limits and memory is None:
            logger.warning("no memory reader on %s; child memory limits are not enforced", sys.platform)
            self._limits = {}
        self._lock = threading.Lock()
        self._halt = threading.Event()
        self._wake_read, self._wake_write = socket.socketpair()
        self._wake_read.setblocking(False)
        self._wake_write.setblocking(False)
        self._thread: threading.Thread | None = None
        self._execute = execute
        self._control = Control(control, self) if control is not None else None

    def _delay(self, failures: int) -> float:
        # 1023 is the largest power of two a float holds; `failures` has no bound of its own.
        return min(self._longest_delay, self._first_delay * 2 ** min(failures - 1, 1023)) if failures else 0.0

    def tick(self, now: float) -> None:
        """Note each child that exited and start each one that is due, at monotonic time `now`."""
        with self._lock:
            if self._halt.is_set() or self._refused or self._paused:
                return
            for name, child in self._children.items():
                # Before the exit is noted, so a child that ran stable clears the record though it has since exited.
                if child.crashed and child.proc is not None and now >= self._clears_at(child):
                    if self._report(name, None):
                        child.crashed = False
                    else:
                        child.retry = now + self._stable_after
                if child.proc is not None and child.proc.poll() is not None:
                    code = child.proc.poll()
                    if code == os.EX_CONFIG and child.launches == 1 and self._refuse is not None:
                        self._refused = (
                            True  # the first run exited on the config: a restart would only exit on it again
                        )
                        self._refuse(name)
                        return
                    ran = now - child.started
                    child.failures = 0 if ran >= self._stable_after else child.failures + 1
                    child.due = now + self._delay(child.failures)
                    child.proc = None
                    logger.warning(
                        "child %s exited with %s after %.1fs; restarting at +%.1fs", name, code, ran, child.due - now
                    )
                    if code != 0 and ran < self._stable_after:
                        child.crashed = True
                        self._report(name, code)
                if child.proc is None and now >= child.due:
                    self._launch(name, child, now)
                elif child.proc is not None and name in self._limits and now - child.sampled >= self._sample_every:
                    child.sampled = now
                    self._check_memory(name, child, now)

    def _clears_at(self, child: _Child) -> float:
        return max(child.started + self._stable_after, child.retry)

    def _report(self, name: str, code: int | None) -> bool:
        """Record the exit, or the clear when `code` is None; False when the record was refused."""
        if self._on_exit is None:
            return True
        try:
            self._on_exit(name, code)
        except Exception:  # the record is for readiness; a store that refuses it must not stop the supervising
            logger.exception("could not record the exit of child %s", name)
            return False
        return True

    def _launch(self, name: str, child: _Child, now: float, ready: int | None = None, go: int | None = None) -> None:
        listening = self._sockets.get(name)
        handshake = {key: fd for key, fd in (("ready", ready), ("go", go)) if fd is not None}
        if name in self._held:
            handshake["held"] = self._held[name]
        child.proc = self._spawn(child.command, *([] if listening is None else [listening]), **handshake)
        child.started = child.sampled = now
        child.launches += 1
        logger.info("child %s started as pid %s", name, child.proc.pid)
        self._nudge()

    def _check_memory(self, name: str, child: _Child, now: float) -> None:
        """Replace `child` past its soft limit and kill it past its hard one; the caller holds the lock."""
        try:
            used = self._memory(child.proc.pid)  # type: ignore[misc]
        except psutil.Error:  # the child is gone or unreadable; the next tick reaps or retries it
            return
        limit = self._limits[name]
        old = child.proc
        if used >= limit.hard_mb * _MB:
            logger.warning(
                "child %s pid %s at %d MB passed its hard limit of %d MB; killing it",
                name,
                old.pid,
                used // _MB,
                limit.hard_mb,
            )
            old.kill()
            old.wait()
            self._launch(name, child, now)
        elif used >= limit.soft_mb * _MB:
            logger.warning(
                "child %s pid %s at %d MB passed its soft limit of %d MB; replacing it",
                name,
                old.pid,
                used // _MB,
                limit.soft_mb,
            )
            if self._beside(name):  # the old one runs until the new one is about to serve or take over
                try:
                    self._launch_beside(name, child, old)
                except ReloadError as exc:  # the old one is kept; the next sample past the limit tries again
                    logger.warning("child %s not replaced: %s", name, exc)
            else:  # such a child holds ports and leases the next one needs: it starts once the old one has freed them
                self._end({name: old})
                self._launch(name, child, now)

    def start(self) -> None:
        """Start every child and keep them running on a background thread until `stop`."""
        if self._control:
            self._control.listen()  # before any child: each would inherit the signals a re-executing serve blocked
        now = time.monotonic()
        for name, proc in self._adopted.items():  # the previous image's child, kept in place of one started now
            child = self._children.get(name)
            if child is None:
                proc.terminate()
            elif proc.stamp not in (None, self._keeps.get(name)):  # the reload kept what this release no longer names
                logger.info("child %s runs on what this release no longer names; replacing it", name)
                self._end({name: proc})
            else:
                child.proc, child.started, child.sampled = proc, now, now
        if self._adopted:  # a re-exec: the previous image may have recorded a crash of any child and never cleared it
            for child in self._children.values():
                child.crashed = True
        self.tick(now)
        self._thread = threading.Thread(target=self._run, name="worker-supervisor", daemon=True)
        self._thread.start()
        if self._control:
            self._control.start()

    def _run(self) -> None:
        """Sleep on each child's exit and on `_nudge`, and wake only for one, or for what `_next_deadline` names."""
        while not self._halt.is_set():
            watches: list[ExitWatch] = []
            with self._lock:
                timeout = self._next_deadline(time.monotonic())
                try:
                    for child in self._children.values():
                        if child.proc is not None:
                            watches.append(ExitWatch(child.proc.pid))
                except OSError as error:
                    logger.warning("cannot watch a child's exit, polling instead: %s", error)
                    timeout = _WATCH_RETRY if timeout is None else min(timeout, _WATCH_RETRY)
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(self._wake_read, selectors.EVENT_READ)
                    for watch in watches:
                        selector.register(watch.fileno(), selectors.EVENT_READ)
                    selector.select(timeout)
            finally:
                for watch in watches:
                    watch.close()
            self._drain()
            self.tick(time.monotonic())

    def _next_deadline(self, now: float) -> float | None:
        """Seconds until the next restart, crash clear or memory sample is due, or None while nothing is: the caller holds
        the lock."""
        if self._paused:
            return None
        due = [c.due for c in self._children.values() if c.proc is None]
        due += [self._clears_at(c) for c in self._children.values() if c.proc is not None and c.crashed]
        due += [
            c.sampled + self._sample_every
            for n, c in self._children.items()
            if c.proc is not None and n in self._limits
        ]
        return max(0.0, min(due) - now) if due else None

    def _nudge(self) -> None:
        """Wake `_run` to watch the children as they are now."""
        try:
            self._wake_write.send(b"x")
        except OSError:  # full, which wakes it anyway, or closed
            pass

    def _drain(self) -> None:
        try:
            while self._wake_read.recv(4096):
                pass
        except OSError:  # nothing more to read
            pass

    def hold(self) -> None:
        """End every child and start none until `reload`, so nothing serves while a migrate renames or drops what these
        children read; a connection made meanwhile waits in the backlog of the socket `serve` holds. A child in
        `holds_through` reads nothing a migrate moves and stays running. Raises `ReloadError` when `serve` is stopping."""
        with self._lock:
            if self._halt.is_set():
                raise ReloadError("serve is stopping")
            self._paused = True
            held = {name: child for name, child in self._children.items() if name not in self._holds_through}
            self._end({name: child.proc for name, child in held.items() if child.proc is not None})
            for child in held.values():
                child.proc = None
        logger.info("hold: stopped %d children until the next reload", len(held))

    def reload(self) -> dict[str, Any]:
        """Replace every child together from the release now behind the launcher, but for a running one in `keeps`, and
        report "re-executed", with the `seconds` it took: the caller sends that report, then calls `reexec`, and the next image adopts every
        replacement, which stays running across the exec, so no child starts cold and no context's ready stamp is
        dropped. The report's `refused` is what a child in `tells` refused of its config, or why that is unknown.

        Each child that can run beside its old one (the Page API, and a standby one) is started beside it, all before
        any is waited on; each old one ends once its replacement is serving, and after `hold` (no old one) the same
        wait gates the report. A replacement that exits `EX_TEMPFAIL` (a
        store its old child still wrote) starts again up to `_BUSY_RETRIES` times. Raises `ReloadError` when a
        replacement exited before serving otherwise, its old child kept; `serve` keeps supervising on any raise."""
        started = time.monotonic()
        with self._lock:
            if self._halt.is_set():
                raise ReloadError("serve is stopping")
            self._paused = False
            self._nudge()  # a reload that fails must find `_run` watching again
            os.environ[RESTARTED_ENV] = str(time.time())  # the replacements' `serve` events time the restart from here
            kept = {n for n, c in self._children.items() if n in self._keeps and c.proc and c.proc.poll() is None}
            refused = self._replace_all(kept)
            self._handed.update(self._children)
            self._halt.set()  # only once every replacement held: `_run` ends on it, and a failed reload must leave it running
        seconds = round(time.monotonic() - started, 1)
        logger.info("reload: replaced %d children in %.1fs", len(self._children) - len(kept), seconds)
        return {
            "supervisor": "re-executed",
            "reads": "launcher",
            "seconds": seconds,
            "children": {name: "kept" if name in kept else "replaced" for name in self._children},
            **({"refused": refused} if refused else {}),
        }

    def _replace_all(self, kept: Collection[str] = ()) -> str:
        beside: list[_Beside] = []
        telling: dict[str, int] = {}  # each child in `tells` replaced here, with its readiness pipe's read end
        try:
            for name, child in self._children.items():
                child.failures = 0
                if self._beside(name) and (child.proc is None or child.proc.poll() is None):  # None: held
                    beside.append(self._start_beside(name, child, child.proc))
            for name, child in self._children.items():
                if name not in kept and not any(pending.child is child for pending in beside):
                    if child.proc is not None:
                        self._end({name: child.proc})
                    if name in self._tells:
                        telling[name] = self._launch_telling(name, child)
                    else:
                        self._launch(name, child, time.monotonic())
                    if name in self._keeps:  # it runs the release now behind the launcher, which this stamp predates
                        self._keeps[name] = None
        except BaseException:
            for pending in beside:
                self._abandon(pending)
            for end in telling.values():
                os.close(end)
            raise
        try:
            self._finish_beside(beside)
            return "; ".join(said for name, end in telling.items() if (said := self._told(name, end)))
        finally:
            for end in telling.values():
                os.close(end)

    def _launch_telling(self, name: str, child: _Child) -> int:
        """Start `child` with a readiness pipe, and answer its read end."""
        read_end, write_end = os.pipe()
        try:
            self._launch(name, child, time.monotonic(), write_end)
        except BaseException:
            os.close(read_end)
            raise
        finally:
            os.close(write_end)
        return read_end

    def _told(self, name: str, pipe: int) -> str:
        """What child `name` refused of its config, as it said over `pipe` before becoming its program, and whether that
        program then failed to serve; empty for nothing. A child of a release from before says nothing and holds the
        pipe, so its program running ends the wait."""
        child = self._children[name]
        program = self._tells[name]
        readable = select.poll()
        readable.register(pipe, select.POLLIN)
        while not readable.poll(100) and child.proc.poll() is None:
            # it writes before it execs, so one more look finds what a new child said
            if _program(child.proc.pid) == program and not readable.poll(0):
                return ""
            if time.monotonic() >= child.started + self._warm:
                return (
                    f"{name}: had not applied the config after {self._warm:.0f}s; `starpulse doctor` says what it did"
                )
        if readable.poll(0) and (said := os.read(pipe, select.PIPE_BUF)):
            if said.startswith(SERVES_LATER):
                return self._told_served(name, readable, pipe, said)
            return said[1:].decode(errors="replace")
        return f"{name}: exited before it applied the config; see the serve log"

    def _told_served(self, name: str, readable: Any, pipe: int, said: bytes) -> str:
        """`_told`'s answer for a child whose program says `SERVED` after `said`, waited for as long as `said` was."""
        deadline = self._children[name].started + self._warm
        why = "exited before it served"
        while not said.endswith(SERVED):
            if not readable.poll(max(0.0, deadline - time.monotonic()) * 1000):
                why = f"had not served after {self._warm:.0f}s"
                break
            if not (more := os.read(pipe, select.PIPE_BUF)):
                break
            said += more
        refused = said[1:].removesuffix(SERVED).decode(errors="replace")
        failed = "" if said.endswith(SERVED) else f"{name}: {why}; see the serve log"
        return "; ".join(filter(None, (refused, failed)))

    def _beside(self, name: str) -> bool:
        return name in self._sockets or name in self._standby

    def _launch_beside(self, name: str, child: _Child, old: Any) -> None:
        self._finish_beside([self._start_beside(name, child, old)])

    def _start_beside(self, name: str, child: _Child, old: Any) -> _Beside:
        """Start the new child beside `old`, with a readiness pipe that reports when it is about to serve.

        It is handed a go pipe too, which `serve` closes once `old` has ended. A standby child (`standby`) prepares read-only
        until then, so its writer and leases are never held beside the old one's, and the Page API, whose old child still
        answers the shared socket until then, tells the `mcp-listen` child of its tools only after it."""
        read_end, write_end = os.pipe()
        go_read, go_write = os.pipe()
        before = (child.started, child.sampled, child.launches)
        try:
            self._launch(name, child, time.monotonic(), write_end, go_read)
        except BaseException:
            os.close(read_end)
            os.close(go_write)
            raise
        finally:
            os.close(write_end)
            os.close(go_read)
        return _Beside(name, child, old, before, read_end, go_write, time.monotonic() + self._warm)

    def _abandon(self, pending: _Beside) -> None:
        """Drop a replacement that never took over: end it, and keep the old child as the child."""
        if pending.child.proc is not pending.old:
            self._end({pending.name: pending.child.proc})
            pending.child.proc, (pending.child.started, pending.child.sampled, pending.child.launches) = (
                pending.old,
                pending.before,
            )
        self._close(pending)

    @staticmethod
    def _close(pending: _Beside) -> None:
        os.close(pending.ready)
        os.close(pending.go)

    def _finish_beside(self, pending: list[_Beside]) -> None:
        """Wait until each replacement is about to serve (or `warm` seconds after it started, or its exit), ending its old
        child as it is, so the old ones keep answering while the new ones start together.

        Raises `ReloadError`, keeping the old child as the child of each replacement that exited before it was serving,
        after every other old child has ended."""
        waiting = {p.ready: p for p in pending}
        serving = select.poll()
        for p in pending:
            serving.register(p.ready, select.POLLIN)
        ended: list[tuple[_Beside, float]] = []
        failures: list[str] = []
        try:
            while waiting:
                for fd, _ in serving.poll(100):
                    self._ready(waiting.pop(fd), serving, waiting, ended, failures)
                for p in [
                    p for p in waiting.values() if p.child.proc.poll() is not None or time.monotonic() >= p.deadline
                ]:
                    if p.child.proc.poll() is None:
                        logger.warning(
                            "child %s pid %s was not serving after %.0fs; ending the old one",
                            p.name,
                            p.child.proc.pid,
                            self._warm,
                        )
                    del waiting[p.ready]
                    self._ready(p, serving, waiting, ended, failures)
                for entry in [e for e in ended if e[0].old.poll() is not None]:
                    ended.remove(entry)
                    self._release(*entry)  # its replacement goes on now, not when the slowest one is ready
        finally:
            for p in waiting.values():
                self._abandon(p)
            for entry in ended:
                self._release(*entry)
        if failures:
            raise ReloadError("; ".join(failures))

    def _release(self, p: _Beside, deadline: float) -> None:
        try:
            self._reap([p.old], deadline)
            logger.info(
                "child %s pid %s exited %.1fs after it was asked to stop",
                p.name,
                p.old.pid,
                time.monotonic() - (deadline - self._grace),
            )
        finally:
            self._close(p)

    def _ready(
        self,
        p: _Beside,
        serving: Any,
        waiting: dict[int, _Beside],
        ended: list[tuple[_Beside, float]],
        failures: list[str],
    ) -> None:
        """End `p`'s old child once `p` serves; a replacement that exited `EX_TEMPFAIL` starts again, by its first deadline."""
        serving.unregister(p.ready)
        if (code := p.child.proc.poll()) is not None:
            p.child.proc, (p.child.started, p.child.sampled, p.child.launches) = p.old, p.before
            self._close(p)
            if code == os.EX_TEMPFAIL and p.tries < _BUSY_RETRIES and time.monotonic() < p.deadline:
                logger.warning(
                    "child %s replacement found the store busy before it was serving; starting it again", p.name
                )
                again = self._start_beside(p.name, p.child, p.old)
                again.deadline, again.tries = p.deadline, p.tries + 1
                waiting[again.ready] = again
                serving.register(again.ready, select.POLLIN)
                return
            logger.error("child %s replacement exited with %s before it was serving; keeping the old one", p.name, code)
            failures.append(f"{p.name}: the replacement exited with {code} before it was serving")
            return
        if p.old is None:
            self._close(p)
            return
        logger.info("child %s pid %s asked to stop", p.name, p.old.pid)
        p.old.terminate()
        ended.append((p, time.monotonic() + self._grace))

    def reexec(self) -> None:
        """Replace this process with a new one running the same command, after `reload` reported "re-executed".

        The new image adopts the socket it holds (`LISTEN_FD_ENV`), so a connection made meanwhile queues in its backlog,
        and the Page API child that `reload` started beside the old one (`ADOPT_ENV`), which keeps answering meanwhile."""
        if self._control:
            self._control.hand_over()
        handed = []
        for name, listening in self._sockets.items():  # only the Page API's: one descriptor to name
            listening.set_inheritable(True)
            os.environ[LISTEN_FD_ENV] = str(listening.fileno())
            handed.append(name)
        for held in self._held.values():  # each held child's (`pulls`, `writer`), so one it replaces finds its socket
            for env_name, listening in held.items():
                listening.set_inheritable(True)
                os.environ[env_name] = str(listening.fileno())
        handed.extend(sorted(self._handed))
        parts, stamps = [], []
        for name in handed:
            proc = self._children[name].proc
            fd = None if proc is None or proc.poll() is not None else _stdin_fd(proc)
            if fd is not None:
                os.set_inheritable(fd, True)
                parts.append(f"{name}={proc.pid}:{fd}")
                if stamp := self._keeps.get(name):
                    stamps.append(f"{proc.pid}={stamp}")
        if parts:
            os.environ[ADOPT_ENV] = ",".join(parts)
            os.environ[KEPT_ENV] = ",".join(stamps)
        self._execute()

    def _end(self, running: Mapping[str, Any]) -> None:
        """Terminate each child's process and kill one still running `grace` seconds after, or its `_LEAST_GRACE_S`; the
        writer and then the NATS server last, since the others write through them and a write one of them has in flight
        waits out the whole grace once they are gone."""
        last = ("writer", NATS)
        for group in ([name for name in running if name not in last], *([name] for name in last if name in running)):
            for name in group:
                running[name].terminate()
            asked = time.monotonic()
            for name in group:
                self._reap([running[name]], asked + max(self._grace, _LEAST_GRACE_S.get(name, 0.0)))

    @staticmethod
    def _reap(running: list[Any], deadline: float) -> None:
        for proc in running:
            try:
                # adr-exempt: handshake
                proc.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    def stop(self) -> None:
        """End every child, killing one still running after its grace (`_end`)."""
        self._halt.set()
        self._nudge()
        if self._control:
            self._control.stop()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join()
        with self._lock:
            self._end({name: c.proc for name, c in self._children.items() if c.proc is not None})
        self._wake_read.close()
        self._wake_write.close()
