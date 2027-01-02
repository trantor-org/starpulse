"""The helpers that drive an adapter through StarPulse's own server and feed, which `adapter_kit.kit` exports."""

import json
import threading
import time
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2

from starpulse.board.adapters.milestone_machine import MILESTONE_MACHINES
from starpulse.board.adapters.native.board import NativeBoard
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.writes import Written
from starpulse.contracts.sessions.harness import Harness
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.state import declared
from starpulse.event_log.state.display_settings import DisplaySettings
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.github.adapters.outbound.github import GITHUB_MACHINES
from starpulse.github.adapters.outbound.pull.store import check_standings
from starpulse.harness.adapters.outbound.harness_settings import HarnessSettings
from starpulse.history.adapters.outbound.history import HistoryStore
from starpulse.intake.declaration.catalog import CATALOG
from starpulse.machine_engine.model.board_lanes import DEFAULT_STATUSES
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.runs.application.queries import stored_jobs
from starpulse.runtime.adapter_kit.placed import Placed
from starpulse.runtime.adapter_kit.placed import assembled as placed_assembled
from starpulse.runtime.adapter_kit.stored_snapshot import stored_snapshots
from starpulse.runtime.config.loading import Config
from starpulse.runtime.store.migrate import maintain
from starpulse.views.adapters.inbound.asgi_app import page_app
from starpulse.views.adapters.inbound.page_server import PageServer
from starpulse.views.ports.services import Services

#: How long a settle or a served page waits for the Board writer to fold what was published.
FOLDED_WITHIN_S = 30.0
ACCEPTING_WITHIN_S = 30.0  # the hang guard of the wait for the server to accept

if TYPE_CHECKING:
    from fastmcp.server.http import StarletteWithLifespan


def _nothing(*_: Any, **__: Any) -> None:
    pass


def _refused(*_: Any, **__: Any) -> Written:
    return Written(False, "this board holds no tasks", unavailable=True)


#: What each board part of a `NullBoard` answers: the writes refuse, the reads find nothing, the rest is empty.
_NULL = {
    **dict.fromkeys(("writer", "edit", "judge", "archive", "restore", "reopen"), _refused),
    **dict.fromkeys(("create_milestone", "edit_milestone", "archive_milestone", "restore_milestone"), _refused),
    **dict.fromkeys(("create_doc", "edit_doc", "archive_doc", "restore_doc", "move_doc"), _refused),
    **dict.fromkeys(("read", "read_archived", "read_milestone", "read_doc", "comment", "read_pulls_with"), _nothing),
    "opened": _nothing,
    "full": _nothing,
    "doc_titles": lambda docs: [],
    "read_listed": lambda tasks: {},
    "statuses": {},
    "listed_keys": lambda field: [],
    "machines": lambda qualify, workflows: {},
    "cues": lambda qualify: (),
    "standing": lambda *_: {},
    "remember": lambda memories: {name: _refused() for name in memories},
    "milestones": lambda: [],
    "docs": lambda *_: ([], 0),
    "read_milestones": lambda milestones: [None for _ in milestones],
}


class NullBoard(NativeBoard):
    """A board that holds no tasks, for a test that serves a feed alone: every write refuses and every read finds
    nothing; `fields` replace its parts. It starts no project, so it skips `NativeBoard`'s own init."""

    def __init__(self, **fields: Any) -> None:
        self.keys, self.waits, self.source = None, {}, "the events instances forward"
        self.roles = StateRoles.of_statuses(DEFAULT_STATUSES)
        self._milestone_log = None
        for name, answer in _NULL.items():
            setattr(self, f"_{name}", answer)
        self.docs_page = self.milestones_page = lambda *_: ([], 0)  # public parts: no method fronts them
        vars(self).update(fields)

    def start(self, feed: BoardFeed, group: str, log: EventLog) -> None:
        pass

    def attach(self, log: EventLog, *, drawn: Mapping[str, dict] | None = None) -> None:
        pass

    def one_row(self, task: str) -> AbstractContextManager[Mapping[str, Any] | None]:
        return nullcontext()

    def readable(self, front: Mapping[str, Any], body: str) -> str:
        return ""


