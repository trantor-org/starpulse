"""The systemd adapter: each allowlisted timer as a workflow with one step, the service it activates, and that service's latest run.

`url` is the allowlist: comma-separated timer units, a bare name read from the system manager and a `user/` prefix from
`systemctl --user`; a name without `.timer` means `<name>.timer`. `Timers.read` reads each timer and its service with
`systemctl show` and emits only what changed since it last emitted that timer, as run and workflow events (`changes`):
a timer seen first is declared, and a service run seen first or moved starts, moves its one step and ends. A run that
starts and ends between two readings, and is replaced by a later run before the next, leaves no event: a reading shows
the latest run only. `listing` is the whole-list reading of the same timers, which the adapter's kit test compares the
events to. `follow` reads the allowlist once, then re-reads only the timer
whose unit systemd reports as changed (a D-Bus `PropertiesChanged` signal, watched through one `gdbus monitor` per
manager, with `Manager.Subscribe` held beside it, which systemd needs before it sends them); a monitor that exits is
started again and its timers read again. A resync signal naming the instance reads them all again. With an `SshRoute`,
the same commands run on that machine over one kept connection, and `systemd-stdio-bridge` there carries the
subscription. A timer has no runner start page.
"""

import io
import os
import queue
import re
import shlex
import socket
import struct
import subprocess
import threading
import time
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import BinaryIO

from starpulse.contracts.events.adapter_records import RunEventsSink, RunStatus
from starpulse.event_log.schema.stamps import epoch_of
from starpulse.runs.model import run_events
from starpulse.runs.model.rows import UNSETTLED
from starpulse.ssh import SshConnection, SshError, SshRoute
lazy from starpulse.event_log.log.event_log import EventLog
lazy from starpulse.event_log.wakes.wake import StopEvent
lazy from starpulse.runs.adapters.outbound.resync import follow_resync

#: `systemctl`'s arguments (`--user` first for the user manager) to its standard output; a failing call raises `OSError`.
Systemctl = Callable[[list[str]], str]

#: The `ActiveState`s of a service that has not finished its run: starting, running, reloading or stopping.
_IN_FLIGHT = {"activating", "active", "reloading", "deactivating"}

#: `systemctl` is asked for UTC (`TZ=UTC`), so a timestamp reads `Thu 2026-10-08 20:00:01 UTC`.
_TIMESTAMP = "%a %Y-%m-%d %H:%M:%S UTC"


def entry(raw: str) -> tuple[bool, str]:
    """Whether an allowlist entry names a user timer, and its timer unit (`user/b` is `(True, "b.timer")`)."""
    name = raw.strip()
    user = name.startswith("user/")
    name = name.removeprefix("user/")
    return user, name if name.endswith(".timer") else f"{name}.timer"


def units(url: str) -> list[tuple[bool, str]]:
    """The timers `url` allowlists, in order; an empty allowlist or two timers of one stem (a workflow's name) is refused."""
    out = [entry(raw) for raw in url.split(",") if raw.strip()]
    stems = [unit.removesuffix(".timer") for _, unit in out]
    if not out or len(stems) != len(set(stems)):
        raise ValueError(f"{url!r} is not an allowlist of timers: name at least one, each stem once")
    return out


def _show(run: Systemctl, user: bool, unit: str, *properties: str) -> dict[str, str]:
    """`unit`'s `properties`, by name; a unit systemd does not know is an error, as it is for the page."""
    flags = [arg for name in properties for arg in ("-p", name)]
    out = run([*(["--user"] if user else []), "show", unit, *flags])
    shown = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if shown.get("LoadState") == "not-found":
        raise OSError(f"{unit} is not a {'user' if user else 'system'} unit systemd knows")
    return shown


def _iso(timestamp: str) -> str:
    """A `systemctl` timestamp as ISO 8601 UTC, or empty when the unit has none."""
    if not timestamp:
        return ""
    return datetime.strptime(timestamp, _TIMESTAMP).replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _status(active: str, result: str, started: str) -> RunStatus:
    """The status a service's `ActiveState`, `Result` and start time become; a run still going is `RUNNING`, a `Result`
    other than `success` is `FAILED`, and a service that never started is `NOT_STARTED`."""
    if active in _IN_FLIGHT:
        return RunStatus.RUNNING
    if result != "success":
        return RunStatus.FAILED
    return RunStatus.SUCCEEDED if started else RunStatus.NOT_STARTED


