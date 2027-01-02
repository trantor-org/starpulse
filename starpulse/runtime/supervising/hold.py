"""The wait a worker process ends in: `SIGTERM` stops it, `SIGHUP` reloads its config.

A worker `serve` supervises also stops when its stdin pipe from `serve` closes, which `serve` dying by any signal does.
`watch_supervisor` starts that watch as the process starts, so a worker still starting when `serve` dies ends too.
"""

import contextlib
import gc
import os
import select
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Mapping, MutableMapping

from starpulse.event_log.wakes.wake import StopEvent

#: Set in a supervised child's environment: its stdin is a pipe from `serve`.
SUPERVISED_ENV = "STARPULSE_SUPERVISED"

#: Freed pages stay resident on the free-threaded build until mimalloc's purge delay lapses; `0` returns them at once.
PURGE_DELAY_ENV = "MIMALLOC_PURGE_DELAY"

#: glibc gives each thread that allocates its own 64 MB arena, up to eight per core, and keeps what the thread freed:
#: the contexts worker's 150 long-lived threads held 805 MB of a 1.27 GB heap that way.
ARENA_MAX_ENV = "MALLOC_ARENA_MAX"


def supervised_env() -> dict[str, str]:
    """The environment of a process `serve` supervises: `serve`'s own, marked supervised, with an immediate mimalloc
    purge and four malloc arenas unless the operator's environment already names either.

    It names no descriptor: a child writes to and closes what those name, so it is told only of the ones it is handed
    (`spawn_child`), never of one left in `serve`'s environment."""
    inherited = {name: value for name, value in os.environ.items() if name not in _DESCRIPTOR_ENVS}
    return {PURGE_DELAY_ENV: "0", ARENA_MAX_ENV: "4", **inherited, SUPERVISED_ENV: "1"}


#: Set to a descriptor number when the process was handed the page's listening socket on it: by `serve` to the Page API
#: child, and by a `serve` that re-executes itself to its next image.
LISTEN_FD_ENV = "STARPULSE_LISTEN_FD"

#: Set to the descriptor of the writer's socket `serve` holds for the `writer` child: in that child, and in a `serve`
#: that re-executes itself, whose next image adopts it (`listen.writer_socket`).
WRITER_FD_ENV = "STARPULSE_WRITER_FD"

#: Set to the descriptor of the intake receiver's socket `serve` holds for the `pulls` child: in that child, and in a
#: `serve` that re-executes itself, whose next image adopts it (`held_socket`).
GITHUB_FD_ENV = "STARPULSE_GITHUB_FD"

#: As `GITHUB_FD_ENV`, for the socket `serve` holds for the `github-listen` child.
GITHUB_LISTEN_FD_ENV = "STARPULSE_GITHUB_LISTEN_FD"

#: As `GITHUB_FD_ENV`, for the socket `serve` holds for the `contexts` child's `/metrics`.
CONTEXTS_METRICS_FD_ENV = "STARPULSE_CONTEXTS_METRICS_FD"

#: As `GITHUB_FD_ENV`, for the socket `serve` holds for the `remote-mcp` child.
REMOTE_MCP_FD_ENV = "STARPULSE_REMOTE_MCP_FD"

#: Set to a descriptor number in the Page API child a replacing `serve` starts beside the old one: the child writes a byte
#: to it when it is about to serve, and `serve` ends the old child on that byte (`announce_ready`).
READY_FD_ENV = "STARPULSE_READY_FD"

#: Opens the message of a child that keeps the readiness pipe open into the program it becomes, which writes `SERVED`
#: once it serves (`event_log/writer/program`); a pipe closed without it means the program never did.
SERVES_LATER = b"2"
SERVED = b"\0"

#: Set to a descriptor number in a standby child (`Supervisor`'s `standby`): the read end of a pipe `serve` closes once the
#: child's predecessor has ended, which is the child's go to take over its writer and leases (`await_go`).
GO_FD_ENV = "STARPULSE_GO_FD"

#: The program the writer child becomes (`runtime.workers.writer_exec`), installed beside the interpreter.
WRITER_PROGRAM = "starpulse-writer"