@contextmanager
def serve(
    tmp_path: Path,
    feed: BoardFeed | None = None,
    board: NativeBoard | None = None,
    *,
    history: HistoryStore | None = None,
    clock: Callable[[], float] = time.time,
    port: int = 0,
    tls: tuple[Path, Path] | None = None,
    migrated: bool = False,
    mcp: StarletteWithLifespan | None = None,
    cloud_token: str = "",
    **services: Any,
) -> Iterator[PageServer]:
    """Serve a stub build in `tmp_path` until the `with` block ends. `board` is the Board the routes write through (a
    refusing one when None); `services` are the `Services` fields.
    `migrated` says the stores in `tmp_path` are already migrated, so the serve skips the pass that migrates them."""
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True, exist_ok=True)
    (static / "index.html").write_text("<!doctype html>")
    (static / "assets" / "index-abc123.js").write_text("")
    (tmp_path / "secret.txt").write_text("")
    services.setdefault("shipped_machines", {**GITHUB_MACHINES, **MILESTONE_MACHINES})
    services.setdefault("jobs", stored_jobs)
    drawn = None if feed else Placed()
    served = feed or drawn.draw()
    machines = feed.machines if feed else {}
    settings, kept = f"sqlite:///{tmp_path / 'settings.sqlite'}", f"sqlite:///{tmp_path / 'history.sqlite'}"
    for store in () if migrated else (settings, kept):
        maintain(store)
    log = EventLog(settings)
    declared.keep(log.engine, (), Harness, CATALOG)  # each takes its row, as at a server's start
    if harnesses := services.get("harnesses"):
        services.setdefault("harness_settings", HarnessSettings(log, harnesses))
    board = board or NullBoard()
    stop = StopEvent()
    snapshots = server = None
    try:
        snapshots = stored_snapshots(served, log, stop)
        app = page_app(
            served,
            snapshots,
            static,
            history or HistoryStore(kept, machines, check_standings=check_standings),
            board,
            Services(display=DisplaySettings(log), **services),
            clock,
            stop=stop,
            mcp=mcp,
            cloud_token=cloud_token,
        )
        accepting = threading.Event()
        server = PageServer(
            app,
            ("127.0.0.1", port),
            tls=tls,
            stopping=lambda: snapshots.announce("restarting", {"at": time.time()}),
            serving=accepting.set,
        )
        server.folded = snapshots.folded
        if not snapshots.folded(FOLDED_WITHIN_S):  # the window `page_app` drew is folded, or a stream sends it late
            raise TimeoutError(f"the Board writer folded no change in {FOLDED_WITHIN_S} s")
        server.start()
        # the page builds its document before it accepts, so no request in a test waits on that build
        if not accepting.wait(ACCEPTING_WITHIN_S):
            raise TimeoutError(f"the server accepted no connection in {ACCEPTING_WITHIN_S} s")
        yield server
    finally:
        if server is not None:
            server.close()
        stop.set()
        # a reader of the log still mid-step reopens it after the close, and a thread starved under load has not begun
        readers = snapshots.readers if snapshots is not None else []
        for reader in readers:
            reader.join(30)
        if running := [reader.name for reader in readers if reader.is_alive()]:
            raise RuntimeError(f"a reader still runs 30 s after the stop, so the log stays open: {running}")
        log.close()
        if drawn:
            drawn.close()


def url(server: PageServer, path: str) -> str:
    return f"http://127.0.0.1:{server.server_port}{path}"


@contextmanager
def subscribe(server: PageServer, path: str) -> Generator[Iterator[str]]:
    """The lines of the open event stream `GET path` answers, whose first `next` event `next_event` reads."""
    with httpx2.stream("GET", url(server, path), headers={"Accept": "text/event-stream"}, timeout=5) as response:
        if response.is_error:
            response.read()  # the refusal's body, for a caller that reads why
        lines = (
            response.raise_for_status().iter_lines()
        )  # dropped, it closes the stream: held until the caller's `with` ends
        yield lines


def next_event(lines: Iterator[str]) -> tuple[str, dict]:
    """The next named event on the stream, skipping its keep-alive comments."""
    name = ""
    for line in lines:
        if line.startswith("event: "):
            name = line.removeprefix("event: ").strip()
        elif line.startswith("data: "):
            return name, json.loads(line.removeprefix("data: "))
    raise AssertionError("the stream ended")


def assembled(config: Config, base: Path) -> tuple[NativeBoard, BoardFeed]:
    """The board the config's `[board]` adapter builds and the feed that draws it, as `starpulse serve` assembles them.

    `base` is the directory the config's relative paths are read from.
    """
    board, feed, _ = placed_assembled(config, base)
    return board, feed