def _workflow(run: Systemctl, user: bool, unit: str) -> dict:
    service = _show(run, user, unit, "LoadState", "Unit")["Unit"]
    shown = _show(
        run, user, service, "LoadState", "ActiveState", "Result", "ExecMainStartTimestamp", "ExecMainExitTimestamp"
    )
    started = _iso(shown["ExecMainStartTimestamp"])
    status = _status(shown["ActiveState"], shown["Result"], started)
    raw = f"{shown['ActiveState']}/{shown['Result']}"
    return {
        "name": unit.removesuffix(".timer"),
        "status": status,
        "raw": raw,
        "runId": started,
        "startedAt": started,
        "finishedAt": "" if status == RunStatus.RUNNING else _iso(shown["ExecMainExitTimestamp"]),
        "steps": [
            {
                "name": service,
                "depends": [],
                "status": status,
                "raw": raw,
                "kind": None,
                "precondition": None,
                "lock": None,
                "last": [],
            }
        ],
        "schedule": [],
        "rerun": None,
    }


def listing(run: Systemctl, url: str) -> list[dict]:
    """Every timer `url` allowlists as a workflow named for the timer's stem, with its service as the one step."""
    return [_workflow(run, user, unit) for user, unit in units(url)]


def changes(last: dict | None, dag: dict, now: float) -> Iterator[dict]:
    """The events a timer's reading `dag` adds to those emitted for its reading `last` (None when none was): the
    workflow's declaration when it is new, then, when its latest run or that run's status or engine status moved, the
    run's start (a run first seen, or one still going), its step's start or end, and the run's end."""
    name, run, status, raw = dag["name"], dag["runId"], dag["status"], dag["raw"]
    if last is None:
        yield run_events.entry("WorkflowDeclared", name, None, None, now=now)
    if not run or (last and (last["runId"], last["status"], last["raw"]) == (run, status, raw)):
        return
    over = status not in UNSETTLED
    started = epoch_of(dag["startedAt"])
    ended = epoch_of(dag["finishedAt"]) if dag["finishedAt"] else started
    if not (over and last and last["runId"] == run):
        yield run_events.entry(
            "StepStarted", name, run, RunStatus.RUNNING if over else status, now=started, facts={"raw": raw}
        )
    yield run_events.entry(
        "StepFinished" if over else "StepStarted",
        name,
        run,
        status,
        now=ended if over else started,
        step=dag["steps"][0]["name"],
        facts={"raw": raw},
    )
    if over:
        yield run_events.entry("StepFinished", name, run, status, now=ended, facts={"raw": raw})


