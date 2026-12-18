"""StarPulse's own board: one Markdown file per task under `.starpulse/board/`, written in Python.

The files use the front matter Backlog.md's tasks use, and `starpulse.board.adapters.native_scan` reads them: the lanes are the
`statuses` of `config.yml` and a task is a file under `tasks/`. `starpulse.board.adapters.native_writes` holds its write
verbs; this adapter creates the board, empty, when its directory is absent. `NativeBoard` is the only board StarPulse has.
"""

import json
import logging
import re
import shutil
import tempfile
import threading
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, get_args

import yaml
from sqlalchemy import select
from sqlalchemy.engine import Engine

from starpulse.board.adapters import native_docs, stored_milestones
from starpulse.board.adapters.native_doc_index import DocIndex, index_of
from starpulse.board.adapters.native_record import (
    _front_of,
    _live_criteria,
    _record_from,
    _set_front,
    _Spelled,
    _typed,
)
from starpulse.board.adapters.native_scan import (
    DEFAULT_PREFIX,
    DEFAULT_STATUSES,
    project_board,
    read_config,
)
from starpulse.board.adapters.native_writes import (
    _LINKS,
    _archiver,
    _commenter,
    _completer,
    _creator,
    _doc_linker,
    _editor,
    _reopener,
    _restorer,
    _retirer,
    _Shelf,
    _unstarted,
    _update,
    _writer,
)
from starpulse.board.adapters.task_history import TaskHistory
from starpulse.board.adapters.task_view import TaskView
from starpulse.board.model import entry, rules
from starpulse.board.model.bindings import Policy, Watches, guards_of, waits_of
from starpulse.board.model.guard import Guard
from starpulse.board.model.writes import (
    OPERATOR,
    TASK_ACTOR,
    Written,
)
from starpulse.contracts.classification import TaskType
from starpulse.contracts.doc_links import doc_id
from starpulse.contracts.task_keys import TaskKeys, native_keys
from starpulse.event_log import events as machine_events
from starpulse.event_log.tables import pull_requests, task_links
from starpulse.machine_engine.model.state_roles import StateRoles
lazy from starpulse.board.adapters import policy_store  # it imports the event log, and with it pydantic
lazy from starpulse.board.adapters.milestone_machine import MILESTONE, OPENED  # it loads its machine, and jsonschema
lazy from starpulse.event_log.readmodel.read_model import ReadModel  # it imports the models of every context
lazy from starpulse.machine_engine.adapters.machine_loader import read_document

if TYPE_CHECKING:
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.event_log.event_log import EventLog
    from starpulse.machine_engine.model.workflow_names import Qualify

logger = logging.getLogger(__name__)

#: Where the board lives, relative to the config's directory (or the working directory without a config).
DEFAULT_PATH = ".starpulse/board"
#: The `[board]` settings this adapter reads: `path` is the board's directory, `machine` a machine file for the Board,
#: relative to the config, `criteria` a retired setting that is read and ignored, `types` the names a task's `type` may
#: take (retired: the task type enum), `default_profiles` the profile a task of a kind and size draws when it names none, `transcripts` the
#: directory of the sessions' transcripts, `complete_done` (boolean) that a task
#: landing in Done, and each Done task the board holds when it starts, is archived (the board keeps it readable), `complete_keep_labels` (a regex) that a Done task with a label fully matching it stays on the board, `policy_rows` the rules and watches
#: of the governing policies that `assemble` hands the board; no config sets it. `cohort_milestone` (boolean) that a
#: create of a batch of two or more tasks refuses a spec with no `milestone`. `phase_machine` names the machine whose
#: states are a held task's phases and `delivery_phase` the phase, and machine of its own, that opens its pull request
#: and whose `DELIVER_STARTED` event marks a delivery run starting (`declared_phases`); a board that sets neither has no such phases.
_SETTINGS = {
    "type",
    "path",
    "interval",  # retired: a config that still sets it loads, the setting does nothing
    "machine",
    "criteria",  # retired: a config that still sets it loads, the setting does nothing
    "claim_ttl",  # retired: a config that still sets it loads, the setting does nothing
    "verifying",  # retired: a config that still sets it loads, the setting does nothing
    "task_file_name",  # retired: a config that still sets it loads, the setting does nothing
    "types",  # retired: a task's type is the `TaskType` enum, the setting does nothing
    "default_profiles",
    "alert_rules",  # read by the park, not the board: `[board] alert_rules`
    "entry",
    "warn_actors",
    "transcripts",
    "complete_done",
    "complete_keep_labels",
    "policy_rows",
    "cohort_milestone",
    "phase_machine",
    "delivery_phase",
    "attended_label",  # retired: a task's `mode` field says it is attended, the setting does nothing
}
#: The keys that once ran a command or imported a function for the board. The loader refuses each: a policy bound
#: through the API does what each did.
_HOOK_KEYS = frozenset(
    {"holds", "holds_labels", "unfinished", "unpublished", "closed", "archived", "frozen", "halted", "faulted", "idle"}
    | {"released", "alive", "owned", "returned", "enqueued", "parked", "entered", "validate", "milestone_closed"}
    | {"entered_labels", "python_path"}
)


