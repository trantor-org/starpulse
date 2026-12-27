"""StarPulse's own board: one Markdown file per task under `.starpulse/board/`, written in Python.

The files use the front matter Backlog.md's tasks use, and `starpulse.board.adapters.native_scan` reads them: the lanes are the
`statuses` of `config.yml` and a task is a file under `tasks/`. `starpulse.board.adapters.native_writes` holds its write
verbs; this adapter creates the board, empty, when its directory is absent. `NativeBoard` is the only board StarPulse has.
"""

import logging
import re
import shutil
import tempfile
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import yaml
from sqlalchemy import select
from sqlalchemy.engine import Engine

from starpulse.board.adapters import native_docs, stored_milestones
from starpulse.board.adapters.native_doc_index import index_of
from starpulse.board.adapters.native_filing import Filing
from starpulse.board.adapters.native_proposed import Proposals
from starpulse.board.adapters.native_reads import (
    _archived_from,
    _opened,
    _served,
    _served_many,
    _standing,
    _state_from,
    _statuses,
)
from starpulse.board.adapters.native_record import (
    _column_values,
    _Spelled,
    listed_comment,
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
    _doc_linker,
    _edited,
    _editor,
    _reopener,
    _restorer,
    _retirer,
    _Shelf,
    _unstarted,
    _writer,
)
from starpulse.board.adapters.task_history import TaskHistory
from starpulse.board.adapters.task_view import TaskView
from starpulse.board.model import cells
from starpulse.board.model.bindings import Policy, Watches, waits_of
from starpulse.board.model.judge import Judge, compiled
from starpulse.board.model.writes import (
    OPERATOR,
    TASK_ACTOR,
    Written,
)
from starpulse.contracts.requests.filters import Term
from starpulse.contracts.tasks.task_keys import TaskKeys, native_keys
from starpulse.event_log.location import project_folder
from starpulse.event_log.store.task_lists import TaskLists
from starpulse.event_log.tables import pull_requests, task_links
from starpulse.machine_engine.model.state_roles import ATTENTION, READY, REVIEW, WAITING, StateRoles
lazy from starpulse.board.adapters import (
    native_together,  # it imports the writer's client, and with it pydantic
    policy_store,  # it imports the event log, and with it pydantic
)
lazy from starpulse.event_log.readmodel.read_model import ReadModel  # it imports the models of every context
lazy from starpulse.event_log.writer import client  # it imports pydantic
lazy from starpulse.machine_engine.adapters.machine_files import read_document

if TYPE_CHECKING:
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.event_log.event_log import EventLog
    from starpulse.machine_engine.model.workflow_names import Qualify

logger = logging.getLogger(__name__)

#: Where the board lives, relative to the config's directory (or the working directory without a config).
DEFAULT_PATH = ".starpulse/board"
#: The `[board]` settings this adapter reads: `path` is the board's directory, `machine` a machine file for the Board,
#: relative to the config, `criteria` a retired setting that is read and ignored, `types` the names a task's `type` may
#: take (retired: the task type enum), `default_profiles` the profile a task of a kind and size draws when it names none, `time_budgets` the minutes a task of a
#: kind and size is meant to take in the working lane, `transcripts` the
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
    "types",  # retired: a task's type is a key of the owner's type list, the setting does nothing
    "default_profiles",
    "time_budgets",
    "alert_rules",  # read by the park, not the board: `[board] alert_rules`
    "timezone",  # read by the feed, not the board: `[board] timezone`
    "entry",
    "warn_actors",
    "transcripts",
    "complete_done",
    "complete_keep_labels",
    "policy_rows",
    "cohort_milestone",
    "phase_machine",
    "delivery_phase",
    "attended_label",  # retired: the setting does nothing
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


def _listed(store: _Store) -> Callable[[str], list[str]]:
    """A lookup of the keys of the owner's `kind` or `type` list; a board that has not started has no store, and lists
    none."""

    def read(field: str) -> list[str]:
        return [] if store.engine is None else TaskLists(store.engine).keys(field)

    return read


