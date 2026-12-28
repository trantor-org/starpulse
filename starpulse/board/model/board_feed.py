"""What StarPulse draws: the Board's tasks come from the read model, the other machines' tasks from the event log.

Each connected page gets one snapshot and then a delta per change. A restart resends only `snapshot` (`FEED_EVENT_RESEND`);
replayed deltas stay off the stream because that snapshot already carries their result. Each other machine's tasks arrive from
the event log (`machine_tasks`), and each runs adapter instance's workflows from its adapter module.
"""

import queue
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo

from starpulse.board.model.cells import Budgets, Cells, Matrix
from starpulse.contracts.events.adapter_records import TaskKeys
from starpulse.contracts.pulls.pull_urls import NO_FORGE, Changes
from starpulse.contracts.values.store_values import Activity
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.machine_engine.model.board_lanes import DEFAULT_STATUSES, board_machine, board_moves
from starpulse.machine_engine.model.compiled import Writer
from starpulse.machine_engine.model.state_roles import StateRoles

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.log.event_log import EventLog
    from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.board.model.feed.keep import Keep
from starpulse.board.model.feed.lifecycle import LifecycleMixin
from starpulse.board.model.feed.machine_index import MachineIndex
from starpulse.board.model.feed.open_index import INDEX_READS, OpenIndex
from starpulse.board.model.feed.pulls import PullMethods
from starpulse.board.model.feed.reads import ReadMethods
from starpulse.board.model.feed.records import RecordsMixin
from starpulse.board.model.feed.runs import RunMethods
from starpulse.board.model.feed.shared import (
    FEED_EVENT_RESEND,
    LaneRecorder,
    entry_position,
    logger,
)
from starpulse.board.model.feed.summaries import SummaryMethods