_DESCRIPTOR_ENVS = frozenset(
    {
        LISTEN_FD_ENV,
        WRITER_FD_ENV,
        GITHUB_FD_ENV,
        GITHUB_LISTEN_FD_ENV,
        CONTEXTS_METRICS_FD_ENV,
        REMOTE_MCP_FD_ENV,
        READY_FD_ENV,
        GO_FD_ENV,
    }
)

#: Set by `serve` to one token per start before it starts a worker: each context stamps it once started (`readiness`).
BOOT_ENV = "STARPULSE_BOOT"

#: Set by `serve` to the wall-clock time of its start, or of the `starpulse reload` that replaced its children, which the
#: `serve` events carry (`runtime.serving.events`).
RESTARTED_ENV = "STARPULSE_RESTARTED"

#: Set by a `serve` that re-executes to `<child>=<pid>:<descriptor>` for each child it hands over, comma separated: the
#: Page API child it started beside the old one, and the `contexts` child when its code and config did not change, each
#: with the write end of its stdin pipe. The next image adopts them in place of starting its own (`adopted_from_env`). An
#: image before the contexts could be handed over wrote a bare `<pid>:<descriptor>`, the Page API's.
ADOPT_ENV = "STARPULSE_ADOPT"

#: Set beside `ADOPT_ENV` to `<pid>=<stamp>` for each handed child a reload leaves running: what it was started on, so
#: the next image replaces it once its release names something else. It has a variable of its own because an older image a
#: rollback execs into skips an `ADOPT_ENV` part it cannot parse, and would start a second server. That image never
#: clears it, so a stamp names its pid and none applies to a child started since.
KEPT_ENV = "STARPULSE_KEPT"

#: The child a bare `<pid>:<descriptor>` in `ADOPT_ENV` names.
PAGE_API = "api"

_watching = False


class Adopted:
    """A child of this process that an earlier image of `serve` started, shaped like the `Popen` the `Supervisor` drives.

    A re-executed process keeps its pid and so its children: a child of `serve` is waited for by pid, and `fd` is the
    write end of the stdin pipe it exits on, which stays open across the exec."""

    def __init__(self, pid: int, fd: int, stamp: str | None = None) -> None:
        self.pid = pid
        self.fd = fd
        self.stamp = stamp  # `KEPT_ENV`'s for it: None when the previous image replaced it rather than kept it
        self.returncode: int | None = None

    def poll(self) -> int | None:
        if self.returncode is None:
            try:
                done, status = os.waitpid(self.pid, os.WNOHANG)
                code = os.waitstatus_to_exitcode(status) if done else None
            except ChildProcessError:  # not ours, or reaped elsewhere
                code = None if running(self.pid) else -1
            if code is not None:
                self.returncode = code
                self._close()
        return self.returncode

    def _close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def send_signal(self, number: int) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.kill(self.pid, number)

    def terminate(self) -> None:
        self.send_signal(signal.SIGTERM)

    def kill(self) -> None:
        self.send_signal(signal.SIGKILL)

    def wait(self, timeout: float | None = None) -> int:
        deadline = None if timeout is None else time.monotonic() + timeout
        while (code := self.poll()) is None:
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(str(self.pid), timeout)
            # adr-exempt: handshake
            time.sleep(0.05)
        return code

    def end(self, grace: float = 10.0) -> None:
        """Terminate the child and wait for it, killing one still running `grace` seconds after."""
        self.terminate()
        try:
            self.wait(grace)
        except subprocess.TimeoutExpired:
            self.kill()
            self.wait()


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def boot_token(environ: MutableMapping[str, str], adopted: Mapping[str, Adopted]) -> str:
    """The boot token of this image of `serve` (`BOOT_ENV`): the one the previous image left in `environ` when it handed
    over children (`adopted`), whose readiness checks that token for as long as they run; a new one otherwise."""
    inherited = environ.get(BOOT_ENV)
    return inherited if adopted and inherited else uuid.uuid4().hex