def _create(root: Path, project: str) -> None:
    """Make an empty board in `root` when it is absent: the project it belongs to, the default lanes and a `tasks/` directory, nothing else.

    The board is built beside `root` and renamed into place, so a caller that finds `root` finds it whole; of concurrent first callers one rename lands and the rest discard their copy.
    """
    if root.exists():
        return
    root.parent.mkdir(parents=True, exist_ok=True)
    built = Path(tempfile.mkdtemp(prefix=f".{root.name}-", dir=root.parent))
    try:
        (built / "tasks").mkdir()
        (built / "config.yml").write_text(
            yaml.safe_dump(
                {"project_name": project, "statuses": list(DEFAULT_STATUSES), "task_prefix": DEFAULT_PREFIX},
                sort_keys=False,
            )
        )
        built.rename(root)
    except OSError:
        if not root.exists():
            raise
    finally:
        shutil.rmtree(built, ignore_errors=True)


class PullReads(Protocol):
    """The forge read a settle asks: one pull request's verdicts now, whose `state` and `conflict` the board reads. The
    board sits below the pull requests context, so the runtime hands the adapter in."""

    def verdicts(self, repo: str, number: int) -> Any: ...


def _settled_conflict(reads: PullReads | None, repo: str, number: int) -> str | None:
    """The conflict verdict the forge answers now for an open pull request, None when it is unreadable, has none yet, or the
    pull request ended: the forge posts that end as its event, so the stored verdict stands until it lands."""
    if reads is None:
        return None
    try:
        found = reads.verdicts(repo, number)
    except OSError:
        return None
    return found.conflict if found.state == "open" and found.conflict != "unknown" else None


def _pull_of(store: _Store) -> Callable[[str, int], dict[str, Any] | None]:
    """A lookup of the verdict record of the stored pull request `(repository, number)` as `{number, state, draft, checks,
    settled, conflict, threads}`, None when the store holds none. A row no event has judged yet reads the verdicts every
    pull request starts with (checks pending, conflict unknown) beside the state, draft flag and thread count it holds.
    An open pull request whose conflict verdict is still unknown reads the forge's answer instead: the event that carries it
    can trail the save of the pull request. A board that has not started has no store."""

    def read(repo: str, number: int) -> dict[str, Any] | None:
        if store.engine is None:
            return None
        query = select(
            pull_requests.c.state, pull_requests.c.is_draft, pull_requests.c.threads, pull_requests.c.verdict
        )
        query = query.where(pull_requests.c.repo == repo, pull_requests.c.number == number)
        with store.engine.connect() as db:
            row = db.execute(query).first()
        if row is None:
            return None
        verdict = row.verdict or {
            "state": row.state.lower(),
            "draft": row.is_draft,
            "checks": "pending",
            "settled": False,
            "conflict": "unknown",
            "unresolved": row.threads,
        }
        pull = {key: verdict[key] for key in ("state", "draft", "checks", "settled", "conflict")}
        if pull["state"] == "open" and pull["conflict"] == "unknown":
            pull["conflict"] = _settled_conflict(store.reads() if store.reads else None, repo, number) or "unknown"
        return {"number": number, **pull, "threads": verdict["unresolved"]}

    return read


def _trail_of(store: _Store) -> Callable[[str, str], list[dict[str, Any]]]:
    """A lookup of the steps (`state` and `event`, oldest first) of the row a machine holds for the task of a key, none when
    it holds no row or the board has not started."""

    def read(machine: str, task: str) -> list[dict[str, Any]]:
        if store.engine is None or not task:
            return []
        row = ReadModel(store.engine).machine_task(machine, task)
        return row["trail"] if row else []

    return read