__all__ = [
    "BoardFeed",
    "FEED_EVENT_RESEND",
    "LaneRecorder",
    "entry_position",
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


def sequence_of(sequences: Mapping[str, Sequence[str]], task: Mapping[str, Any]) -> Sequence[str]:
    """The phases of `task`: the row its `kind` field names, else its type's row, else `default`; the same lookup as
    `temporal_runner.sequences.phases`, which this package cannot import."""
    return (
        sequences.get(task.get("kind") or "")
        or sequences.get(str(task.get("type", "")).lower())
        or sequences.get("default", ())
    )


class BoardFeed(LifecycleMixin, RecordsMixin, PullMethods, ReadMethods, RunMethods, SummaryMethods):
    """Each task's latest projected state, as the page's Board snapshot and the deltas after it.

    Entries arrive on the consumers' threads and pages read from request threads; one lock holds
    them apart, and a subscriber takes its snapshot and its queue under that lock so no change
    falls between the two. `keeps` reads how long each view keeps a Done card (the snapshot holds the longest; an open Task
    is never left out, however old). `machines` are the machines the page draws, the Board's as `board` (None: a Board of
    Backlog.md's default statuses alone), and `cues` the board adapter's workflow cues. `domains`
    is the config's, each workflow as `<instance>/<workflow>`. `source` names what the Board is read from, for the
    page to show until the board adapter has read it. `changes` is the forge's translation between a pull request's URL and its reference. `alert_rules` is `[board] alert_rules`.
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
        processes: Mapping[str, Sequence[tuple[str, Sequence[str]]]] | None = None,
        clock: Callable[[], float] = time.time,
        roles: StateRoles | None = None,
        standing: Callable[[str, Collection[str]], Mapping[str, Mapping[str, Any] | None]] = lambda *_: {},
        readable: Callable[[Mapping[str, Any], str], str] = lambda *_: "",
        default_profiles: Cells | None = None,
        time_budgets: Budgets | None = None,
        activity: Callable[[str, str], dict[str, Any]] = lambda *_: {"state": Activity.UNKNOWN},
        changes: Changes = NO_FORGE,
        alert_rules: Path | None = None,
        phase_machine: str | None = None,
        delivery_phase: str | None = None,
        sequences: Mapping[str, Sequence[str]] | None = None,
        timezone: str = "UTC",
        render_approval: str = "",
    ) -> None:
        #: Set by `stop`: every thread an adapter runs for this feed (`spawn`) waits on it.
        self.stopped = StopEvent()
        self._threads: list[threading.Thread] = []
        self._spawning = threading.Lock()  # a thread is listed only once started: `stop` joins what it lists
        #: Where the Board's Tasks are read from, on each request: the feed holds no board.
        self._read_model = read_model
        #: The `scheduled_tasks` list this thread's `one_read` took, None outside one.
        self._pinned = threading.local()
        #: What this thread's `pinned_rows` holds (`reads._Held`), None outside one.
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
        #: The phases a task of each kind or type goes through (`[sequences]`); none: no task is judged to ship no pull request.
        self._sequences = sequences or {}
        #: The profile a Task with none of its own draws, by its `kind` then `size` field (`[board.default_profiles]`).
        self._default_profiles = Matrix(default_profiles or {}, render_approval)
        #: The minutes a Task is meant to take in the working lane, by its `kind` then `size` field (`[board.time_budgets]`).
        self._time_budgets = time_budgets or {}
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
        #: The session activity of a held working task's holder or its continuation, which its agent carries; `unknown` when neither runs.
        self._activity = activity
        #: The forge's URL translation, which every reader of the feed takes a pull request's URL by.
        self.changes = changes
        #: The file declaring the alert rules a park may wait on (`[board] alert_rules`); None: any rule.
        self.alert_rules = alert_rules
        self._lock = threading.RLock()
        #: Each task's `recording_of`, made on first use.
        self._recording_of: dict[str, threading.RLock] = {}
        #: Set by every publish, for whoever rebuilds a held snapshot on change.
        self.revised = threading.Event()
        #: How many `task` and `move` deltas were published, so an answer built from the rows is rebuilt only after one.
        self.row_revision = 0
        self._keeps = keeps or (lambda: (Keep(),))
        #: The zone a view's day starts at midnight in (`[board] timezone`).
        self.zone = ZoneInfo(timezone)
        #: The opening of the render approval criterion (`[board] render_approval`), which a merge meets.
        self.render_approval = render_approval
        #: Each key a task was known by before, to the key it holds now.
        self._aliases: dict[str, str] = {}
        self._pulls: dict[str, list[dict]] = {}
        #: What `relinked` tells after a task's link is written or removed (`on_relinked`).
        self._relink_listeners: list[Callable[[str], None]] = []
        #: The open tasks as the scheduler reads them, kept current from the read model's changes (`scheduled_tasks`).
        self._open_index = self._indexed()
        #: What `swap_board` tells after the Board machine changed (`on_swapped`), and whether it ever has.
        self._swap_listeners: list[Callable[[], None]] = []
        self._swapped = False
        #: Each machine's recent rows as the scheduler reads them, kept current from the read model's changes (`machine_tasks`).
        self._machine_index = MachineIndex(read_model)
        #: What the pull request projection kept (`PullRequests.answers`), saved so a restart reads warm.
        self._pull_answers: dict = {}
        self._subscribers: list[queue.Queue] = []
        self._awaiting = False
        self._expected: int | None = None
        self._seen = 0
        #: Set once the stream has been read up to the last entry it held when the feed started.
        self.ready = threading.Event()

    def _indexed(self) -> OpenIndex:
        return OpenIndex(
            self._read_model, lambda only: self.listed(INDEX_READS, only=only), self._roles, self.done_since
        )

    def swap_board(self, drawn: dict, cues: Sequence[dict]) -> None:
        """Draw the Board as another version of its machine declares it, once `roles` holds that version's: every holder
        of `machines` reads it, subscribers get the Board whole, then `on_swapped` listeners are called."""
        with self._lock:
            cast("dict[str, dict]", self._drawn)["board"] = drawn
            self._lane_moves = read_model_lane_moves(drawn)
            self._cues = cues
            self._open_index = self._indexed()  # its cards were drawn by the old lanes
            self._publish("snapshot", self.snapshot())
            self._swapped = True
            listeners = list(self._swap_listeners)
        for listener in listeners:
            listener()

    def on_swapped(self, listener: Callable[[], None]) -> None:
        """Call `listener` after each `swap_board`, for a reader that keeps what it derived from the Board machine; and
        now when a swap has already happened, which the reader may have derived before."""
        with self._lock:
            self._swap_listeners.append(listener)
            swapped = self._swapped
        if swapped:
            listener()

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

    @property
    def phase_machine(self) -> str | None:
        """The machine whose states are a held Task's phases; None when the board declares none."""
        return self._phase_machine

    @property
    def delivery_phase(self) -> str | None:
        """The phase, and machine of its own, that opens a Task's pull request; None when the board declares none."""
        return self._delivery_phase

    def sequence(self, task: Mapping[str, Any]) -> Sequence[str]:
        """The phases configured for `task` (`[sequences]`)."""
        return sequence_of(self._sequences, task)

    def without_delivery(self) -> dict[str, bool]:
        """Whether the phases of each kind or type, and `default`, hold no delivery phase."""
        delivery = self._delivery_phase
        return {name: delivery not in phases for name, phases in self._sequences.items() if phases} if delivery else {}

    @property
    def roles(self) -> StateRoles:
        """Which of the Board's States play which part."""
        return self._roles

    @property
    def machines(self) -> Mapping[str, dict]:
        """The machines the page draws, the Board's as `board`."""
        return self._drawn

    def open_map_rows(self, drawn: Collection[str]) -> bytes:
        """`ReadModel.open_map_rows` of the machines `drawn`."""
        return self._read_model.open_map_rows(drawn, self._roles.resting_end or "")

    def rows_page(
        self, drawn: Sequence[str], after: tuple[str, str], size: int, *, open_only: bool
    ) -> tuple[bytes, int, tuple[str, str] | None]:
        """`ReadModel.rows_page` of the machines `drawn`, of the open Tasks alone or of what `machine_array` keeps."""
        done = self._roles.resting_end or ""  # a Board with no done State keeps every unarchived Task open
        since = None if open_only else self.done_since()
        return self._read_model.rows_page(drawn, done, after, size, since)

    def row_counts(self, drawn: Sequence[str]) -> list[tuple[str, str, int, int]]:
        """`ReadModel.row_counts` of the machines `drawn`, over the rows `machine_array` keeps."""
        return self._read_model.row_counts(drawn, self._roles.resting_end or "", self.done_since())
