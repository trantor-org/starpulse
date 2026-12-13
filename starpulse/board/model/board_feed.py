"""What StarPulse draws: the Board's tasks come from the read model, the other machines' tasks from the event log.

Each connected page gets one snapshot and then a delta per change. A restart resends only `snapshot` (`FEED_EVENT_RESEND`);
replayed deltas stay off the stream because that snapshot already carries their result. Each other machine's tasks arrive from
the event log (`machine_tasks`), and each runs adapter instance's workflows from its adapter module.
"""

import queue
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import Executor
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

from starpulse.board.model.commit_keys import CommitKeys
from starpulse.board.model.entry import Cells
from starpulse.contracts.adapters import TaskKeys
from starpulse.event_log.wake import StopEvent
from starpulse.machine_engine.model.board_lanes import DEFAULT_STATUSES, board_machine, board_moves
from starpulse.machine_engine.model.machine_definition import Writer
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.machine_engine.model.workflow_names import Qualify, qualifier

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.event_log import EventLog
    from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.board.model.feed.follow import Followed, InstanceRuns, Resumable, follow
from starpulse.board.model.feed.keep import Keep
from starpulse.board.model.feed.ledgers import LedgerMethods
from starpulse.board.model.feed.lifecycle import LifecycleMixin
from starpulse.board.model.feed.machine_index import MachineIndex
from starpulse.board.model.feed.open_index import INDEX_READS, OpenIndex
from starpulse.board.model.feed.pulls import PullMethods
from starpulse.board.model.feed.reads import ReadMethods
from starpulse.board.model.feed.records import LaneRow, RecordsMixin
from starpulse.board.model.feed.runs import RunMethods
from starpulse.board.model.feed.shared import (
    FEED_EVENT_RESEND,
    PUSHED_INSTANCE,
    SAVE_DEBOUNCE,
    LaneRecorder,
    entry_position,
    logger,
)
from starpulse.board.model.feed.summaries import SummaryMethods

__all__ = [
    "BoardFeed",
    "FEED_EVENT_RESEND",
    "Followed",
    "InstanceRuns",
    "LaneRecorder",
    "PUSHED_INSTANCE",
    "Resumable",
    "SAVE_DEBOUNCE",
    "entry_position",
    "follow",
    "logger",
]


def read_model_lane_moves(machine: dict) -> dict[str, dict[str, dict]]:
    """The Board machine's moves out of each lane, as dumps a read-model agent carries, keyed by source lane id."""
    writers = {
        event: tuple(Writer(**writer) for writer in declared) for event, declared in machine.get("writers", {}).items()
    }
    return {
        source: {target: move.model_dump() for target, move in moves.items()}
        for source, moves in board_moves(machine, writers).items()
    }