def _pull_of(store: _Store) -> Callable[[str, int], dict[str, Any] | None]:
    """A lookup of the verdict record of the stored pull request `(repository, number)` as `{number, state, draft, checks,
    settled, conflict, threads}`, None when the store holds none.
    An open pull request whose conflict verdict is still unknown reads the forge's answer instead: the event that carries it
    can trail the save of the pull request. A board that has not started has no store."""

    def read(repo: str, number: int) -> dict[str, Any] | None:
        if store.engine is None:
            return None
        query = select(pull_requests.c.verdict)
        query = query.where(pull_requests.c.repo == repo, pull_requests.c.number == number)
        with store.engine.connect() as db:
            verdict = db.execute(query).scalar()
        if verdict is None:
            return None
        pull = {key: verdict[key] for key in ("state", "draft", "checks", "settled", "conflict")}
        if pull["state"] == "open" and pull["conflict"] == "unknown":
            pull["conflict"] = _settled_conflict(store.reads() if store.reads else None, repo, number) or "unknown"
        return {"number": number, **pull, "threads": verdict["unresolved"]}

    return read


def _trail_of(store: _Store) -> Callable[[str, str], list[dict[str, Any]]]:
    """A lookup of every step (`state` and `event`, oldest first) a machine recorded for the task of a key, none when
    the board has not started."""

    def read(machine: str, task: str) -> list[dict[str, Any]]:
        if store.engine is None or not task:
            return []
        return ReadModel(store.engine).task_steps(machine, task)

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


class _Governing:
    """The rules in force: the ones the board started with, until an attached log's stored policy governs."""

    def __init__(self, held: Callable[[], Any]) -> None:
        self.held = held

    def __call__(self) -> Any:
        return self.held()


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


def board_folder(settings: Mapping[str, Any], base: Path) -> Path:
    """The folder `settings["path"]` names, from `base`; with none, the project's `DEFAULT_PATH`."""
    return base / str(settings["path"]) if "path" in settings else project_folder(base) / DEFAULT_PATH