_CHANGE = re.compile(r"change:[^:]+:([^:]+/[^:]+):(\d+)")


def _linked(store: _Store) -> Callable[[str], list[tuple[str, str, int]]]:
    """A lookup of the pull requests the task of a UUID links, oldest first, as `(role, repository, number)`; a board that has not
    started has no store, so one it cannot read (repository `""`)."""

    def read(uuid: str) -> list[tuple[str, str, int]]:
        if not uuid:
            return []
        if (
            store.engine is None
        ):  # no store to read: not that none is linked, so one unreadable pull request holds ready back
            return [("delivers", "", 0)]
        if (read_once := _LINKS.get()) is not None and uuid in read_once:
            return read_once[uuid]
        with store.engine.connect() as db:
            rows = db.execute(
                select(task_links.c.role, task_links.c.ref)
                .where(task_links.c.task_id == uuid, task_links.c.role.in_(("delivers", "cites")))
                .order_by(task_links.c.at)
            ).all()
        found_links = [(role, found[1], int(found[2])) for role, ref in rows if (found := _CHANGE.fullmatch(ref))]
        if read_once is not None:
            read_once[uuid] = found_links
        return found_links

    return read


def declared_phases(settings: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The `phase_machine` and `delivery_phase` settings, each None when the board declares none."""
    declared = [settings.get(key) for key in ("phase_machine", "delivery_phase")]
    if any(name is not None and not (isinstance(name, str) and name.strip()) for name in declared):
        raise ValueError("board: phase_machine and delivery_phase must each be the name of a machine")
    machine, delivery = (name.strip() if name else None for name in declared)
    return machine, delivery


def _warn_actors(settings: Mapping[str, Any]) -> frozenset[str]:
    """The actors the `warn_actors` setting declares, empty when it declares none."""
    declared = settings.get("warn_actors", ())
    if not isinstance(declared, (list, tuple)) or not all(isinstance(name, str) and name.strip() for name in declared):
        raise ValueError("board: warn_actors must be a list of actors (`operator`, `agent`, `<instance>/<workflow>`)")
    return frozenset(name.strip() for name in declared)


class _Store:
    """The history store the board reads once `start` binds it: its pull requests and links. A board that has not started
    has none."""

    def __init__(self) -> None:
        self.engine: Engine | None = None
        self.reads: Callable[[], PullReads] | None = (
            None  # built on the first settle that asks, so a worker imports no forge code before
        )


#: Seconds a notice hook may run. Each starts a Python process and reads the board over HTTP, which takes
#: 20 s under load.
HOOK_TIMEOUT = 60.0


def task_keys(settings: Mapping[str, Any], base: Path) -> TaskKeys:
    """The task keys of the native board at `settings["path"]`, named by the `task_prefix` its `config.yml` sets."""
    return native_keys(read_config(base / str(settings.get("path", DEFAULT_PATH))).prefix)


class NativeBoard:
    """The native board at `settings["path"]` (default `.starpulse/board`), created empty when absent, as the project named for `base`'s directory, kept current by a directory watch.

    Moves, profile changes, creates, edits and archives write the task files and append to the task's History, and once a log is attached `read` returns a task's record from that History, never from its file. Any lane reaches any other unless `machine` names a
    machine file, whose transitions and `writers` then decide which moves are offered, and to whom.
    """

    keys: TaskKeys | None
    """The board's task key scheme, named by the `task_prefix` its `config.yml` sets; None places any key."""
    waits: Mapping[str, Mapping[str, str]]
    """The facts the Board machine's states wait on, `{lane: {fact kind: event}}`; empty when the machine declares none."""
    roles: StateRoles
    """The Board machine's states by the role each plays; a board with no machine file has the roles its statuses imply."""
    source: str
    """What the page says the Board is read from until the board is ready."""

    def __init__(self, settings: Mapping[str, Any], base: Path) -> None:
        if hooks := sorted(settings.keys() & _HOOK_KEYS):
            raise ValueError(
                f"board: hook key(s) {', '.join(hooks)} run no command; bind the behavior in a policy (`PUT /api/policies/<name>`)"
            )
        if unknown := sorted(settings.keys() - _SETTINGS):
            raise ValueError(f"board: unknown key(s) {', '.join(unknown)}; known: {', '.join(sorted(_SETTINGS))}")
        rows = settings.get("policy_rows")
        if rows is not None and not isinstance(rows, Policy):
            raise ValueError(
                "board: `policy_rows` is the stored policy StarPulse hands the board; a config does not set it"
            )
        root = base / str(settings.get("path", DEFAULT_PATH))
        _create(root, base.resolve().name)
        docs_index = index_of(root)
        link = _doc_linker()
        restore_doc = native_docs.restorer(root, docs_index)
        migrations: Mapping[str, str] = {}
        states: Mapping[str, Mapping[str, Any]] = {}
        if "machine" in settings:
            document = read_document(base / str(settings["machine"]))
            migrations = document.get("migrations", {})
            states = document.get("states", {})
        store = _Store()
        view = TaskView()
        matrix = settings.get("default_profiles", {})

        started = _loaded(rows)
        governing = rules.Governing(lambda: started)
        guard = Guard(
            governing,
            _state_from(view),
            pull_of=_pull_of(store),
            trail_of=_trail_of(store),
            linked=_linked(store),
            types=get_args(TaskType),
            effects=entry.load(settings["entry"], matrix) if "entry" in settings else (),
            warn_actors=_warn_actors(settings),
            dependencies_of=view.dependencies_of,
            matrix=matrix,
        )

        project = project_board(root, settings, base, _statuses(states))
        config, roles = project.config, project.roles
        spelled = _Spelled(roles, config.statuses)
        shelf = _Shelf(root, view, spelled, roles.done, roles.final)
        gate = replace(
            guard,
            waiting=roles.waiting,
            ready=spelled.get(roles.ready or "", ""),
            holders=shelf.holders,
            key_of=roles.key_of,
        )

        def assign(task: str, model: str, effort: str | None, /, actor: str = OPERATOR) -> Written:
            def edit(frontmatter: dict, body: str) -> str:
                for field, value in (("model", model), ("effort", effort)):
                    _set_front(frontmatter, field, value, spelled)
                return body

            return _update(shelf, task, edit, gate, actor)

        history = TaskHistory(roles.key_of)
        complete = history.recorded(_completer(shelf, roles, settings.get("complete_keep_labels"), gate))
        reopen_milestone = stored_milestones.reopener(lambda: store.engine, restore_doc)

        def completing(write: Callable[[str, str, str], Written]) -> Callable[[str, str, str], Written]:
            def land(task: str, status: str, actor: str) -> Written:
                written = write(task, status, actor)
                if written.ok and settings.get("complete_done") and roles.has("done", roles.key_of(status)):
                    complete(task)
                return written

            return land

        def completing_edit(edit: Callable[..., Written]) -> Callable[..., Written]:
            def land(task: str, changes: Mapping[str, Any], *rest: Any, **named: Any) -> Written:
                written = edit(task, changes, *rest, **named)
                if (
                    written.ok
                    and settings.get("complete_done")
                    and roles.has("done", roles.key_of(changes.get("status")))
                ):
                    complete(task)
                return written

            return land

        def reopening(write: Callable[..., Written]) -> Callable[..., Written]:
            def land(task: str, *rest: Any, **named: Any) -> Written:
                written = write(task, *rest, **named)
                row = view.place(task) if written.ok else None
                if row and not row["archived"] and not roles.has("done", row["state_key"]):
                    reopen_milestone(str(row["milestone"] or ""))  # an open task's milestone is never archived
                return written

            return land

        edit_recorded = reopening(
            completing_edit(
                history.recorded(
                    _editor(shelf, gate, link, roles.attention, _unstarted(roles), review=roles.review),
                    unstarted=_unstarted(roles),
                )
            )
        )

        def remember(memories: Mapping[str, Mapping[str, Any]]) -> dict[str, Written]:
            left = history.remembered(memories, TASK_ACTOR)
            return {
                name: edit_recorded(name, {"actorMemory": memory}, "", actor=TASK_ACTOR)
                if name in left
                else Written(True, name)
                for name, memory in memories.items()
            }

        def stored() -> Engine | None:
            return store.engine

        self.keys, self.waits, self.roles, self.source = project.keys, project.waits, roles, project.source
        self._settings, self._store, self._view, self._doc_index, self._history = (
            settings,
            store,
            view,
            docs_index,
            history,
        )
        self._governing, self._started, self._guard, self._complete = governing, started, guard, complete
        self._machines, self._cues = project.machines, project.cues
        self._standing = _standing(replace(guard, key_of=roles.key_of), view)
        self._reading = _reading(view, docs_index)
        self._read = _served(view, docs_index, spelled, roles.done, archived=False, waiting=roles.waiting)
        self._read_archived = _served(view, docs_index, spelled, roles.done, archived=True)
        self._writer = reopening(completing(history.recorded(_writer(shelf, roles, gate), moves=True)))
        self._assign = history.recorded(assign)
        self._create = history.recorded(_creator(shelf, config, gate, link, bool(settings.get("cohort_milestone"))))
        self._edit = edit_recorded
        self._judge = _editor(shelf, gate, link, roles.attention, _unstarted(roles), True, roles.review)
        self._comment = _commenter(shelf, history)
        self._remember = remember
        self._archive = history.recorded(_archiver(shelf, gate))
        self._restore = history.recorded(_restorer(shelf, migrations, gate))
        self._reopen = reopening(history.recorded(_reopener(shelf, roles, gate)))
        self._retire = history.recorded(_retirer(shelf, roles))
        self._milestones = stored_milestones.lister(stored, roles.done)
        self._read_milestone = stored_milestones.reader(stored, roles.done)
        self._create_milestone = stored_milestones.creator(stored)
        self._milestone_log: EventLog | None = None  # the log a created milestone's open move is published on
        self._reads_of: Callable[[EventLog], PullReads] | None = None
        self._edit_milestone = stored_milestones.editor(stored)
        self._archive_milestone = stored_milestones.archiver(stored, lambda names: view.holding(roles.done, names))
        self._restore_milestone = stored_milestones.restorer(stored, restore_doc)
        self._read_docs = native_docs.reader(root, docs_index)
        self._read_doc = lambda doc: self._read_docs([doc])[0]
        self._docs = native_docs.lister(root, docs_index)
        self._create_doc = native_docs.creator(root, docs_index)
        self._edit_doc = native_docs.editor(root, docs_index)
        self._archive_doc = native_docs.archiver(root, docs_index)
        self._restore_doc = restore_doc
        self._move_doc = native_docs.mover(root, docs_index)

    def machines(self, qualify: Qualify, workflows: Collection[str]) -> dict[str, dict]:
        """Every machine the page draws, the Board's as `board`, naming workflows as `qualify` does; `workflows` are
        the `<instance>/<workflow>` names the config lists, so a writer naming another is refused."""
        return self._machines(qualify, workflows)

    def cues(self, qualify: Qualify) -> Sequence[dict]:
        """The workflow cues the page draws, each `{dag, ...}` with its workflow named as `qualify` does."""
        return self._cues(qualify)

    def attach(self, log: EventLog, *, drawn: Mapping[str, dict] | None = None) -> None:
        """What a context that reads the Board from the read model, and so never calls `start`, needs of the event log:
        given the machines the page draws, a write saves its task's row, card fields and search entry in its own transaction."""
        self._store.engine = log.engine  # the pull requests and links live in the view's history store
        reads_of = self._reads_of
        self._store.reads = cache(lambda: reads_of(log)) if reads_of else None
        self._milestone_log = log
        self._doc_index.engine = log.engine
        self._history.attach(log.engine, drawn=drawn)
        self._governing.held = policy_store.current(
            log, self._started, _loaded
        )  # a policy write governs with no reload
        if isinstance(watched := self.waits, Watches):  # a board with no machine file watches nothing
            watched.read = policy_store.current(
                log, dict(watched), lambda held: waits_of(held) if held is not None else {}
            )
        self._view.attach(log.engine)
        if self._settings.get("complete_done"):
            for done_task in self._view.finished(self.roles.done):
                self._complete(done_task)  # a Done task left on the board before a move completed it on landing

    def read_pulls_with(self, reads_of: Callable[[EventLog], PullReads]) -> None:
        """Settle a rule on a pull request by the reads `reads_of` builds over the log the board attaches to, as the pull
        requests context's forge adapter answers them; a board given none leaves each stored answer as it is."""
        self._reads_of = reads_of

    def start(self, feed: BoardFeed, group: str, log: EventLog) -> None:
        """Begin placing the Board's tasks on the feed; `group` is a name unique to this running view, and `log` the event log of its database."""
        self.attach(log, drawn=feed.machines)
        for task, aliases in self._view.listed():
            for alias in aliases:
                feed.alias(alias, task)

    def writer(self, task: str, status: str, actor: str) -> Written:
        """Set a task's status for `actor` when the page moves it, and say what it did."""
        return self._writer(task, status, actor)

    def assign(self, task: str, model: str, effort: str | None, /, actor: str = OPERATOR) -> Written:
        """Set a task's `model` and `effort` for `actor`, as the page does when starting a task's session."""
        return self._assign(task, model, effort, actor=actor)

    def read(self, task: str, /) -> Mapping[str, Any] | None:
        """A task's full record keyed by its editable fields, or None when the board has no such task."""
        return self._read(task)

    def read_archived(self, task: str, /) -> Mapping[str, Any] | None:
        """A task's full record, an archived one's included, which `read` never finds: a live task answers too, so a found
        record does not show the task is archived. Its `start_criteria` are always empty."""
        return self._read_archived(task)

    def edit(
        self,
        task: str,
        changes: Mapping[str, Any],
        comment: str | Sequence[str],
        /,
        actor: str = OPERATOR,
        over: str = "",
    ) -> Written:
        """Apply every change to a task in one write, with a comment or a list of them. With `over`, the `version` an
        audit judged, the write lands only on that record: a task changed since is no refusal (`transient`), judged again."""
        return self._edit(task, changes, comment, actor=actor, over=over)

    def judge(
        self,
        task: str,
        changes: Mapping[str, Any],
        comment: str | Sequence[str],
        /,
        actor: str = OPERATOR,
        over: str = "",
    ) -> Written:
        """What the board's rules say of an edit by the task actor, which they never refuse: the refusal, or ok, and
        nothing is written. The actor reads it as a fact before it writes a move."""
        return self._judge(task, changes, comment, actor=actor, over=over)

    def comment(self, task: str, text: str, actor: str) -> Written | None:
        """Add a plain comment beside an edit, or None where the edit must write it."""
        return self._comment(task, text, actor)

    def remember(self, memories: Mapping[str, Mapping[str, Any]]) -> Mapping[str, Written]:
        """Keep each named task's whole `actorMemory` in one transaction, and answer each task's `Written`."""
        return self._remember(memories)

    def archive(self, task: str, reason: str, /, actor: str = OPERATOR) -> Written:
        """Archive a task from any column, with the reason when there is one."""
        return self._archive(task, reason, actor=actor)

    def restore(self, task: str, /) -> Written:
        """Return an archived task to the board in the State it was archived in; a State the active definition lacks
        lands in its `migrations` entry's State, entered through the guard. A task with no History, one already on the
        board, and one whose State has neither are refused."""
        return self._restore(task)

    def standing(self, task: str, lanes: Collection[str]) -> Mapping[str, Mapping[str, Any] | None]:
        """The update to the move of a task to each of the lanes that the board's rules make for the task as it stands: a
        refusal, and the verdict of each actor a rule exempts (`Move.actors`); None for a lane no rule refuses. The task is
        read once for all its lanes."""
        return self._standing(task, lanes)

    def readable(self, front: Mapping[str, Any], body: str) -> str:
        """What the board's `readable` rules find broken in the description of a task, or "" when it reads well."""
        return self._guard.readable(front, body)

    def complete(self, task: str, /) -> Written:
        """Move a Done task out of the lanes into the board's completed tasks; one that is not Done, is already completed
        or has no file is refused. A completed task is still read and edited."""
        return self._complete(task)

    def reopen(self, task: str, reason: str, /, actor: str = TASK_ACTOR, ready: bool = False) -> Written:
        """Return a Done task, completed or not, to the working State with `reason` as its comment, as `actor`. A task that
        is not Done is refused."""
        return self._reopen(task, reason, actor=actor, ready=ready)

    def retire(self, task: str, /) -> Written:
        """Settle a finished task: a Done task is archived, keeping Done, and an archived one stays archived; an open or
        unknown task is refused."""
        return self._retire(task)

    def create(self, title: str, details: Mapping[str, Any], /, actor: str = OPERATOR, cohort: bool = False) -> Written:
        """Create a task with this title and details in the starting lane. `details` holds only the fields the page filled
        (`description`, `priority`, `impact`, `urgency`, `tier`, `labels`, `milestone`, `assignee`, `dependencies`,
        `acceptanceCriteria`); a caller in the same process may pass any other field `edit` sets. `cohort` says the task is
        one of a batch of two or more. A successful `Written.output` is the new task's id."""
        return self._create(title, details, actor=actor, cohort=cohort)

    def one_write(self) -> AbstractContextManager[Any]:
        """A block whose creates and edits on this thread land in one write transaction under one write lock, each in a
        savepoint of it; inside another such block, a savepoint of that one, whose raise undoes its writes alone."""
        return self._history.writing()

    def one_row(self, task: str) -> AbstractContextManager[Mapping[str, Any] | None]:
        """A block over one read of a task's stored row, which it yields (None where the board holds none): this thread's
        `read` and `edit` of the task answer from it until the edit writes, and a write gives the feed the row to judge by."""
        return self._view.one_row(task)

    def reading(self, tasks: Collection[str]) -> AbstractContextManager[Any]:
        """A block in which this thread's `read` and `read_archived` of the tasks named answer from one read of them all."""
        return self._reading(tasks)

    def milestones(self) -> list[Mapping[str, Any]]:
        """Every open milestone as `{id, title, outcome, specs, adrs, retro, description}`, oldest id first."""
        return self._milestones()

    def read_milestone(self, milestone: str) -> Mapping[str, Any] | None:
        """One milestone's record, or None when the board has no milestone with that id. An archived milestone is read
        too, with `archived` true: a caller that needs an open one checks it."""
        return self._read_milestone(milestone)

    def create_milestone(self, title: str, details: Mapping[str, Any]) -> Written:
        """Open a milestone with this title and details (`outcome` and `retro` as text, `adrs` as a list, each optional; any
        other detail is refused). Its `specs` are the docs it owns, filed with `create_doc`, never set here. A successful
        `Written.output` is the new milestone's id and `Written.uuid` its UUID; its row is stored in the transaction that
        publishes its open move on the `milestone` machine once, so a create whose event is not appended stores nothing."""
        if (log := self._milestone_log) is None:
            return self._create_milestone(title, details, None)
        return self._create_milestone(
            title,
            details,
            lambda milestone, then: machine_events.publish(
                MILESTONE,
                OPENED,
                actor="starpulse",
                run=milestone,
                event_id=f"{MILESTONE}:{milestone}:{OPENED}",
                log=log,
                then=then,
            ),
        )

    def edit_milestone(self, milestone: str, changes: Mapping[str, Any]) -> Written:
        """Replace the `title`, `outcome`, `adrs` or `retro` a milestone is given, keeping the rest. Its `specs` are the docs
        it owns, so no edit sets them."""
        return self._edit_milestone(milestone, changes)

    def archive_milestone(self, milestone: str) -> Written:
        """Archive a milestone."""
        return self._archive_milestone(milestone)

    def restore_milestone(self, milestone: str) -> Written:
        """Open an archived milestone again and restore the specs it owns, one already open left as it is. A milestone
        that does not exist, or is already open, is refused."""
        return self._restore_milestone(milestone)

    def read_doc(self, doc: str) -> Mapping[str, Any] | None:
        """One doc's record with its `body`, or None when the board has no doc with that id. An archived doc is read
        too, with `archived` true, so a record does not show the doc is open."""
        return self._read_doc(doc)

    def read_docs(self, docs: Sequence[str]) -> list[Mapping[str, Any] | None]:
        """The records of the docs `docs` name, as `read_doc` gives each, in that order and None for an id naming none;
        the index is read once for all of them."""
        return self._read_docs(docs)

    def docs(self, kind: str, offset: int, limit: int) -> tuple[list[Mapping[str, Any]], int]:
        """The page from `offset`, at most `limit` long, of the records of the docs whose `type` is `kind`, an open one
        before an archived one, each without its `body`, and how many docs have that type."""
        return self._docs(kind, offset, limit)

    def create_doc(self, title: str, details: Mapping[str, Any]) -> Written:
        """File a doc with this title and details: `task` or `milestone`, exactly one, naming the existing owner; and
        optionally `type` (`specification`, `guide`, `readme`, `postmortem` or `other`, the default), `folder` under the
        board's `docs/`, `extension` and `body`. A successful `Written.output` is the new doc's id."""
        return self._create_doc(title, details)

    def edit_doc(self, doc: str, changes: Mapping[str, Any]) -> Written:
        """Replace the `title`, `type` or `body` a doc is given, keeping the rest."""
        return self._edit_doc(doc, changes)

    def archive_doc(self, doc: str) -> Written:
        """Archive a doc."""
        return self._archive_doc(doc)

    def restore_doc(self, doc: str, folder: str = "", /) -> Written:
        """Return an archived doc's file, unchanged, to the board's docs under `folder` (a path of plain names under
        `docs/`, `docs/` itself when blank); a doc with no archived file, one whose id is already open, or whose
        destination file exists is refused."""
        return self._restore_doc(doc, folder)

    def move_doc(self, doc: str, folder: str, /) -> Written:
        """Move an open doc's file to `folder` (a path of plain names under `docs/`, `docs/` itself when blank), keeping
        its name. A doc that is archived, or whose destination file exists, is refused."""
        return self._move_doc(doc, folder)


def _loaded(held: Policy | None) -> tuple[rules.Rule, ...]:
    return rules.load(guards_of(held) if held is not None else [])


#: How many tasks' standing verdicts `_standing` keeps, the oldest placed dropped first.
_STANDING_KEPT = 512

#: The columns a row's every event moves, which no rendered file holds: a verdict stays while the rest of the row does.
_MOVING = ("version", "updated_at")


def _standing(guard: Guard, view: TaskView) -> Callable[[str, Collection[str]], dict[str, dict[str, Any] | None]]:
    """The board rules' verdict on moving the task `task` to each of `lanes` as its History stands now: a lane with no
    refusing rule maps to None, and a task with no History to no lane.

    A task is read once and each lane judged once while it stands (its History row) under the same rules, the verdicts
    shared by every reader thread: judging the rules costs tens of milliseconds, the read and parse under one."""

    versions: dict[str, tuple[tuple, dict, str, dict[str, dict[str, Any] | None]]] = {}
    judging = threading.Lock()

    def standing(task: str, lanes: Collection[str]) -> dict[str, dict[str, Any] | None]:
        if (row := view.row(task)) is None:
            return {}
        with judging:
            held = versions.get(row["id"])
            fields = json.dumps({key: value for key, value in row.items() if key not in _MOVING}, default=str)
            content = (tuple(guard.rules), fields)
            if held is None or held[0] != content:
                record = _record_from(row, {})
                held = versions[row["id"]] = (content, _front_of(record) | _typed(record), "", {})
                if len(versions) > _STANDING_KEPT:
                    del versions[next(iter(versions))]
            for lane in lanes:
                if lane not in held[3]:
                    held[3][lane] = guard.standing(held[1], held[2], lane)
            return {lane: held[3][lane] for lane in lanes}

    return standing


def _statuses(states: Mapping[str, Mapping[str, Any]]) -> tuple[str, ...]:
    """The status each labelled, non-final state of the Board machine spells, a hidden one after the rest."""
    lanes = [spec for spec in states.values() if spec.get("label") and not spec.get("final")]
    return tuple(spec["label"] for spec in sorted(lanes, key=lambda spec: bool(spec.get("hidden"))))


def _state_from(view: TaskView) -> Callable[[str], str | None]:
    """A lookup of the state (its lane id) of a task's History, None for a task with none."""

    def state(task: str) -> str | None:
        return None if (row := view.row(task)) is None else row["state_key"]

    return state


def _reading(view: TaskView, docs: DocIndex) -> Callable[[Collection[str]], AbstractContextManager[Any]]:
    """The block in which a read of the tasks named takes their rows and their owned docs each from one read of them all."""

    @contextmanager
    def reading(tasks: Collection[str]) -> Generator[None]:
        with view.reading(tasks), docs.reading(tasks):
            yield

    return reading


def _served(
    view: TaskView,
    docs: DocIndex,
    spelled: Mapping[str, str],
    done: str | None,
    *,
    archived: bool,
    waiting: str | None = None,
) -> Callable[[str], dict[str, Any] | None]:
    """A board reader of a task's History record, its `documentation` the docs it owns then its links that name none; the archived reader answers any task, the live one an unarchived task or
    an archived Done one, which the board keeps readable.
    A Done or archived task has nothing left to start, and a task outside Waiting no event wait."""

    def read(task: str, /) -> dict[str, Any] | None:
        if (row := view.row(task)) is None:
            return None
        lane = row["state_key"]
        if not archived and row["archived"]:
            return None
        record = _record_from(row, spelled)
        record["documentation"] = [
            *docs.owned_by(row["id"], row["uuid"]),
            *(link for link in record["documentation"] if not doc_id(link)),
        ]
        return {**record, "start_criteria": [] if archived else _live_criteria(record, lane, done, waiting)}

    return read