class BoardFeed(LifecycleMixin, RecordsMixin, PullMethods, ReadMethods, RunMethods, LedgerMethods, SummaryMethods):
    """Each task's latest projected state, as the page's Board snapshot and the deltas after it.

    Entries arrive on the consumers' threads and pages read from request threads; one lock holds
    them apart, and a subscriber takes its snapshot and its queue under that lock so no change
    falls between the two. `keeps` reads how long each view keeps a Done card (the snapshot holds the longest; an open Task
    is never left out, however old). `machines` are the machines the page draws, the Board's as `board` (None: a Board of
    Backlog.md's default statuses alone), and `cues` the board adapter's workflow cues. `domains`
    is the config's, each workflow as `<instance>/<workflow>`. `source` names what the Board is read from, for the
    page to show until the board adapter has read it. `commit` is each runs instance's `[runs.commit]` keys, by instance
    name: they say which run parameters carry a merge's commit or a task, so the Ledger pairs a run with it for certain. `change_url` turns a task link's reference into the page of its pull request. `start_urls` is each instance's runner start page, by instance name: each of its jobs carries it. `alert_rules` is `[board] alert_rules`.
    """

    def __init__(
        self,
        read_model: ReadModel,
        keeps: Callable[[], Sequence[Keep]] | None = None,
        keys: TaskKeys | None = None,
        machines: Mapping[str, dict] | None = None,
        domains: Mapping[str, Sequence[str]] | None = None,
        cues: Sequence[dict] = (),
        source: str = "the board",
        commit: Mapping[str, CommitKeys] | None = None,
        start_urls: Mapping[str, str] | None = None,
        processes: Mapping[str, Sequence[tuple[str, Sequence[str]]]] | None = None,
        clock: Callable[[], float] = time.time,
        roles: StateRoles | None = None,
        standing: Callable[[str, Collection[str]], Mapping[str, Mapping[str, Any] | None]] = lambda *_: {},
        readable: Callable[[Mapping[str, Any], str], str] = lambda *_: "",
        default_profiles: Cells | None = None,
        activity: Callable[[str], dict[str, Any]] = lambda _: {"state": "unknown"},
        change_url: Callable[[str], str | None] = lambda _: None,
        alert_rules: Path | None = None,
        phase_machine: str | None = None,
        delivery_phase: str | None = None,
    ) -> None:
        #: Set by `stop`: every thread an adapter runs for this feed (`spawn`) waits on it.
        self.stopped = StopEvent()
        self._threads: list[threading.Thread] = []
        self._spawning = threading.Lock()  # a thread is listed only once started: `stop` joins what it lists
        #: Where the Board's Tasks are read from, on each request: the feed holds no board.
        self._read_model = read_model
        #: The `scheduled_tasks` list this thread's `one_read` took, None outside one.
        self._pinned = threading.local()
        #: The `(read model position, rows by key)` this thread's `pinned_rows` holds, None outside one.
        self._rows = threading.local()
        #: The read model's position the page's deltas have been published up to; the snapshot carries what came before.
        self._followed = read_model.position()
        #: The Tasks the page has been told are gone or never held: an edit of one draws nothing, so it sends no frame.
        self._gone = read_model.archived_ids()
        #: The `session_activity` state the last `task` frame carried for each held working Task, whichever path sent
        #: it, so a session row that leaves it unchanged sends no frame; a frame without one drops the Task.
        self._turned: dict[str, str] = {}
        #: Which of the Board's States play which part (`Board.roles`); the default is Backlog.md's default statuses.
        self._roles = roles or StateRoles.of_statuses(DEFAULT_STATUSES)
        self._clock = clock
        #: The machine whose states are a held Task's phases and the phase, a machine of its own, that opens its pull
        #: request (`phase_machine`, `delivery_phase`); None: the board has none, and what reads them is off.
        self._phase_machine = phase_machine
        self._delivery_phase = delivery_phase
        #: The profile a Task with none of its own draws, by its `kind` then `size` field (`[board.default_profiles]`).
        self._default_profiles = default_profiles or {}
        #: Where a lane change the feed applies is kept (`HistoryStore`); None records nothing.
        self._lanes: LaneRecorder | None = None
        #: Where each lane change `_lanes` wrote is also appended as a `lane_events` entry; None appends nothing.
        self._lane_log: EventLog | None = None
        self._keys = keys
        self._domains = domains or {}
        self._processes = processes or {}
        self._cues = cues
        self._source = source
        self._drawn = machines if machines is not None else {"board": board_machine(DEFAULT_STATUSES)}
        #: The Board machine's moves by source lane, which a read-model agent offers; a task's done lane offers none.
        self._lane_moves = read_model_lane_moves(self._drawn["board"])
        #: The update the board's rules make to a task's move to a lane, which a read-model agent's moves carry.
        self._standing = standing
        #: What the board's `readable` rules find broken in a task's description, which a read-model agent carries.
        self._readable = readable
        #: The session activity of a held working task's holder, which its agent carries; `unknown` when no running session holds it.
        self._activity = activity
        #: The page of the change a stored link's reference names (None: no forge owns it), which a task's `prs` carry.
        self._change_url = change_url
        #: The file declaring the alert rules a park may wait on (`[board] alert_rules`); None: any rule.
        self.alert_rules = alert_rules
        self._commit = commit or {}
        self._start_urls = start_urls or {}
        self._ties = self._tied_to_events(cues)
        #: How a failure of each workflow a machine event cues resolves, by `(event, workflow)`; any other resolves on its next success.
        self._resolves = {
            (cue["event"], self._qualify(cue["dag"])): cue["resolves"]
            for cue in cues
            if "event" in cue and "resolves" in cue
        }
        #: The Ledger as last published, so a change to it is sent once.
        self._ledgers: dict[str, list[dict]] = {}
        self._strip: dict | None = None
        self._pins: list[dict] = []
        self._lock = threading.RLock()
        #: Each task's `recording_of`, made on first use.
        self._recording_of: dict[str, threading.RLock] = {}
        #: Set by every publish, for whoever rebuilds a held snapshot on change.
        self.revised = threading.Event()
        #: How many `task` and `move` deltas were published, so an answer built from the rows is rebuilt only after one.
        self.row_revision = 0
        #: Held for a whole Ledger build, which runs outside `_lock`, so builds never overlap; taken before `_lock`, never under it.
        self._building = threading.Lock()
        #: Where a Ledger rebuild runs when not on the thread that applied the update (`build_ledgers_on`), and whether one waits there.
        self._ledger_worker: Executor | None = None
        self._ledger_queued = threading.Event()
        self._keeps = keeps or (lambda: (Keep(),))
        #: Each key a task was known by before, to the key it holds now.
        self._aliases: dict[str, str] = {}
        self._dags: dict[str, list] = {}
        #: The workflows as the page draws them (`RunMethods._workflows`), redrawn only when `set_dags` takes new ones.
        self._workflow_rows: list[dict] = []
        self._pools: dict[str, list] = {}
        self._runs_errors: dict[str, str] = {}
        self._pulls: dict[str, list[dict]] = {}
        #: What `relinked` tells after a task's link is written or removed (`on_relinked`).
        self._relink_listeners: list[Callable[[str], None]] = []
        #: The open tasks as the scheduler reads them, kept current from the read model's changes (`scheduled_tasks`).
        self._open_index = OpenIndex(
            read_model, lambda only: self.listed(INDEX_READS, only=only), self._roles, self.done_since
        )
        #: Each machine's recent rows as the scheduler reads them, kept current from the read model's changes (`machine_tasks`).
        self._machine_index = MachineIndex(read_model)
        #: What the pull request projection kept (`PullRequests.answers`), saved so a restart reads warm.
        self._pull_answers: dict = {}
        self._subscribers: list[queue.Queue] = []
        #: The pages with a Ledger open: the event each watches and the queue of that event's changed rows.
        self._watchers: list[tuple[str, queue.Queue]] = []
        self._awaiting = False
        self._expected: int | None = None
        self._seen = 0
        self._lane_rows: Callable[..., list[LaneRow]] | None = None
        #: Set once the stream has been read up to the last entry it held when the feed started.
        self.ready = threading.Event()
        #: The whole Ledger as last built, which every page request reads (`_refresh_ledgers`); with no pull, run or
        #: lane history yet it holds each tied event with no row, built here so a feed that never sees one never runs the
        #: Ledger's pairing.
        self._ledger_full: dict[str, list[dict]] = {event: [] for event in self._ties}

    def spawn(self, target: Callable[[StopEvent], None], name: str) -> None:
        """Run `target(stopped)` on a daemon thread that `stop` ends: `target` returns once `stopped` is set."""
        thread = threading.Thread(target=target, args=(self.stopped,), name=name, daemon=True)
        with self._spawning:
            thread.start()
            self._threads.append(thread)

    def stop(self, timeout: float = 5.0) -> None:
        """End every thread `spawn` began, and wait up to `timeout` seconds for each, so the feed saves its last
        checkpoint before the log it saves to is closed."""
        self.stopped.set()
        with self._spawning:
            threads = list(self._threads)
        for thread in threads:
            thread.join(timeout)

    # Built on first use: a feed given no cues names no workflow.
    @cached_property
    def _qualify(self) -> Qualify:
        return qualifier(self._domains)

    def _tied_to_events(self, cues: Sequence[dict]) -> dict[str, list[str]]:
        """Each Board event with the workflows (`<instance>/<workflow>`) it cues or that write it."""
        ties: dict[str, list[str]] = {}
        for cue in cues:
            if "event" in cue:
                ties.setdefault(cue["event"], []).append(self._qualify(cue["dag"]))
        for event, writers in self._drawn["board"].get("writers", {}).items():
            ties.setdefault(event, []).extend(writer["actor"] for writer in writers)
        return {event: list(dict.fromkeys(dags)) for event, dags in ties.items()}

    @property
    def phase_machine(self) -> str | None:
        """The machine whose states are a held Task's phases; None when the board declares none."""
        return self._phase_machine

    @property
    def delivery_phase(self) -> str | None:
        """The phase, and machine of its own, that opens a Task's pull request; None when the board declares none."""
        return self._delivery_phase

    @property
    def roles(self) -> StateRoles:
        """Which of the Board's States play which part."""
        return self._roles

    @property
    def machines(self) -> Mapping[str, dict]:
        """The machines the page draws, the Board's as `board`."""
        return self._drawn