def task_keys(settings: Mapping[str, Any], base: Path) -> TaskKeys:
    """The task keys of the native board at `settings["path"]`, named by the `task_prefix` its `config.yml` sets."""
    return native_keys(read_config(board_folder(settings, base)).prefix)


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

    _filing: Filing | None = None
    document: Mapping[str, Any] | None
    """The Board machine document the board judges by; None with no `machine` setting."""

    def __init__(self, settings: Mapping[str, Any], base: Path, document: Mapping[str, Any] | None = None) -> None:
        """`document` is the Board machine's active version in the store; without one the `machine` file is read."""
        if hooks := sorted(settings.keys() & _HOOK_KEYS):
            raise ValueError(
                f"board: hook key(s) {', '.join(hooks)} run no command; bind the behavior in a policy (`POST /api/v1/policies` creates one, `PATCH /api/v1/policies/<name>` edits it)"
            )
        if unknown := sorted(settings.keys() - _SETTINGS):
            raise ValueError(f"board: unknown key(s) {', '.join(unknown)}; known: {', '.join(sorted(_SETTINGS))}")
        rows = settings.get("policy_rows")
        if rows is not None and not isinstance(rows, Policy):
            raise ValueError(
                "board: `policy_rows` is the stored policy StarPulse hands the board; a config does not set it"
            )
        root = board_folder(settings, base)
        _create(root, project_folder(base.resolve()).name)
        docs_index = index_of(root)
        link = _doc_linker()
        restore_doc = native_docs.restorer(root, docs_index)
        migrations: Mapping[str, str] = {}
        states: Mapping[str, Mapping[str, Any]] = {}
        if "machine" not in settings:
            document = None
        else:
            document = document or read_document(base / str(settings["machine"]))
            migrations = document.get("migrations", {})
            states = document.get("states", {})
        store = _Store()
        view = TaskView()
        matrix = settings.get("default_profiles", {})

        started = compiled(rows)
        governing = _Governing(lambda: started)
        guard = Judge(
            governing,
            _state_from(view),
            archived=_archived_from(view),
            pull_of=_pull_of(store),
            trail_of=_trail_of(store),
            linked=_linked(store),
            listed=_listed(store),
            effects=cells.load(settings["entry"]) if "entry" in settings else (),
            warn_actors=_warn_actors(settings),
            dependencies_of=view.dependencies_of,
            matrix=matrix,
        )

        project = project_board(root, settings, base, _statuses(states), document)
        config, roles = project.config, project.roles
        spelled = _Spelled(roles, config.statuses)
        history = TaskHistory(roles.key_of)
        shelf = _Shelf(root, view, spelled, roles.resting_end, roles.final, history.writing)
        gate = replace(
            guard,
            waiting=roles.meant(WAITING),
            attention=roles.meant(ATTENTION),
            done=roles.resting_end,
            final_lane=roles.final,
            ready=spelled.get(roles.meant(READY) or "", ""),
            holders=shelf.holders,
            names=roles.names(),
            statuses=dict(spelled),
        )

        def assign(task: str, model: str, effort: str | None, /, actor: str = OPERATOR) -> Written:
            values = _column_values({"model": model, "effort": effort}, spelled)
            return _edited(shelf, history, task, lambda _: {"actor": actor, "changes": values}, gate)

        complete = history.recorded(_completer(shelf, history, roles, settings.get("complete_keep_labels"), gate))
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
                    client.once_sent(lambda: complete(task))
                return written

            return land

        def keep_milestone_open(task: str) -> None:
            row = view.place(task)
            if row and not row["archived"] and not roles.has("done", row["state_key"]):
                reopen_milestone(str(row["milestone"] or ""))  # an open task's milestone is never archived

        def reopening(write: Callable[..., Written]) -> Callable[..., Written]:
            def land(task: str, *rest: Any, **named: Any) -> Written:
                written = write(task, *rest, **named)
                if written.ok:
                    client.once_sent(lambda: keep_milestone_open(task))
                return written

            return land

        def reopening_edit(edit: Callable[..., Written]) -> Callable[..., Written]:
            def land(task: str, changes: Mapping[str, Any], *rest: Any, **named: Any) -> Written:
                written = edit(task, changes, *rest, **named)
                # only a lane or a milestone puts an open task under an archived milestone, so no other edit reads for it
                if written.ok and changes.keys() & {"status", "milestone"}:
                    client.once_sent(lambda: keep_milestone_open(task))
                return written

            return land

        edit_recorded = reopening_edit(
            completing_edit(
                history.recorded(
                    _editor(
                        shelf,
                        history,
                        gate,
                        link,
                        _unstarted(roles),
                        review=roles.meant(REVIEW),
                    )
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
        self._base, self.document, self._drawn = base, document, None
        self._settings, self._store, self._view, self._doc_index, self._history = (
            settings,
            store,
            view,
            docs_index,
            history,
        )
        self._governing, self._started, self._guard, self._complete = governing, started, guard, complete
        self._machines, self._cues = project.machines, project.cues
        self._standing = _standing(replace(guard, names=roles.names()), view)
        self._read = _served(view, docs_index, spelled, roles.resting_end, archived=False, waiting=roles.meant(WAITING))
        self._read_archived = _served(view, docs_index, spelled, roles.resting_end, archived=True)
        self._read_owned = _served_many(view, docs_index)
        self._opened, self._doc_titles = _opened(stored), docs_index.titled
        self._writer = reopening(completing(history.recorded(_writer(shelf, history, roles, gate))))
        self._assign = history.recorded(assign)
        cohort = bool(settings.get("cohort_milestone"))
        self._filing = Filing(history, view, config, spelled, link, gate, roles, cohort)
        history.judged_by(self._filing.board)
        self._edit = edit_recorded
        self._judge = _editor(shelf, history, gate, link, _unstarted(roles), True, roles.meant(REVIEW))
        self._comment = _commenter(shelf, history)
        self.proposals = Proposals(gate, spelled, link, _unstarted(roles), roles.meant(REVIEW), self._filing)
        self._remember = remember
        self._archive = history.recorded(_archiver(shelf, history, gate))
        self._restore = history.recorded(_restorer(shelf, history, migrations, gate))
        self._reopen = reopening(history.recorded(_reopener(shelf, history, roles, gate)))
        self._retire = history.recorded(_retirer(shelf, history, roles))
        self._milestones = stored_milestones.lister(stored, roles.resting_end)
        self._read_milestones = stored_milestones.reader(stored, roles.resting_end)
        self._read_milestone = lambda milestone: self._read_milestones([milestone])[0]
        self._create_milestone = stored_milestones.creator(stored)
        self._milestone_log: EventLog | None = None  # the log a created milestone's open move is published on
        self._reads_of: Callable[[EventLog], PullReads] | None = None
        self._edit_milestone = stored_milestones.editor(stored)
        self._archive_milestone = stored_milestones.archiver(
            stored, lambda names: view.holding(roles.resting_end, names)
        )
        self._restore_milestone = stored_milestones.restorer(stored, restore_doc)
        read_docs = native_docs.reader(root, docs_index)
        self._read_doc = lambda doc: read_docs([doc])[0]
        self._docs = native_docs.lister(root, docs_index)
        self.docs_page = native_docs.pager(root, docs_index)
        self.milestones_page = stored_milestones.pager(stored, roles.resting_end)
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
        self._milestone_log, self._drawn = log, drawn
        self._doc_index.engine = log.engine
        self._history.attach(log.engine, drawn=drawn, roles=self.roles)
        self._governing.held = policy_store.current(
            log, self._started, compiled
        )  # a policy write governs with no reload
        self._governing()  # loaded and compiled here, so no first read after a start pays for it
        if isinstance(watched := self.waits, Watches):  # a board with no machine file watches nothing
            watched.read = policy_store.current(
                log, dict(watched), lambda held: waits_of(held) if held is not None else {}
            )
        self._view.attach(log.engine)
        if self._settings.get("complete_done"):
            for done_task in self._view.finished(self.roles.resting_end):
                self._complete(done_task)  # a Done task left on the board before a move completed it on landing

    def swap(self, fresh: NativeBoard) -> None:
        """Become `fresh`, a board built from another version of the Board machine, in place: the board and its `roles`
        stay the objects their holders read, and an attached board attaches again."""
        object.__setattr__(self.roles, "__dict__", dict(vars(fresh.roles)))  # one assignment: no reader sees half
        fresh.roles, fresh._reads_of = self.roles, self._reads_of
        if self._milestone_log is not None:
            fresh.attach(self._milestone_log, drawn=self._drawn)
        self.__dict__ = fresh.__dict__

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

    def read_owned(self, tasks: Collection[str], /) -> Mapping[str, Mapping[str, Any]]:
        """What each of `tasks` the board holds owns but its comments, by id, read together."""
        return self._read_owned(tasks)

    def comments_of(self, tasks: Collection[str], /) -> Mapping[str, list[dict[str, Any]]]:
        """The comments of each of `tasks` the board holds, by id, oldest first, as a list serves them, read together."""
        return {task: [listed_comment(each) for each in held] for task, held in self._view.comments_of(tasks).items()}

    def read_opened(self, task: str, /) -> tuple[Mapping[str, Any], Mapping[str, Any] | None] | None:
        """What one open of `task` draws that its card lacks, read by one statement: the fields of its record a `FULL`
        view takes, and its milestone's title, description and specs, None for none; None for a task with no History."""
        return self._opened(task)

    def doc_titles(self, docs: Sequence[str]) -> list[dict[str, str]]:
        """The `id`, `title` and `type` of the doc each of `docs` names, in that order and none for an id naming none,
        read from the index by one statement."""
        return self._doc_titles(docs)

    def comments_page(
        self, uuid: str, groups: list[list[Term]], after: int, limit: int, /
    ) -> tuple[list[dict[str, Any]], int]:
        """The first `limit` comments past number `after` of the Task `uuid` that the terms of `groups` (`actor`) keep,
        oldest first, as a list serves them, and how many they keep."""
        found, total = self._view.comments_page(uuid, groups, after, limit)
        return [listed_comment(each) for each in found], total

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
        actor: str = TASK_ACTOR,
        over: str = "",
    ) -> Written:
        """What the board's rules say of an edit by `actor`: the refusal, or ok, and nothing is written. The task actor,
        which they never refuse, reads its own as a fact before it writes a move."""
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

    def create(self, title: str, details: Mapping[str, Any], /, actor: str = OPERATOR) -> Written:
        """Create a task with this title and details in the starting lane. `details` holds only the fields the page filled
        (`description`, `priority`, `impact`, `urgency`, `tier`, `labels`, `milestone`, `assignee`, `dependencies`,
        `acceptanceCriteria`); a caller in the same process may pass any other field `edit` sets. A successful
        `Written.output` is the new task's id."""
        if (filing := self.filing()) is None:
            return Written(False, f"{title}: the board has no History to file it in", unavailable=True)
        return filing.file(title, details, actor)

    def filing(self) -> Filing | None:
        """The board's creates; None before the History is attached."""
        return None if self._filing is None or self._history.engine is None else self._filing

    def together(self) -> AbstractContextManager[native_together.Together]:
        """A block whose task edits land as one or not at all, a writer's process included (`native_together`)."""
        return native_together.together(self._history, self._view, routed=self._history.routed())

    def one_row(self, task: str) -> AbstractContextManager[Mapping[str, Any] | None]:
        """A block over one read of a task's stored row, which it yields (None where the board holds none): this thread's
        `read` and `edit` of the task answer from it until the edit writes, and a write gives the feed the row to judge by."""
        return self._view.one_row(task)

    def milestones(self) -> list[Mapping[str, Any]]:
        """Every open milestone as `{id, title, outcome, specs, adrs, retro, description}`, oldest id first."""
        return self._milestones()

    def read_milestone(self, milestone: str) -> Mapping[str, Any] | None:
        """One milestone's record, or None when the board has no milestone with that id. An archived milestone is read
        too, with `archived` true: a caller that needs an open one checks it."""
        return self._read_milestone(milestone)

    def read_milestones(self, milestones: Sequence[str]) -> list[Mapping[str, Any] | None]:
        """The records of the milestones `milestones` name, as `read_milestone` gives each, in that order and None for an
        id naming none; they are read once for all of them."""
        return self._read_milestones(milestones)

    def create_milestone(self, title: str, details: Mapping[str, Any]) -> Written:
        """Open a milestone with this title and details (`outcome` and `retro` as text, `adrs` as a list, each optional; any
        other detail is refused). Its `specs` are the docs it owns, filed with `create_doc`, never set here. A successful
        `Written.output` is the new milestone's id and `Written.uuid` its UUID; its row is stored in the transaction that
        publishes its open move on the `milestone` machine once, so a create whose event is not appended stores nothing."""
        return self._create_milestone(title, details, self._milestone_log)

    def edit_milestone(self, milestone: str, changes: Mapping[str, Any]) -> Written:
        """Replace the `title`, `outcome`, `adrs` or `retro` a milestone is given, keeping the rest. Its `specs` are the docs
        it owns, so no edit sets them."""
        return self._edit_milestone(milestone, changes)

    def archive_milestone(self, milestone: str, reason: str | None = None) -> Written:
        """Archive a milestone, keeping `reason`."""
        return self._archive_milestone(milestone, reason)

    def restore_milestone(self, milestone: str) -> Written:
        """Open an archived milestone again and restore the specs it owns, one already open left as it is. A milestone
        that does not exist, or is already open, is refused."""
        return self._restore_milestone(milestone)

    def read_doc(self, doc: str) -> Mapping[str, Any] | None:
        """One doc's record with its `body`, or None when the board has no doc with that id. An archived doc is read
        too, with `archived` true, so a record does not show the doc is open."""
        return self._read_doc(doc)

    def docs(self, kind: str, offset: int, limit: int) -> tuple[list[Mapping[str, Any]], int]:
        """The page from `offset`, at most `limit` long, of the records of the docs whose `type` is `kind`, an open one
        before an archived one, each without its `body`, and how many docs have that type."""
        return self._docs(kind, offset, limit)

    def create_doc(
        self, title: str, details: Mapping[str, Any], *, since: float | None = None, besides: Collection[str] = ()
    ) -> Written:
        """File a doc with this title and details: `task` or `milestone`, exactly one, naming the existing owner; and
        optionally `type` (`specification`, `guide`, `readme`, `postmortem` or `other`, the default), `folder` under the
        board's `docs/`, `extension` and `body`. A successful `Written.output` is the new doc's id.

        With `since`, epoch seconds, an open doc of this title and owner filed since, and not one `besides` names,
        answers its id and files nothing."""
        return self._create_doc(title, details, since=since, besides=besides)

    def edit_doc(self, doc: str, changes: Mapping[str, Any]) -> Written:
        """Replace the `title`, `type` or `body` a doc is given, keeping the rest."""
        return self._edit_doc(doc, changes)

    def archive_doc(self, doc: str, reason: str | None = None) -> Written:
        """Archive a doc, keeping `reason`."""
        return self._archive_doc(doc, reason)

    def restore_doc(self, doc: str, folder: str | None = None, /) -> Written:
        """Return an archived doc's file, unchanged, to the board's docs under `folder` (a path of plain names under
        `docs/`, `docs/` itself when blank, the folder it was archived from when None); a doc with no archived file, one
        whose id is already open, or whose destination file exists is refused."""
        return self._restore_doc(doc, folder)

    def move_doc(self, doc: str, folder: str, /) -> Written:
        """Move an open doc's file to `folder` (a path of plain names under `docs/`, `docs/` itself when blank), keeping
        its name. A doc that is archived, or whose destination file exists, is refused."""
        return self._move_doc(doc, folder)