class Timers:
    """The allowlist's workflows as last emitted, and the units whose change means one of them moved."""

    def __init__(
        self,
        sink: RunEventsSink,
        run: Systemctl,
        url: str,
        clock: Callable[[], float] = time.time,
        again: Callable[[], None] = lambda: None,
    ) -> None:
        self.sink, self.run, self.entries, self.clock, self.again = sink, run, units(url), clock, again
        self.dags: dict[tuple[bool, str], dict] = {}
        self.declared: dict[tuple[bool, str], float] = {}
        self.owners: dict[tuple[bool, str], tuple[bool, str]] = {}
        self.unread: dict[tuple[bool, str], str] = {}

    def owner(self, user: bool, unit: str) -> tuple[bool, str] | None:
        """The allowlisted timer `unit` is, or the service it activates; None for any other unit."""
        return self.owners.get((user, unit)) or ((user, unit) if (user, unit) in self.entries else None)

    def read(self, changed: set[tuple[bool, str]] | None = None) -> None:
        """Read the `changed` timers (all of them by default, and while any has not been emitted yet) and emit what each
        changed. A timer that cannot be read is named in the error and declared, so it stays in the view with its last
        reading. When the machine is not reached, or the Run History does not take an event, the read ends there and
        the error shows. After any failed command `again` asks for the next reading, which emits the change again."""
        ask_again = False
        try:
            for entry_ in changed if changed and self.dags.keys() >= set(self.entries) else self.entries:
                user, unit = entry_
                try:
                    dag = _workflow(self.run, user, unit)
                except SshError:
                    raise
                except OSError as exc:
                    why, ask_again = str(exc), True
                except (ValueError, KeyError) as exc:  # a timestamp or an answer not in the shape `_workflow` reads
                    why = f"unreadable response ({type(exc).__name__}: {exc})"
                else:
                    self.owners.update({entry_: entry_, (user, dag["steps"][0]["name"]): entry_})
                    self._emit(changes(self.dags.get(entry_), dag, self._declared(entry_)))
                    self.dags[entry_] = dag
                    self.unread.pop(entry_, None)
                    continue
                self.unread[entry_] = f"{'user/' if user else ''}{unit}: {why}"
                if entry_ not in self.dags:
                    name = unit.removesuffix(".timer")
                    self._emit([run_events.entry("WorkflowDeclared", name, None, None, now=self._declared(entry_))])
        except OSError as exc:
            self.sink.set_error(str(exc))
            self.again()
            return
        self.sink.set_error("; ".join(self.unread[each] for each in self.entries if each in self.unread) or None)
        if ask_again:
            self.again()

    def _declared(self, entry_: tuple[bool, str]) -> float:
        # a declaration refused and tried again keeps its time, so it keeps its event id
        return self.declared.setdefault(entry_, self.clock())

    def _emit(self, events: Iterable[dict]) -> None:
        for event in events:
            if not self.sink.emit(event):
                raise OSError("the Run History did not take the event")