def adopted_from_env(environ: MutableMapping[str, str]) -> dict[str, Adopted]:
    """The children the previous image handed over (`ADOPT_ENV`) by name, each with its `KEPT_ENV` stamp, consuming
    both variables; empty when it named none. A part that is no `<pid>:<descriptor>` is skipped."""
    handed = environ.pop(ADOPT_ENV, None) or ""
    stamps = dict(part.partition("=")[::2] for part in (environ.pop(KEPT_ENV, None) or "").split(","))
    adopted = {}
    for part in handed.split(","):
        name, _, ids = part.rpartition("=")
        try:
            pid, fd = (int(number) for number in ids.split(":"))
        except ValueError:
            continue
        adopted[name or PAGE_API] = Adopted(pid, fd, stamps.get(str(pid)))
    return adopted


def announce_ready(environ: MutableMapping[str, str], refused: str = "") -> None:
    """Tell the supervisor this child is about to serve, when it asked to be told, and what of its config it `refused`; a
    closed pipe is no reason to stop."""
    fd = environ.pop(READY_FD_ENV, None)
    if fd is None:
        return
    try:
        _say(int(fd), b"1", refused)
        os.close(int(fd))
    except OSError, ValueError:
        pass


def announce_becoming(environ: Mapping[str, str], refused: str = "") -> None:
    """As `announce_ready`, for a child about to exec its program, which inherits the pipe and says when it serves."""
    if (fd := environ.get(READY_FD_ENV)) is None:
        return
    with contextlib.suppress(OSError, ValueError):
        _say(int(fd), SERVES_LATER, refused)


def _say(fd: int, kind: bytes, refused: str) -> None:
    # one write of at most `PIPE_BUF` is whole and never waits for its reader
    os.write(fd, (kind + refused.encode(errors="backslashreplace"))[: select.PIPE_BUF])


def go_event(environ: MutableMapping[str, str]) -> threading.Event | None:
    """The event a standby child waits on before it takes over its writer and leases: set once the supervisor closes the
    go pipe (`GO_FD_ENV`), which it does when the child's predecessor has ended or its own end closes. None outside a
    standby start."""
    fd = environ.pop(GO_FD_ENV, None)
    if fd is None:
        return None
    go = threading.Event()

    def wait() -> None:
        try:
            while os.read(int(fd), 4096):
                pass
            os.close(int(fd))
        except OSError, ValueError:
            pass
        go.set()

    threading.Thread(target=wait, name="standby-go", daemon=True).start()
    return go


def watch_supervisor() -> None:
    """End this process with `SIGTERM` when its stdin pipe from `serve` closes; a no-op outside a supervised child.

    Called as the process starts: until `hold` installs its handler `SIGTERM` ends the process, and after it `stop` is set.
    """
    global _watching  # once per process: two readers of the pipe would split its bytes
    if os.environ.get(SUPERVISED_ENV) and not _watching:
        _watching = True
        threading.Thread(target=_term_at_eof, daemon=True).start()


def hold(stop: StopEvent, reload: Callable[[], None]) -> None:
    """Block until `SIGTERM`, running `reload` for each `SIGHUP`, one at a time.

    The wait is a read of the signal wakeup pipe, not an `Event`: a handler runs between two bytecodes of the main
    thread, and `Event.set` takes a lock that a wait interrupted there still holds."""
    gc.freeze()  # the worker has started: what it loaded lives as long as it does, so no collection walks it again
    woken, wake = os.pipe()
    os.set_blocking(wake, False)
    signal.set_wakeup_fd(wake)
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGHUP, lambda *_: None)
    try:
        watch_supervisor()
        while True:
            # one byte per signal handled in Python, its number: SIGUSR2's memory snapshot wakes this too
            received = os.read(woken, 4096)
            if stop.is_set():
                return
            if signal.SIGHUP in received:
                reload()
    finally:
        signal.set_wakeup_fd(-1)
        os.close(woken)
        os.close(wake)


def _term_at_eof() -> None:
    # the descriptor, not `sys.stdin.buffer`: a buffered read holds a lock the interpreter cannot take at shutdown
    while os.read(0, 4096):
        pass
    os.kill(os.getpid(), signal.SIGTERM)