def systemctl(args: list[str]) -> str:
    """Run `systemctl` with `args`, in UTC, and answer what it printed."""
    try:
        done = subprocess.run(
            ["systemctl", *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=os.environ | {"TZ": "UTC"},
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError(f"systemctl {' '.join(args)} timed out") from exc
    return _printed(args, done)


def _printed(args: list[str], done: subprocess.CompletedProcess[str]) -> str:
    if done.returncode:
        raise OSError(f"systemctl {' '.join(args)} failed: {done.stderr.strip() or done.returncode}")
    return done.stdout


def far_systemctl(far: SshConnection) -> Systemctl:
    """`systemctl` on the machine `far` reaches, in UTC; a machine not reached raises `SshError`."""

    def run(args: list[str]) -> str:
        return _printed(args, far.run(f"{_FAR_BUS}\nTZ=UTC systemctl {shlex.join(args)}", timeout=_ANSWER_S))

    return run


#: The worker that runs this adapter (`starpulse.runs.model.opt_in`): `serve` supervises it as a child.
WORKER = "systemd"

#: Seconds a monitor that died within `QUICK_EXIT` seconds of starting waits before its restart: a restart backoff, not a listing.
RESTART_BACKOFF = 30.0
QUICK_EXIT = 1.0

#: Seconds the signals of one change are gathered for; a service start signals its states in quick succession.
DEBOUNCE = 0.3

#: Seconds a machine or a bus has to answer one question.
_ANSWER_S = 10
#: Settings of the kept connection: a machine that stops answering ends it, so its monitors end and the reads say why.
_KEPT = {"ConnectTimeout": str(_ANSWER_S), "ServerAliveInterval": "15", "ServerAliveCountMax": "3"}
#: Names the user's runtime folder on the far machine, which finds its bus; a non-interactive session may lack it.
_FAR_BUS = 'export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"'
#: Runs `command` on the far machine until its input ends: without a terminal, a closed connection signals nothing, and
#: a background job's input is `/dev/null` unless it is passed on.
_UNTIL_INPUT_ENDS = """exec 3<&0
{command} &
running=$!
{{ cat >/dev/null; kill "$running"; }} <&3 >/dev/null 2>&1 &
wait "$running\""""

_MONITORED = "org.freedesktop.systemd1"
_CHANGED = re.compile(r"^/org/freedesktop/systemd1/unit/(\S+): org\.freedesktop\.DBus\.Properties\.PropertiesChanged\b")
_ESCAPED = re.compile(r"_([0-9a-f]{2})")


def changed_unit(line: str) -> str | None:
    """The unit a `gdbus monitor` line reports a property change of (`a_2db_2eservice` is `a-b.service`), else None."""
    match = _CHANGED.match(line)
    return _ESCAPED.sub(lambda m: chr(int(m[1], 16)), match[1]) if match else None


def feed(user: bool, lines: Iterable[str], events: queue.Queue, watched: Callable[[bool, str], bool]) -> None:
    """Queue `(user, unit)` for each line that reports a change of a unit `watched` accepts."""
    for line in lines:
        unit = changed_unit(line)
        if unit is not None and watched(user, unit):
            events.put((user, unit))


def serve(timers: Timers, events: queue.Queue, stop: StopEvent, debounce: float = DEBOUNCE) -> None:
    """Re-read the timers `events` name, once their signals settle, until `stop` is set. It waits on the queue and on
    nothing else: no listing falls due on a clock."""
    stop.listen(lambda: events.put(None))
    while not stop.is_set():
        first = events.get()
        if first is None:
            return
        owners = {timers.owner(*first)}
        while True:
            try:
                more = events.get(timeout=debounce)
            except queue.Empty:
                break
            if more is not None:
                owners.add(timers.owner(*more))
        if changed := {owner for owner in owners if owner is not None}:
            timers.read(changed)


def _bus_path(user: bool) -> str:
    """The socket of the system bus, or of the user's session bus, as `gdbus` finds it."""
    if user:
        address = os.environ.get("DBUS_SESSION_BUS_ADDRESS") or f"unix:path={os.environ['XDG_RUNTIME_DIR']}/bus"
    else:
        address = os.environ.get("DBUS_SYSTEM_BUS_ADDRESS") or "unix:path=/run/dbus/system_bus_socket"
    return address.removeprefix("unix:path=").split(",")[0]


def _call(serial: int, member: str, path: str, interface: str, destination: str) -> bytes:
    """A D-Bus method call with no arguments, as its bytes on the wire (little-endian, version 1)."""
    fields = b""
    for code, sig, value in ((1, b"o", path), (2, b"s", interface), (3, b"s", member), (6, b"s", destination)):
        raw = value.encode()
        fields += (
            b"\0" * (-len(fields) % 8) + bytes([code, 1]) + sig + b"\0" + struct.pack("<I", len(raw)) + raw + b"\0"
        )
    head = b"l\x01\x00\x01" + struct.pack("<III", 0, serial, len(fields))
    return head + fields + b"\0" * (-len(fields) % 8)


def _subscribe(reader: BinaryIO, send: Callable[[bytes], object], uid: str) -> None:
    """Authenticate to a bus as `uid` and call `Manager.Subscribe` there. Raises `OSError` when either is refused or
    the bus does not answer."""
    send(b"\0AUTH EXTERNAL " + uid.encode().hex().encode() + b"\r\n")
    if not reader.readline().startswith(b"OK"):
        raise OSError("the bus refused the EXTERNAL authentication")
    send(b"BEGIN\r\n")
    send(_call(1, "Hello", "/org/freedesktop/DBus", "org.freedesktop.DBus", "org.freedesktop.DBus"))
    send(_call(2, "Subscribe", "/org/freedesktop/systemd1", f"{_MONITORED}.Manager", _MONITORED))
    answered = 0
    while answered < 2:
        head = reader.read(16)
        if len(head) < 16:
            raise OSError("the bus closed before answering Subscribe")
        body, _, array = struct.unpack("<III", head[4:])
        reader.read(array + -(16 + array) % 8 + body)
        if head[1] == 3:
            raise OSError("the bus refused Subscribe")
        answered += head[1] == 2


@contextmanager
def _subscribed(user: bool) -> Generator[None]:
    """Hold `Manager.Subscribe` on one manager's bus for the block. systemd sends a unit's `PropertiesChanged` signals on
    that bus only while some client is subscribed, and `gdbus monitor` never subscribes: the system manager has other
    subscribers (logind), the user manager has none, so its units' signals would never come. systemd drops the
    subscription when this connection closes. Raises `OSError` when the manager refuses or the bus does not answer."""
    with socket.socket(socket.AF_UNIX) as bus:
        bus.settimeout(_ANSWER_S)
        bus.connect(_bus_path(user))
        _subscribe(bus.makefile("rb"), bus.sendall, str(os.getuid()))
        bus.settimeout(None)
        yield


@contextmanager
def _far_subscribed(user: bool, far: SshConnection) -> Generator[subprocess.Popen]:
    """`_subscribed` on the far machine, whose bus is reached through `systemd-stdio-bridge` there. Answers the bridge's
    process: the subscription ends with it."""
    uid = far.run("id -u", timeout=_ANSWER_S).stdout.strip()
    bridge = f"{_FAR_BUS}\nexec systemd-stdio-bridge{' --user' if user else ''}"
    with subprocess.Popen(far.command(bridge), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as process:
        guard = threading.Timer(_ANSWER_S, process.kill)  # a bus that never answers ends the read
        guard.start()
        try:
            assert process.stdin and process.stdout  # both are pipes
            _subscribe(io.BufferedReader(process.stdout), process.stdin.write, uid)
            guard.cancel()
            yield process
        finally:
            guard.cancel()
            process.terminate()


def _end_with(bridge: subprocess.Popen, watcher: subprocess.Popen) -> None:
    bridge.wait()
    watcher.terminate()


def monitor(user: bool, far: SshConnection | None = None) -> Iterator[str]:
    """The lines `gdbus monitor` prints for one manager's bus, here or on the `far` machine, until it or the far
    subscription's bridge exits, with the manager subscribed meanwhile; closing the generator ends the child. `setpriv`
    sets the parent-death signal and execs, so no Python runs between fork and exec."""
    bus = "--session" if user else "--system"
    command = ["gdbus", "monitor", bus, "--dest", _MONITORED]
    if far:
        command = far.command(f"{_FAR_BUS}\n{_UNTIL_INPUT_ENDS.format(command=shlex.join(command))}")
    with (
        _far_subscribed(user, far) if far else _subscribed(user) as bridge,
        subprocess.Popen(
            ["setpriv", "--pdeathsig", "TERM", *command],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
        ) as process,
    ):
        if bridge:
            threading.Thread(target=_end_with, args=(bridge, process), daemon=True).start()
        try:
            yield from process.stdout
        finally:
            process.terminate()
    raise OSError(f"gdbus monitor {bus} exited with {process.returncode}")


def follow(
    url: str, runs: RunEventsSink, log: EventLog, stop: StopEvent | None = None, ssh: SshRoute | None = None
) -> None:
    """Show the timers `url` allowlists on `runs`, moved by the signals of their units, on the machine `ssh` reaches
    (none: this one). A monitor that exits is started again at once and its timers read again, since a signal may have
    fallen in the gap; a resync signal naming the instance reads them all again. The threads end when `stop` is set;
    the server passes none."""
    stop = stop or StopEvent()
    far = SshConnection(ssh, _KEPT) if ssh else None
    if far:
        stop.listen(far.disconnect)  # ends the far monitors, which end their `gdbus` there
    read = far_systemctl(far) if far else systemctl
    quick = QUICK_EXIT + (_ANSWER_S if far else 0)  # a machine that never answers takes that long to fail
    timers = Timers(runs, read, url, again=lambda: ask())  # a refused read is asked for again, after the relist gap
    events: queue.Queue = queue.Queue()

    def relist(user: bool | None = None) -> None:
        for entry_ in timers.entries:
            if user in (None, entry_[0]):
                events.put(entry_)

    ask = follow_resync(log, getattr(runs, "instance", None) or "", relist, stop)

    def watch(user: bool) -> None:
        while not stop.is_set():
            started = time.monotonic()
            try:
                feed(user, monitor(user, far), events, lambda u, n: timers.owner(u, n) is not None)
            except OSError:
                pass
            relist(user)
            if time.monotonic() - started < quick:
                # adr-exempt: retry
                stop.wait(RESTART_BACKOFF)

    for user in {user for user, _ in timers.entries}:
        threading.Thread(target=watch, args=(user,), name=f"systemd-monitor-{user}", daemon=True).start()

    def run() -> None:
        timers.read()
        serve(timers, events, stop)

    threading.Thread(target=run, name="systemd-runs", daemon=True).start()
