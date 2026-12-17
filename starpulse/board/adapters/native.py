"""StarPulse's own board: one Markdown file per task under `.starpulse/board/`, written in Python.

The files use the front matter Backlog.md's tasks use, and `starpulse.board.adapters.native_scan` reads them: the lanes are the
`statuses` of `config.yml` and a task is a file under `tasks/`. This adapter adds the writer that edits the files, and
creates the board, empty, when its directory is absent. `NativeBoard` is the only board StarPulse has.
"""

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol, get_args

import yaml
from sqlalchemy import select
from sqlalchemy.engine import Engine

from starpulse.board.adapters import item_uuid, native_docs, stored_milestones
from starpulse.board.adapters.native_doc_index import DocIndex, index_of
from starpulse.board.adapters.native_scan import (
    _CRITERIA,
    _HEADED_DESCRIPTION,
    _ITEM,
    _NOTES,
    DEFAULT_PREFIX,
    DEFAULT_STATUSES,
    BacklogConfig,
    _description,
    _split,
    _strings,
    assigned_fields,
    project_board,
    read_config,
)
from starpulse.board.adapters.task_history import ARCHIVED_PREFIX, TaskHistory, appended, revises_plan
from starpulse.board.adapters.task_view import TaskView
from starpulse.board.model import criteria, entry, rules, write_steps
from starpulse.board.model.bindings import Policy, Watches, guards_of, waits_of
from starpulse.board.model.claims import assignee_of
from starpulse.board.model.guard import Guard
from starpulse.board.model.markdown import DEPENDENCY_REMOVED
from starpulse.board.model.rollup import checks_verdict
from starpulse.board.model.writes import (
    COMMENT_CAP,
    FLAGGED,
    HELD,
    MERGE_EVIDENCE,
    OPERATOR,
    TASK_ACTOR,
    Written,
    lane_request,
)
from starpulse.contracts.classification import ALLOWED, TaskType
from starpulse.contracts.doc_links import doc_id, upcast
from starpulse.contracts.task_keys import TaskKeys, native_keys
from starpulse.contracts.tiers import OVERRIDE, derived_tier
from starpulse.event_log import events as machine_events
from starpulse.event_log.readmodel.fold import Row
from starpulse.event_log.readmodel.queries import CARD_COLUMNS
from starpulse.event_log.store import StaleVersion
from starpulse.event_log.tables import pull_requests, task_links
from starpulse.machine_engine.model.board_lanes import status_key
from starpulse.machine_engine.model.state_roles import StateRoles
lazy from starpulse.board.adapters import policy_store  # it imports the event log, and with it pydantic
lazy from starpulse.board.adapters.milestone_machine import MILESTONE, OPENED  # it loads its machine, and jsonschema
lazy from starpulse.github.adapters.outbound.rest import connect, get
lazy from starpulse.machine_engine.adapters.machine_loader import read_document

if TYPE_CHECKING:
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.contracts.operator_ask import OperatorAsk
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
#: The stamps' format, read as UTC.
_STAMP = "%Y-%m-%d %H:%M"
_NOTES_END = re.compile(r"\s*<!-- SECTION:NOTES:END -->")
_PLAN = re.compile(r"<!-- SECTION:PLAN:BEGIN -->(.*?)<!-- SECTION:PLAN:END -->", re.DOTALL)
_DONE = re.compile(r"<!-- DOD:BEGIN -->(.*?)<!-- DOD:END -->", re.DOTALL)
_FINAL_SUMMARY = re.compile(r"<!-- SECTION:FINAL_SUMMARY:BEGIN -->(.*?)<!-- SECTION:FINAL_SUMMARY:END -->", re.DOTALL)
_NEEDS_ATTENTION = re.compile(
    r"<!-- SECTION:NEEDS_ATTENTION:BEGIN -->(.*?)<!-- SECTION:NEEDS_ATTENTION:END -->", re.DOTALL
)
_COMMENTS_BEGIN = "<!-- COMMENTS:BEGIN -->"
_COMMENTS_END = "<!-- COMMENTS:END -->"
_COMMENTS_SECTION = re.compile(f"{_COMMENTS_BEGIN}(.*?){_COMMENTS_END}", re.DOTALL)
_COMMENT_HEAD = re.compile(r"created: (\S+ \S+)\n(?:author: ([^\n]+)\n)?---\n")
_SESSION_LINK = re.compile(r"\*\*Session Link:\*\* (?:local \w+ session `([^`]+)`|(\S+))")
_NOTES_SECTION = "\n## Implementation Notes\n\n<!-- SECTION:NOTES:BEGIN -->\n{}\n<!-- SECTION:NOTES:END -->\n"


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


#: GitHub lists a pull request's files `_FILES_PAGE` to a page and stops at 3000.
_FILES_PAGE, _FILES_PAGES = 100, 30


#: The stored label of each conflict verdict the forge answers; an unknown one names none.
_STORED_LABEL = {"mergeable": "MERGEABLE", "conflicted": "CONFLICTING"}


def _forge_mergeable(reads: PullReads | None, repo: str, number: int) -> str | None:
    """The stored label of the open pull request's conflict verdict the forge answers now, None when it is unreadable, has
    none yet, or the pull request ended: the forge posts that end as its event, so the stored label stands until it lands."""
    if reads is None:
        return None
    try:
        found = reads.verdicts(repo, number)
    except OSError:
        return None
    return _STORED_LABEL.get(found.conflict) if found.state == "open" else None


def _github_files(repo: str, number: int) -> list[str] | None:
    """The paths pull request `number` changes, None when GitHub is unreadable or its listing is cut at its cap."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    transport = connect(token, HOOK_TIMEOUT, caller="native")
    paths: list[str] = []
    try:
        for page in range(1, _FILES_PAGES + 1):
            items = get(transport, f"/repos/{repo}/pulls/{number}/files?per_page={_FILES_PAGE}&page={page}").get(
                "items", []
            )
            paths += [item["filename"] for item in items]
            if len(items) < _FILES_PAGE:
                return paths
    except OSError:
        pass
    return None


def _pull_of(store: _Store) -> Callable[[str, int, str | None], dict[str, Any] | None]:
    """A lookup of the stored pull request `(repository, number)` as `{state, draft, checks, threads, mergeable, body, files}`,
    None when the store holds none; `files` is None for a record saved before the store kept them. A board that has not started has no store.
    With `settle="mergeable"`, an open pull request whose stored `mergeable` is not `MERGEABLE` reads GitHub's answer instead: GitHub sends no
    event when a push clears a conflict, so the stored flag can outlive it. With `settle="files"`, a pull request whose `files` is None
    reads GitHub's listing instead: the pulls consumer can lag the pull request's first delivery. An unreadable GitHub leaves the stored value."""

    def read(repo: str, number: int, settle: str | None) -> dict[str, Any] | None:
        if store.engine is None:
            return None
        columns = (
            pull_requests.c.state,
            pull_requests.c.is_draft,
            pull_requests.c.checks,
            pull_requests.c.head,
            pull_requests.c.rollup,
            pull_requests.c.required,
            pull_requests.c.threads,
            pull_requests.c.mergeable,
            pull_requests.c.body,
            pull_requests.c.detail,
        )
        query = select(*columns).where(pull_requests.c.repo == repo, pull_requests.c.number == number)
        with store.engine.connect() as db:
            row = db.execute(query).first()
        if row is None:
            return None
        mergeable = row.mergeable
        if settle == "mergeable" and row.state == "OPEN" and mergeable != "MERGEABLE":
            mergeable = _forge_mergeable(store.reads() if store.reads else None, repo, number) or mergeable
        files = (row.detail or {}).get("files")
        if settle == "files" and files is None:
            files = _github_files(repo, number)
        return {
            "number": number,
            "state": row.state,
            "draft": row.is_draft,
            "checks": checks_verdict(row.state, row.checks, row.head, row.rollup, row.required),
            "threads": row.threads,
            "mergeable": mergeable,
            "body": row.body,
            "files": files,
        }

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


class _Spelled(dict[str, str]):
    """Each State key of a board by the status its files spell it as, and the key a status names.

    `swept` is the retired name of the done State that a status of the board also spells, where a completed task enters."""

    def __init__(self, roles: StateRoles, statuses: Iterable[str]) -> None:
        listed = list(statuses)
        super().__init__({key: status for status in listed if (key := roles.named_key(status))})
        self.key_of = roles.key_of
        self.swept = next(
            (
                alias
                for alias, key in roles.aliases.items()
                if roles.done is not None
                and key == roles.done
                and any(status.casefold() == alias.casefold() for status in listed)
            ),
            None,
        )

    @classmethod
    def verbatim(cls, status: str) -> _Spelled:
        """The spelling of one status as it is."""
        spelled = cls(StateRoles({}, {}), ())
        spelled[status] = status

        def verbatim(label: object) -> str | None:
            return str(label or "").strip() or None

        spelled.key_of = verbatim  # ty: ignore[invalid-assignment]
        return spelled


class _Shelf(NamedTuple):
    """Where a board holds its tasks: their Histories, as `view` replays them. A task's file text is drawn from its row when
    a write is judged and is written nowhere."""

    root: Path
    view: TaskView
    spelled: _Spelled
    done: str | None
    final: str | None = None

    def row(self, task: str) -> Row | None:
        """The row of `task` a verb may write: a task on the board or archived Done; an archived task not Done is off it
        until `restore` returns it."""
        row = self.view.row(task)
        return None if row is None or row["archived"] else row

    def absent(self, task: str) -> Written:
        """The refusal for a `task` a verb may not write."""
        if (row := self.view.row(task)) is not None and row["archived"]:
            return Written(False, f"{task} is archived; restore it first")
        return Written(False, f"{task} is not on the board")

    def text(self, row: Row) -> str:
        front, body = _file_of(_record_from(row, self.spelled))
        return f"---\n{_dump(front)}---{body}"

    def drawn(self, row: Row) -> tuple[dict, str]:
        """The front matter and body of `row`'s file as the board rules read it: what `text` parses back to, built with no YAML."""
        front, body = _file_of(_record_from(row, self.spelled))
        return _plain(front), body.replace("\r\n", "\n")

    def front(self, row: Row) -> dict:
        """The front matter of `row`'s file as the board rules read it."""
        return _plain(_front_of(_record_from(row, self.spelled)))

    def names(self, task: str) -> set[str]:
        """`task` and, when it is on the board, its `id` and `aliases`, casefolded: every spelling a dependency may use."""
        names = {task.casefold()}
        if (row := self.view.row(task)) is not None:
            names |= {name.casefold() for name in (str(row["id"]), *row["aliases"]) if name}
        return names

    def dependents(self, wanted: set[str]) -> list[str]:
        """Ids of the open tasks (unarchived, not Done) that list any of `wanted` as a dependency, in id order."""
        return self.view.open_dependents(self.done, wanted)

    def holders(self, field: str, value: str) -> list[str]:
        """The ids of the open tasks whose front matter `field` holds `value`; inside `_scanned`, each field's values are
        read from the board once."""
        if (scanned := _SCANNED.get()) is None:
            held = self._open_values(field)
        else:
            held = scanned[field] = scanned[field] if field in scanned else self._open_values(field)
        return [task for task, values in held if value in _strings(values)]

    def _open_values(self, field: str) -> list[tuple[str, Any]]:
        if field in CARD_COLUMNS:
            return self.view.open_values(self.done, field)
        return [
            (task, _front_of(_record_from(row, self.spelled)).get(field))
            for task, _ in self.view.open_values(self.done, "id")
            if (row := self.view.row(task)) is not None
        ]


def _stamped(shelf: _Shelf, frontmatter: dict, *, created: bool = False) -> dict:
    """`frontmatter` with `updated_date` (and `created_date` on a new task) set to now in UTC, after the model or status."""
    now = f"{datetime.now(timezone.utc):{_STAMP}}"
    stamps = {key: now for key in ("created_date", "updated_date") if created or key == "updated_date"}
    anchor = next((key for key in ("effort", "assignee") if key in frontmatter), "status")
    stamped: dict[str, Any] = {}
    for key, value in frontmatter.items():
        stamped[key] = stamps.get(key, value)
        if key == anchor:
            stamped |= {stamp: now for stamp in stamps if stamp not in frontmatter}
    return stamped


def _aliases(frontmatter: Mapping[str, Any]) -> list[str]:
    """The ids a task answers to besides its own `id`, as its `aliases` front matter lists them."""
    aliases = frontmatter.get("aliases")
    return [str(alias).strip() for alias in aliases] if isinstance(aliases, list) else []


def _plain(value: Any) -> Any:
    """`value` as a YAML dump and parse hands it back: a tuple is a list; each other value is its own."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _split_record(text: str) -> tuple[dict, str]:
    frontmatter, body = _split(text)
    return (frontmatter if isinstance(frontmatter, dict) else {}), body


#: Returned by `_land` when the task's History moved after the write was made over it.
_STALE = Written(False, "the task's History changed while it was being written")
#: How many times `_update` redoes an edit on a task that changed under it before it gives up.
_ATTEMPTS = 5
#: Returned by `_update` when the task is not the one a write was judged over (`over`): no refusal, so it is judged again.
_CHANGED = Written(False, "the task changed after it was judged", transient=True)


#: The open tasks' values of each field a verdict's rules have asked `holders` about: a rule that follows a chain asks
#: once per link, and each ask read the whole board.
_SCANNED: ContextVar[dict[str, list[tuple[str, Any]]] | None] = ContextVar("scanned", default=None)
#: The pull-request links a verdict read, by task UUID: its rules ask once per rule, and a verdict writes nothing between.
_LINKS: ContextVar[dict[str, list[tuple[str, str, int]]] | None] = ContextVar("links", default=None)


@contextmanager
def _scanned() -> Generator[None]:
    scan, links = _SCANNED.set({}), _LINKS.set({})
    try:
        yield
    finally:
        _SCANNED.reset(scan)
        _LINKS.reset(links)


def _land(
    shelf: _Shelf,
    task: str,
    before: tuple[dict, str] | None,
    head: int | None,
    frontmatter: dict,
    body: str,
    guard: Guard,
    actor: str,
    *,
    audit: bool = False,
) -> Written:
    """Append `task`'s write to its History at `head`, the one `before` (the split text of the task as it was, None: a
    new task) was drawn at, unless `guard` refuses `actor`'s write or the History moved: the refusal (`_STALE` for a
    moved History), or once it landed an ok `Written` naming the lane rules it broke. The lane the write enters runs its
    entry effects first, whoever writes. An `audit` appends nothing: it is the verdict of the rules on the write."""
    earlier = was = None
    if before is not None:
        was = _record_in(*before)
        earlier = rules.Record(before[0] | _typed(was), before[1], key_of=guard.key_of)
    frontmatter = dict(guard.entered(frontmatter, None if earlier is None else earlier.front))
    record = _record_in(_plain(frontmatter), body.replace("\r\n", "\n"))
    with _scanned():
        judged = guard.verdict(
            earlier,
            frontmatter,
            body,
            actor,
            audit=audit,
            typed=_typed(record),
        )
    write_steps.step("guard")
    if audit or not judged.ok:
        return judged
    try:
        _commit(
            task,
            record,
            actor,
            was,
            head,
            shelf.spelled.key_of(frontmatter.get("status")) != shelf.done,
        )
    except StaleVersion:
        return _STALE
    write_steps.step("land")
    return judged


def _commit(task: str, record: dict, actor: str, before: dict | None, head: int | None, rehydrates: bool) -> None:
    """Append to the History of the task `record` replaces `before` with, at `head`, the Events that write is: what it
    changed in the task, so a field the History holds beyond its rendering is never overwritten. A completed task
    written into a lane other than Done leaves the archive (`rehydrates`)."""
    appended(
        str(record["id"] or task),
        record,
        actor,
        created=before is None,
        before=before,
        rehydrates=rehydrates,
        head=head,
    )


def _update(
    shelf: _Shelf,
    task: str,
    edit: Callable[[dict, str], str],
    guard: Guard = Guard(),
    actor: str = OPERATOR,
    *,
    audit: bool = False,
    over: str = "",
) -> Written:
    """Append to the History of `task` its front matter edited in place and its body as `edit` returns it, as `actor`;
    an `audit` only judges that write (`_land`) and names the task as it stood as `version`. With `over`, a task that is
    not the one an audit named is `_CHANGED`.

    A task whose History moved between the read and the append is read and edited again, so another writer's change is
    kept; after `_ATTEMPTS` such races the edit is refused."""
    for _ in range(_ATTEMPTS):
        if (row := shelf.row(task)) is None:
            return shelf.absent(task)
        was = shelf.drawn(row)
        version = hashlib.sha256(json.dumps(was, default=str).encode()).hexdigest() if audit or over else ""
        if over and version != over:
            return _CHANGED
        frontmatter = _plain(was[0])
        body = edit(frontmatter, was[1])
        landed = _land(
            shelf, str(row["id"]), was, row["version"], _stamped(shelf, frontmatter), body, guard, actor, audit=audit
        )
        if not audit:  # an audit wrote nothing, so the row it read still stands
            shelf.view.release()  # written or found moved: the next read is the History's
        if landed.ok:
            return Written(True, f"Updated task {task}", warnings=landed.warnings, version=version if audit else "")
        if landed is not _STALE:
            return landed
    return _STALE


def _section(pattern: re.Pattern[str], body: str) -> str:
    """The text between a section's markers, trimmed; empty when the section is absent."""
    found = pattern.search(body)
    return found.group(1).strip() if found else ""


def _items(pattern: re.Pattern[str], body: str) -> list[dict[str, Any]]:
    """The checklist between a section's markers as `{n, text, checked}`, in file order."""
    found = pattern.search(body)
    return [
        {"n": int(number), "text": text, "checked": mark != " "}
        for mark, number, text in _ITEM.findall(found.group(1) if found else "")
    ]


# `^` under `re.M` and a lazy `.*?` each cost tens of milliseconds over a megabyte of comments; a literal-prefixed pattern
# filtered to line starts is linear and fast.
def _line_starts(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    return (m for m in pattern.finditer(text) if m.start() == 0 or text[m.start() - 1] == "\n")


def _comments(body: str) -> list[dict[str, str]]:
    """The task's comments as `{created, text}`, oldest first, as `_comment` and the Backlog this workspace runs write them."""
    begin = body.find(_COMMENTS_BEGIN)
    end = body.find(_COMMENTS_END, begin + len(_COMMENTS_BEGIN)) if begin >= 0 else -1
    region = body[begin + len(_COMMENTS_BEGIN) : end] if end >= 0 else ""
    heads = list(_line_starts(_COMMENT_HEAD, region))
    ends = [*(head.start() for head in heads[1:]), len(region)]
    return [
        {
            "created": head[1],
            "text": region[head.end() : end].rstrip().removesuffix("---").strip(),
            **({"author": head[2]} if head[2] else {}),
        }
        for head, end in zip(heads, ends, strict=False)
    ]


def _recorded(text: str, comments: list[dict[str, str]]) -> bool:
    """Whether the task already records `text`: merge evidence anywhere, a hold or flag only as its latest of its kind."""
    texts = [c["text"] for c in comments]
    if text.startswith(MERGE_EVIDENCE):
        return text.strip() in texts
    prefix = next((each for each in (HELD, FLAGGED) if text.startswith(each)), None)
    latest = [t for t in texts if prefix and t.startswith(prefix)]
    return bool(latest) and latest[-1] == text.strip()


def _session(notes: str, comments: list[dict[str, str]]) -> str:
    """The link of the latest `**Session Link:**` line: the newest comment that has one, else the notes', else empty.

    A local-session line names its session UUID, not the word `local` that opens it.
    """
    texts = [notes, *(comment["text"] for comment in comments)]
    links = [m[1] or m[2] for text in texts for m in _line_starts(_SESSION_LINK, text)]
    return links[-1] if links else ""


def _live_criteria(record: dict[str, Any], lane: str, done: str | None, waiting: str | None) -> list[dict[str, Any]]:
    """The record's Start Criteria still in force in `lane`: none once Done, and no wait outside Waiting."""
    if lane == done:
        return []
    if waiting is None or lane == waiting:
        return record["start_criteria"]
    return [each for each in record["start_criteria"] if each["kind"] not in criteria.WAITS]


def _record_of(text: str) -> dict[str, Any]:
    """The record of the task file `text`, keyed by the fields the task view draws and edits."""
    return _record_in(*_split(text))


def _record_in(frontmatter: dict, body: str) -> dict[str, Any]:
    description = _description(body)
    notes, comments = _section(_NOTES, body), _comments(body)
    assigned = assigned_fields(frontmatter)
    return {
        "id": str(frontmatter.get("id") or ""),
        "uuid": str(frontmatter.get("uuid") or ""),
        "title": str(frontmatter.get("title") or ""),
        "type": str(frontmatter.get("type") or ""),
        "status": str(frontmatter.get("status") or ""),
        "priority": str(frontmatter.get("priority") or ""),
        "impact": str(frontmatter.get("impact") or ""),
        "urgency": str(frontmatter.get("urgency") or ""),
        "tier": derived_tier(frontmatter.get("tier"), str(frontmatter.get("type") or ""), frontmatter.get("kind")),
        **{field: frontmatter.get(field) for field in ALLOWED},
        **assigned,
        "labels": list(_strings(frontmatter.get("labels"))),
        "milestone": str(frontmatter.get("milestone") or ""),
        "source": str(frontmatter.get("source") or ""),
        "follows": str(frontmatter.get("follows") or ""),
        "adrNeeded": str(frontmatter.get("adr_needed") or ""),
        "duplicateSearch": str(frontmatter.get("duplicate_search") or ""),
        "duplicateResolution": str(frontmatter.get("duplicate_resolution") or ""),
        "dependencies": list(_strings(frontmatter.get("dependencies"))),
        "dependencyNeeds": list(_strings(frontmatter.get("dependency_needs"))),
        "dependencyKinds": dict(frontmatter.get("dependency_kinds") or {}),
        "actorMemory": dict(frontmatter.get("actor_memory") or {}),
        "frozen": dict(frontmatter.get("frozen") or {}),
        "references": list(_strings(frontmatter.get("references"))),
        "documentation": list(_strings(frontmatter.get("documentation"))),
        "modifiedFiles": list(_strings(frontmatter.get("modified_files"))),
        "description": description,
        "startCriteria": list(frontmatter.get("start_criteria") or []),
        "start_criteria": criteria.authored(frontmatter.get("start_criteria") or []),
        "plan": _section(_PLAN, body),
        "notes": notes,
        "finalSummary": _section(_FINAL_SUMMARY, body),
        "needsAttention": _section(_NEEDS_ATTENTION, body),
        "ask": frontmatter.get("ask") or None,
        "comments": comments,
        "assignee": assignee_of(frontmatter),
        "session": assignee_of(frontmatter) or _session(notes, comments),
        "createdBy": str(frontmatter.get("created_by") or ""),
        "aliases": _aliases(frontmatter),
        "acceptanceCriteria": _items(_CRITERIA, body),
        "definitionOfDone": _items(_DONE, body),
    }


#: The sections an edit rewrites as text: the field's name, the markers' name and the heading a new section gets.
_TEXT_SECTIONS = {
    "description": ("DESCRIPTION", "Description"),
    "plan": ("PLAN", "Implementation Plan"),
    "notes": ("NOTES", "Implementation Notes"),
    "finalSummary": ("FINAL_SUMMARY", "Final Summary"),
    "needsAttention": ("NEEDS_ATTENTION", "Needs attention"),
}
#: The checklists an edit rewrites: the field's name, the markers' name, the heading a new section gets and its pattern.
_CHECKLISTS = {
    "acceptanceCriteria": ("AC", "Acceptance Criteria", _CRITERIA),
    "definitionOfDone": ("DOD", "Definition of Done", _DONE),
}
#: The creation bookkeeping a detail names in camelCase and the task file keeps under a snake_case front matter key.
_FRONT_KEYS = {
    "adrNeeded": "adr_needed",
    "duplicateSearch": "duplicate_search",
    "duplicateResolution": "duplicate_resolution",
    "follows": "follows",
}
_SCALARS = {
    "title": "title",
    "assignee": "assignee",
    "type": "type",
    "priority": "priority",
    "impact": "impact",
    "urgency": "urgency",
    "tier": "tier",
    "milestone": "milestone",
    "source": "source",
    **_FRONT_KEYS,
}
_LISTS = {
    "labels": "labels",
    "dependencies": "dependencies",
    "dependencyNeeds": "dependency_needs",
    "references": "references",
    "documentation": "documentation",
    "modifiedFiles": "modified_files",
}
#: The lists whose key a task file leaves out while it holds nothing.
_OPTIONAL_LISTS = {"references", "documentation", "modified_files", "dependency_needs"}
#: The front matter mappings, by the field a writer writes each under.
_MARKS = {"actorMemory": "actor_memory", "dependencyKinds": "dependency_kinds"}


def _text(field: str, value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    return value.strip()


def _texts(field: str, value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{field} must be a list of text")
    return value


def _marked(body: str, marker: str, heading: str, inner: str, *, after: str = "") -> str:
    """`body` with the section between `marker`'s comments holding `inner`, which a body without the section gets appended."""
    section = re.compile(rf"(<!-- {marker}:BEGIN -->).*?(<!-- {marker}:END -->)", re.DOTALL)
    if section.search(body):
        return section.sub(lambda found: f"{found[1]}{inner}{found[2]}", body, count=1)
    return body.rstrip("\n") + f"\n\n## {heading}\n{after}<!-- {marker}:BEGIN -->{inner}<!-- {marker}:END -->\n"


def _set_text(body: str, field: str, value: Any) -> str:
    name, heading = _TEXT_SECTIONS[field]
    text = _text(field, value)
    if field == "needsAttention" and not text:  # a heading over empty markers still reads as a section
        return (
            re.sub(
                rf"\n*^## {heading}[ \t]*\n\s*<!-- SECTION:{name}:BEGIN -->.*?<!-- SECTION:{name}:END -->[ \t]*\n?",
                "\n",
                body,
                flags=re.MULTILINE | re.DOTALL,
            ).rstrip("\n")
            + "\n"
        )
    if field == "description" and not re.search(r"<!-- SECTION:DESCRIPTION:BEGIN -->", body):
        if headed := _HEADED_DESCRIPTION.search(body):  # a description under its heading, with no markers
            marked = f"\n<!-- SECTION:DESCRIPTION:BEGIN -->\n{text}\n<!-- SECTION:DESCRIPTION:END -->\n\n"
            return body[: headed.start(1)] + marked + body[headed.end(1) :]
    return _marked(body, f"SECTION:{name}", heading, f"\n{text}\n", after="\n")


def _set_items(task: str, body: str, field: str, value: Any) -> str:
    """`body` with the checklist `field` set to `value`: an item with a number keeps it and one without takes the next
    after the highest number given, so a list given without numbers is numbered from 1."""
    marker, heading, pattern = _CHECKLISTS[field]
    if not isinstance(value, list) or not all(
        isinstance(item, dict)
        and isinstance(item.get("text"), str)
        and item["text"].strip()
        and isinstance(item.get("checked"), bool)
        for item in value
    ):
        raise ValueError(f"{field} must be a list of items, each with text and checked")
    known = {item["n"] for item in _items(pattern, body)}
    if unknown := [item["n"] for item in value if "n" in item and item["n"] not in known]:
        raise ValueError(f"{task} has no {heading} item #{unknown[0]}")
    following = max((item["n"] for item in value if "n" in item), default=0)
    lines = []
    for item in value:
        if "n" not in item:
            following += 1
        lines.append(f"- [{'x' if item['checked'] else ' '}] #{item.get('n', following)} {item['text'].strip()}\n")
    return _marked(body, marker, heading, "\n" + "".join(lines), after="")


def _comment(body: str, text: str, actor: str = OPERATOR) -> str:
    """`body` with `text` appended to its comments by `actor`, as the Backlog this workspace runs writes one."""
    return _appended_comments(body, [(text, actor, "")])


def _appended_comments(body: str, written: Sequence[tuple[str, str, str]]) -> str:
    """`body` with each `(text, actor, created)` appended to its comments in order, the body searched once for all of
    them; a comment with no `created` stamp gets now."""
    now = f"{datetime.now():%Y-%m-%d %H:%M}"
    entry = "".join(
        f"created: {created or now}\nauthor: {actor}\n---\n{text.strip()}\n---\n\n" for text, actor, created in written
    )
    if (end := body.find(_COMMENTS_END)) >= 0:  # a regex with a blank prefix scans a long body position by position
        start = len(body[:end].rstrip(" \t"))
        return body[:start] + entry + body[start:]
    return body.rstrip("\n") + f"\n\n## Comments\n\n<!-- COMMENTS:BEGIN -->\n{entry}<!-- COMMENTS:END -->\n"


def _storing(frontmatter: Mapping[str, Any], changes: Mapping[str, Any]) -> Mapping[str, Any]:
    """`changes` with what they store beside their own fields: an `ask`'s paragraph as the `## Needs attention` section,
    and the Start Criteria, their own and the ask's `operator_answer` one."""
    if "ask" in changes:
        changes = dict[str, Any](changes, needsAttention=_asked(_checked_ask(changes["ask"])))
    ask: OperatorAsk | None = changes.get("ask") or None
    if not ask and "startCriteria" not in changes:
        return changes
    held = frontmatter.get("start_criteria") or []
    return {**changes, "startCriteria": criteria.written(held, changes.get("startCriteria"), ask)}


def _append_notes(body: str, text: str) -> str:
    """`body` with `text` on a new line at the end of its notes, which a body without notes gets as its first."""
    if _NOTES_END.search(body):
        return _NOTES_END.sub(lambda end: f"\n{text}{end.group()}", body, count=1)
    return body.rstrip("\n") + "\n" + _NOTES_SECTION.format(text)


def _tier(text: str) -> str:
    """`text` as the override a task stores (blank stays blank, which clears it), or raise."""
    tier = text.strip().lower()
    if tier not in ("", OVERRIDE):
        raise ValueError(f"tier must be {OVERRIDE} or blank, not {text!r}")
    return tier


def _dump(frontmatter: Mapping[str, Any]) -> str:
    """`frontmatter` as the YAML a task file holds, in its keys' order, by libyaml when it is built: a third of the time."""
    return yaml.dump(
        frontmatter, Dumper=getattr(yaml, "CSafeDumper", yaml.SafeDumper), sort_keys=False, allow_unicode=True
    )


def _pushbacks(frontmatter: Mapping[str, Any]) -> int:
    return sum(each["kind"] == criteria.PUSHBACK for each in frontmatter.get("start_criteria") or [])


@cache
def _start_criteria() -> Any:
    """The validator of a task's start criteria, built once: building it costs milliseconds a write cannot spare."""
    from pydantic import TypeAdapter  # noqa: PLC0415 -- loading a native board loads no pydantic

    from starpulse.contracts.task_events import StartCriteria  # noqa: PLC0415

    return TypeAdapter(StartCriteria)


def _set_front(frontmatter: dict, field: str, value: Any, spelled: Mapping[str, str]) -> bool:
    """Set `field` in `frontmatter` and say so, or say it is no front matter field, leaving `frontmatter` as it was."""
    if field in _SCALARS:
        key = _SCALARS[field]
        text = _text(field, value)
        if not text and field == "title":
            raise ValueError("title cannot be empty")
        if field == "tier":
            text = _tier(text)
        frontmatter[key] = text
        if not text:
            del frontmatter[key]
    elif field in ALLOWED:
        if value in (None, ""):
            frontmatter.pop(field, None)
        elif value in ALLOWED[field]:
            frontmatter[field] = value
        else:
            raise ValueError(f"{field} must be one of {', '.join(map(str, ALLOWED[field]))}, not {value!r}")
    elif field == "status":
        if (spelled.key_of(_text(field, value)) or "") not in spelled:
            raise ValueError(f"{value!r} is not a status of this board: {', '.join(spelled.values())}")
        frontmatter["status"] = spelled[spelled.key_of(_text(field, value)) or ""]
    elif field in _MARKS:
        if not isinstance(value, dict):
            raise ValueError(f"{field} must be a mapping")
        frontmatter[_MARKS[field]] = value
        if not value:
            del frontmatter[_MARKS[field]]
    elif field == "ask":
        if value:
            frontmatter["ask"] = _checked_ask(value)
        else:
            frontmatter.pop("ask", None)
    elif field == "startCriteria":
        frontmatter["start_criteria"] = _start_criteria().validate_python(value)
        if not value:
            del frontmatter["start_criteria"]
    elif field == "frozen":
        if not isinstance(value, dict):
            raise ValueError(f"{field} must be a mapping")
        frozen = {key: str(value.get(key) or "") for key in ("by", "at", "reason")} if value else {}
        frontmatter["frozen"] = frozen
        if not frozen:
            del frontmatter["frozen"]
    elif field in _LISTS:
        _texts(field, value)
        key = _LISTS[field]
        items = [item.strip() for item in value if item.strip()]
        frontmatter[key] = list(dict.fromkeys(items)) if key == "references" else items  # a task cites a reference once
        if not frontmatter[key] and key in _OPTIONAL_LISTS:
            del frontmatter[key]
    else:
        return False
    return True


def _set_body(task: str, body: str, field: str, value: Any) -> str:
    """`body` with the section or checklist `field` set to `value`; `appendNotes` adds to the notes instead."""
    if field == "appendNotes":
        if not _text(field, value):
            raise ValueError("appendNotes cannot be empty")
        return _append_notes(body, value.strip())
    if field in _TEXT_SECTIONS:
        return _set_text(body, field, value)
    if field in _CHECKLISTS:
        return _set_items(task, body, field, value)
    raise ValueError(f"{field} is not an editable field")


def _apply(task: str, frontmatter: dict, body: str, changes: Mapping[str, Any], spelled: Mapping[str, str]) -> str:
    """Set each field of `changes` in `frontmatter` or `body`, returning the body; a field it cannot set raises ValueError."""
    for field, value in changes.items():
        if not _set_front(frontmatter, field, value, spelled):
            body = _set_body(task, body, field, value)
    return body


def _checked_ask(value: Any) -> Any:
    """`value` as an `OperatorAsk` when it is one, else a ValueError the edit refuses; a falsy one means no ask and stays."""
    from starpulse.contracts.operator_ask import ASK  # noqa: PLC0415 -- loading a native board loads no pydantic

    return ASK.validate_python(value) if value else value


def _asked(ask: Any) -> str:
    """The paragraph `ask` renders as, empty for none."""
    from starpulse.contracts.operator_ask import render  # noqa: PLC0415 -- loading a native board loads no pydantic

    return render(ask) if ask else ""


def _unasked(reason: str) -> Mapping[str, Any]:
    from starpulse.contracts.operator_ask import unasked  # noqa: PLC0415 -- loading a native board loads no pydantic

    return unasked(reason)


def _record_from(row: Mapping[str, Any], spelled: Mapping[str, str]) -> dict[str, Any]:
    """The record `_record_of` draws from a task's file, drawn from its History's replayed `row`: a status is spelled as the
    board spells it, and a comment as the Backlog this workspace runs stamps it."""
    comments = [
        {
            "created": item.get("created")
            or (f"{item['at'].astimezone():%Y-%m-%d %H:%M}" if item["at"].timestamp() else ""),
            "text": item["text"],
            **({"author": item["actor"]} if item.get("actor") else {}),
        }
        for item in row["comments"]
    ]
    items = {
        kind: [{key: item[key] for key in ("n", "text", "checked")} for item in row["criteria"] if item["kind"] == kind]
        for kind in ("ac", "dod")
    }
    return {
        "id": row["id"],
        "title": row["title"],
        "type": row["type"],
        "status": spelled.get(row["state_key"] or "", row["state"]),
        "priority": row["priority"] or "",
        "impact": row["impact"] or "",
        "urgency": row["urgency"] or "",
        "tier": derived_tier(row["tier"], row["type"], row.get("kind")),
        **{field: row.get(field) for field in ALLOWED},
        "labels": list(row["labels"]),
        "milestone": row["milestone"],
        "source": row["source"] or "",
        "follows": row["follows"] or "",
        "adrNeeded": row["adr_needed"],
        "duplicateSearch": row["duplicate_search"],
        "duplicateResolution": row["duplicate_resolution"],
        "dependencies": list(row["dependencies"]),
        "dependencyNeeds": list(row["dependency_needs"]),
        "dependencyKinds": dict(row["dependency_kinds"]),
        "actorMemory": dict(row["actor_memory"]),
        "frozen": dict(row["frozen"] or {}),
        "references": list(row["references"]),
        "documentation": upcast(row["documentation"]),
        "modifiedFiles": list(row["modified_files"]),
        "description": row["description"],
        "startCriteria": [dict(each) for each in row["start_criteria"]],
        "start_criteria": criteria.authored(row["start_criteria"]),
        "plan": row["plan"],
        "notes": row["notes"],
        "finalSummary": row["final_summary"],
        "needsAttention": _asked(row["ask"]),
        "ask": row["ask"],
        "comments": comments,
        "assignee": row["assignee"],
        "session": row["assignee"] or _session(row["notes"], comments),
        "createdBy": row["created_by"] or "",
        "aliases": list(row["aliases"]),
        "uuid": row["uuid"],
        "acceptanceCriteria": items["ac"],
        "definitionOfDone": items["dod"],
    }


def _typed(record: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of `record` the lane rules judge beyond its front matter: its description, plan, notes, ask text, criteria (all,
    checked and unchecked) and comments as the record holds them, never as a file renders them."""
    items = record.get("acceptanceCriteria") or []
    return {
        "description": record.get("description") or "",
        "plan": record.get("plan") or "",
        "notes": record.get("notes") or "",
        "needs_attention": record.get("needsAttention") or "",
        "acceptance_criteria": [item["text"] for item in items],
        "checked_criteria": [item["text"] for item in items if item["checked"]],
        "unchecked_criteria": [item["text"] for item in items if not item["checked"]],
        "comments": [item["text"] for item in record.get("comments") or []],
    }


def _front_of(record: Mapping[str, Any]) -> dict:
    """The front matter a task file would hold for `record`."""
    frontmatter: dict[str, Any] = {"id": record["id"]}
    if record.get("uuid"):
        frontmatter["uuid"] = record["uuid"]
    spelled = _Spelled.verbatim(record["status"])
    for field in (*_SCALARS, *ALLOWED, "status", *_MARKS, "frozen", "startCriteria", "ask", *_LISTS):
        if record.get(field) and (
            field != "tier" or record[field] == OVERRIDE
        ):  # any other tier is derived, not stored
            _set_front(frontmatter, field, record[field], spelled)
    frontmatter |= {
        key: record[field] for key, field in (("created_by", "createdBy"), ("aliases", "aliases")) if record.get(field)
    }
    return frontmatter


def _file_of(record: Mapping[str, Any]) -> tuple[dict, str]:
    """The front matter and body a task file would hold for `record`, as the board rules read a file."""
    frontmatter = _front_of(record)
    body = ""
    for field in _TEXT_SECTIONS:
        if record.get(field):
            body = _set_text(body, field, record[field])
    for field, (marker, heading, _) in _CHECKLISTS.items():
        if record.get(field):
            lines = "".join(
                f"- [{'x' if item['checked'] else ' '}] #{item['n']} {item['text']}\n" for item in record[field]
            )
            body = _marked(body, marker, heading, "\n" + lines)
    if record["comments"]:
        body = _appended_comments(
            body,
            [(item["text"], item.get("author") or OPERATOR, item.get("created") or "") for item in record["comments"]],
        )
    return frontmatter, body


_Linker = Callable[[Mapping[str, Any]], Mapping[str, Any]]


def _unlinked(changes: Mapping[str, Any]) -> Mapping[str, Any]:
    return changes


def _doc_linker() -> _Linker:
    """`changes` with its `documentation` list as `native_docs.linked` stores it; an entry that names a doc, which its
    owner holds, or is a JSON object or array (a command's reply), raises ValueError."""

    def link(changes: Mapping[str, Any]) -> Mapping[str, Any]:
        listed = changes.get("documentation")
        if not isinstance(listed, list) or not all(isinstance(item, str) for item in listed):
            return changes  # `_set_front` refuses a value that is not a list of text
        return {**changes, "documentation": native_docs.linked("documentation", listed)}

    return link


def _unstarted(roles: StateRoles) -> frozenset[str]:
    """The lanes where work has not begun: where a task starts, is ready or waits on dependencies."""
    return frozenset(lane for lane in (roles.initial, roles.ready, roles.waiting) if lane)


def _editor(
    shelf: _Shelf,
    guard: Guard = Guard(),
    link: _Linker = _unlinked,
    attention: str | None = None,
    unstarted: frozenset[str] = frozenset(),
    audit: bool = False,
    review: str | None = None,
) -> Callable[..., Written]:
    """A board writer that applies every change to a task in one History append, or refuses the whole edit. With `audit` it
    writes nothing and answers, for the task actor, what the board's rules say of the edit (`NativeBoard.judge`).

    `changes` holds the new value of each field `read` names except `comments`, which `comment` appends to: one text, or a
    list appended in order, each blank one skipped; `appendNotes` is one more, text added to the end of the notes. An
    empty priority, milestone, profile or type and an empty references, documentation or modified-files list removes its
    key, a status is spelled as its lane is, a checklist item without a number is new, and `link` reads a doc id in the
    documentation list as its file. A move to the `attention` lane with comment text and no `ask` stores an ask holding
    that text. The `## Needs attention` section, the reason the lane's guard reads, is the stored ask's paragraph. `answer` is no field: the operator's answer meets
    the stored question's `operator_answer` criterion. `planReason` is no field either: a plan rewritten on a task
    outside the `unstarted` lanes needs one, and the History records it. A completed task edited into a lane other than `done`
    leaves the archive.
    """
    spelled = shelf.spelled
    key_of = spelled.key_of

    def edit(
        task: str, changes: Mapping[str, Any], comment: str | Sequence[str], /, actor: str = OPERATOR, over: str = ""
    ) -> Written:
        texts = [comment] if isinstance(comment, str) else comment
        status = str(changes.get("status") or "")
        reason = "\n".join(text.strip() for text in texts if text.strip())
        if attention and reason and key_of(status) == attention and "ask" not in changes:
            changes = {**changes, "ask": _unasked(reason)}

        plan_reason = str(changes.get("planReason") or "").strip()
        answer = changes.get("answer")
        withdraws = bool(changes.get(criteria.WITHDRAW_ASK))
        changes = {
            field: value
            for field, value in changes.items()
            if field not in ("planReason", "answer", criteria.WITHDRAW_ASK)
        }

        def apply(frontmatter: dict, body: str) -> str:
            if "plan" in changes and not plan_reason:
                started = key_of(frontmatter.get("status")) or ""
                if revises_plan(started, _section(_PLAN, body), str(changes["plan"] or "").strip(), unstarted):
                    raise ValueError("the plan needs a reason once work has started: pass --reason")
            gated = {item["id"] for item in criteria.waits(frontmatter.get("start_criteria") or [])}
            now, target = key_of(frontmatter.get("status")), (key_of(status) or status) if status else ""
            held = guard.has_waiting(now) and target in {"", guard.waiting}
            leaving = guard.has_waiting(now) and target not in {"", guard.waiting, attention or ""}
            held_asks = criteria.asks(frontmatter.get("start_criteria") or [])
            waited = set(_strings(frontmatter.get("dependencies")))
            listed, declared = _items(_CRITERIA, body), _pushbacks(frontmatter)
            body = _apply(task, frontmatter, body, link(_storing(frontmatter, changes)), spelled)
            if now == review and actor != OPERATOR and not actor.startswith("starpulse/"):
                known = {item["text"] for item in listed}  # by text: a removal beside an addition counts as added
                added = [item for item in _items(_CRITERIA, body) if item["text"] not in known]
                if len(added) > _pushbacks(frontmatter) - declared:
                    raise ValueError(
                        "a criterion added to a Review task is a pushback: declare each in startCriteria as "
                        '{"id", "kind": "pushback", "subject": <what resolves it>, "needsCommit": <bool>}'
                    )
            if "dependencies" in changes and "dependencyKinds" not in changes:
                _unmark(frontmatter, waited - set(_strings(frontmatter.get("dependencies"))))
            if (
                leaving and "ask" not in changes
            ):  # a wait on a task ends with its question moot: the holder reads the recorded answer
                frontmatter.pop("ask", None)
            # An edit may re-gate a Waiting task onto other subjects or onto tasks, never leave it with no gate, except
            # the operator's answer, which releases the task.
            answered = answer is not None
            ungated = not criteria.waits(frontmatter.get("start_criteria") or []) and not _strings(
                frontmatter.get("dependencies")
            )
            if held and "startCriteria" in changes and gated and ungated and not answered:
                raise ValueError(f"a Waiting task keeps its Start Criteria; the edit drops {', '.join(sorted(gated))}")
            # A follow-up ask replaced the paragraph this edit's answer answers, so the new one stays unmet.
            if answer is not None and criteria.asks(frontmatter.get("start_criteria") or []) == held_asks:
                criteria.meet_answer(frontmatter.get("start_criteria") or [], answer)
            if withdraws and not (kept := criteria.withdrawn(frontmatter.get("start_criteria") or [])):
                frontmatter.pop("start_criteria", None)
            elif withdraws:
                frontmatter["start_criteria"] = kept
            for text in texts:
                if len(text) > COMMENT_CAP:
                    raise ValueError(
                        f"a comment holds at most {COMMENT_CAP} characters: write the detail to a file and link its path in the comment"
                    )
                recorded = text.startswith((MERGE_EVIDENCE, HELD, FLAGGED)) and _recorded(text, _comments(body))
                body = _comment(body, text, actor) if text.strip() and not recorded else body
            return body

        # A comment changes no field a rule judges, and the comment that names a refusal must land;
        # an archive request is judged, as the archive it asks for is.
        asked = (request := lane_request()) is not None and request.kind == "archive"
        judged = guard if changes or asked else replace(guard, rules=())
        if audit:
            judged, actor = replace(judged, types=()), TASK_ACTOR
        try:
            written = _update(shelf, task, apply, judged, actor, audit=audit, over=over)
        except ValueError as refusal:  # raised before the History is appended to, so a refusal writes nothing
            return Written(False, f"{task}: {refusal}")
        if audit:
            return written
        return _moved(written, spelled.get(key_of(status) or "", status)) if status else written

    return edit


def _commenter(shelf: _Shelf, history: TaskHistory) -> Callable[[str, str, str], Written | None]:
    """A board writer that adds one comment to a task's row, reading none of the task. None, for the edit to judge and
    write, when the comment is more than text to store: one over the cap, a record the edit dedupes, an actor the task's
    file form cannot name, or a task the board may not write."""

    def takes(row: Mapping[str, Any]) -> bool:
        return not row["archived"]  # an archived Done task keeps Done, so it still takes a comment

    def comment(task: str, text: str, actor: str = OPERATOR) -> Written | None:
        if len(text) > COMMENT_CAP or text.startswith((MERGE_EVIDENCE, HELD, FLAGGED)):
            return None
        # as the edit stores it: the text the task's file form would read back, none for an actor that form cannot name
        stored = [item["text"] for item in _comments(_comment("", text.replace("\r\n", "\n"), actor))]
        return history.commented(task, stored, actor, takes) if stored else None

    return comment


def _unmark(frontmatter: dict, dropped: set[str]) -> None:
    """A dependency an edit drops loses its kind; an archive's unlink leaves it, so the history keeps the park."""
    marks = frontmatter.get("dependency_kinds") or {}
    if kept := {name: mark for name, mark in marks.items() if name not in dropped}:
        frontmatter["dependency_kinds"] = kept
    else:
        frontmatter.pop("dependency_kinds", None)


def _unlinker(task: str, names: set[str], reason: str, actor: str) -> Callable[[dict, str], str]:
    """An edit that drops `task` from a task's dependencies and says why. It moves no lane: the task actor derives the
    edited task again and releases a Waiting one left with nothing to wait on, to In Progress when it was started."""
    note = f"{DEPENDENCY_REMOVED} {task}: archived" + (f" ({reason.strip()})" if reason.strip() else "")

    def edit(frontmatter: dict, body: str) -> str:
        frontmatter["dependencies"] = [
            name for name in _strings(frontmatter.get("dependencies")) if name.casefold() not in names
        ]
        if needs := [
            need
            for need in _strings(frontmatter.get("dependency_needs"))
            if need.partition("#")[0].casefold() not in names
        ]:
            frontmatter["dependency_needs"] = needs
        else:
            frontmatter.pop("dependency_needs", None)
        return _comment(body, note, actor)

    return edit


def _archiver(shelf: _Shelf, guard: Guard = Guard()) -> Callable[..., Written]:
    """A board writer that archives a task's History, from any lane, after recording a non-blank reason as a comment.

    An archived task never reaches Done, so each open task that depends on it has that dependency removed first, with
    a comment saying why; the task actor releases a Waiting one left with no dependency."""

    def archive(task: str, reason: str, /, actor: str = OPERATOR) -> Written:
        if (row := shelf.row(task)) is None:
            return shelf.absent(task)
        if row["archived"]:
            return Written(False, f"{task} is already archived")
        front = shelf.front(row)
        if refusal := guard.frozen_refusal(rules.Record(front, ""), front | {"status": shelf.final}, actor):
            return Written(False, refusal)
        noted = Written(True, "")
        if reason.strip() or actor != TASK_ACTOR:  # judged as its comment would be; the task actor meets no rule
            comment = f"{ARCHIVED_PREFIX} {reason.strip()}"
            leaving = replace(
                guard, rules=tuple(rule for rule in guard.rules if not rule.staying)
            )  # it leaves its lane
            noted = _update(shelf, task, lambda _, body: _comment(body, comment, actor), leaving, actor, audit=True)
        if not noted.ok:
            return noted
        names = shelf.names(task)
        dependents = shelf.dependents(names)
        # The dependent's lane gate may judge it ungated once this archive unlinks it; the task actor releases it.
        ungated = replace(guard, rules=())
        for dependent in dependents:
            if not (unlinked := _update(shelf, dependent, _unlinker(task, names, reason, actor), ungated, actor)).ok:
                return unlinked
        shelf.view.release()  # the head the append is judged against is the History's now, after the comment's audit
        held = shelf.view.row(task)
        appended(
            str(row["id"]),
            None,
            actor,
            note=reason.strip(),
            head=None if held is None else held["version"],
            lane=shelf.final or "",
        )
        unlinked = f"; removed it from the dependencies of {', '.join(dependents)}" if dependents else ""
        return _moved(Written(True, f"Archived task {task}{unlinked}"), shelf.final or "")

    return archive


class _Store:
    """The history store the board reads once `start` binds it: its pull requests and links. A board that has not started
    has none."""

    def __init__(self) -> None:
        self.engine: Engine | None = None
        self.reads: Callable[[], PullReads] | None = (
            None  # built on the first settle that asks, so a worker imports no forge code before
        )


def _retirer(shelf: _Shelf, roles: StateRoles) -> Callable[..., Written]:
    """A board writer that settles a finished task: a Done task is archived, keeping Done, and an archived one is left as it is.

    An open task is refused. The task's rows stay where they are, so a retire moves no text."""

    def retire(task: str, /) -> Written:
        if (row := shelf.view.row(task)) is None:
            return Written(False, f"{task} is not on the board")
        if row["archived_at"] is None:
            if not roles.has("done", row["state_key"]):
                return Written(False, f"{task} is {row['state'] or 'without a status'}, neither Done nor archived")
            appended(str(row["id"]), None, OPERATOR, head=row["version"])
        return Written(True, f"Retired task {task}")

    return retire


def _restorer(shelf: _Shelf, migrations: Mapping[str, str], guard: Guard) -> Callable[..., Written]:
    """A board writer that returns an archived task to the board, in the State it was archived in.

    When the active definition lacks that State, the task lands in the State its `migrations` entry names, and a State
    with no entry refuses the restore. A task on the board, or archived Done, which the board keeps readable, is refused."""

    def landing(held: str) -> str | None:
        key = shelf.spelled.key_of(held)
        return (
            shelf.spelled[key]
            if key in shelf.spelled
            else shelf.spelled.get(migrations.get(key or status_key(held), ""))
        )

    def lacked(task: str, held: str) -> Written:
        return Written(
            False, f"{task} was archived in {held}, which the active definition lacks and no migrations entry names"
        )

    def enter(key: str, text: str, held: str, lane: str, head: int | None) -> Written:
        """`text` back on the board in `lane`: a lane other than the one it was held in is entered through the guard."""
        if lane == held:
            appended(key, _record_of(text) | {"status": lane}, OPERATOR, rehydrates=True, head=head)
            return Written(True, "")
        was = _split_record(text)
        return _land(shelf, key, was, head, _stamped(shelf, was[0] | {"status": lane}), was[1], guard, OPERATOR)

    def restore(task: str, /) -> Written:
        if (row := shelf.view.row(task)) is None:
            return Written(False, f"{task} has no History")
        if not row["archived"]:
            return Written(False, f"{task} is already on the board")
        # a Board with no final State leaves an archived task in its lane; one that draws it moved the task there
        stayed = row["state_key"] != shelf.final and row["state_key"] in shelf.spelled
        held = str(row["state" if stayed else "previous"] or "")
        if (lane := landing(held)) is None:
            return lacked(task, held)
        landed = enter(str(row["id"]), shelf.text(row), held, lane, row["version"])
        return Written(True, f"Restored task {task}", warnings=landed.warnings) if landed.ok else landed

    return restore


def _moved(written: Written, lane: str) -> Written:
    """`written` once it landed, with the `lane` it put the task in and the moment, for the server to record with the
    request's actor; a refused write moved nothing."""
    return written._replace(lane=lane, at=time.time()) if written.ok else written


def _writer(shelf: _Shelf, roles: StateRoles, guard: Guard = Guard()) -> Callable[[str, str, str], Written]:
    """A board writer that sets a task's status. A lane's status is the board's own spelling of it.
    A move to `archived` is an archive, so `restore` finds it; a move out of Done returns a completed task to the board.
    """
    spelled = shelf.spelled
    archive = _archiver(shelf, guard)

    def write(task: str, status: str, actor: str) -> Written:
        key = spelled.key_of(status) or ""
        if roles.has("final", key):
            return archive(task, "", actor)

        def edit(frontmatter: dict, body: str) -> str:
            frontmatter["status"] = spelled.get(key, status)
            return body

        return _moved(_update(shelf, task, edit, guard, actor), spelled.get(key, status))

    return write


class _Unheld(Exception):
    """The task file no longer holds the State a write judged."""


def _reopener(shelf: _Shelf, roles: StateRoles, guard: Guard = Guard()) -> Callable[..., Written]:
    """A board writer that returns a Done task to the working State, or to Ready when `ready`, in one write, `reason`
    as the comment the Board machine's REOPEN requires, and a completed task off the archive; a task that is not
    Done is refused untouched."""
    working = shelf.spelled.get(roles.working or "", "")
    ready_lane = shelf.spelled.get(roles.ready or "", "")

    def reopen(task: str, reason: str, /, actor: str = TASK_ACTOR, ready: bool = False) -> Written:
        landing = ready_lane if ready else working

        def edit(frontmatter: dict, body: str) -> str:
            held = str(frontmatter.get("status") or "")
            if not roles.has("done", shelf.spelled.key_of(held)):
                raise _Unheld(f"{task} is {held or 'without a status'}, not Done")
            frontmatter["status"] = landing
            return _comment(body, f"Reopened from Done: {reason.strip()}", actor)

        try:
            written = _update(shelf, task, edit, guard, actor)
        except _Unheld as unheld:
            return Written(False, str(unheld))
        return _moved(written, landing)

    return reopen


def _keeps(kept: re.Pattern[str], frontmatter: dict) -> bool:
    return any(kept.fullmatch(label) for label in _strings(frontmatter.get("labels")))


def _completer(shelf: _Shelf, roles: StateRoles, keep: object = None, guard: Guard = Guard()) -> Callable[..., Written]:
    """A board writer that archives a Done task's History, where the reader and the projection still find it.

    The move enters the `completed` lane where the board has one; a board without it keeps the task in Done. A task
    with a label that fully matches the regex `keep` stays on the board, Done and writable."""
    kept = re.compile(str(keep)) if keep else None
    swept = shelf.spelled.swept

    def complete(task: str, /) -> Written:
        if (row := shelf.view.row(task)) is None or row["archived"]:
            return shelf.absent(task)
        if row["archived_at"] is not None:
            return Written(False, f"{task} is already completed")
        frontmatter = shelf.front(row)
        status = str(frontmatter.get("status") or "")
        if not roles.has("done", shelf.spelled.key_of(status)):
            return Written(False, f"{task} is {status or 'without a status'}, not Done")
        if swept and (
            refusal := guard.frozen_refusal(rules.Record(frontmatter, ""), frontmatter | {"status": swept}, OPERATOR)
        ):
            return Written(False, refusal)
        if kept is not None and _keeps(kept, frontmatter):
            return Written(False, f"{task} carries a label that keeps it on the board")
        appended(str(row["id"]), None, OPERATOR, head=row["version"])
        written = Written(True, f"Completed task {task}")
        return written if swept is None else _moved(written, swept)

    return complete


def _next_id(view: TaskView, prefix: str) -> str:
    """`<prefix>-N` with N the prefix's next number, one no task, archived or pruned, ever held."""
    return f"{prefix}-{view.allocate(prefix)}"


#: The details `_new_task` writes itself; any other detail is set as `edit` sets that field.
_NEW_TASK_DETAILS = {
    "labels",
    "milestone",
    "dependencies",
    "priority",
    "impact",
    "urgency",
    "tier",
    "description",
    "acceptanceCriteria",
    "created_by",
    *_FRONT_KEYS,
}


#: The details `_new_task` writes as lists of text; each other detail it writes is text.
_NEW_TASK_LISTS = {"labels", "dependencies", "acceptanceCriteria"}


def _check_new_task(details: Mapping[str, Any]) -> None:
    for field in _NEW_TASK_DETAILS & details.keys():
        if (value := details[field]) is None:
            continue
        (_text if field not in _NEW_TASK_LISTS else _texts)(field, value)


def _new_task(task: str, title: str, status: str, details: Mapping[str, Any]) -> tuple[dict, str]:
    """The front matter and body of a new task file as Backlog.md writes one: after the front matter, its Description and
    Acceptance Criteria."""
    frontmatter: dict[str, Any] = {"id": task, "uuid": item_uuid.mint(), "title": title, "status": status}
    keys = ("labels", "milestone", "dependencies", "priority", "impact", "urgency", "created_by")
    frontmatter |= {key: details[key] for key in keys if key in details}
    if tier := _tier(str(details.get("tier") or "")):
        frontmatter["tier"] = tier
    frontmatter |= {_FRONT_KEYS[field]: details[field] for field in _FRONT_KEYS if field in details}
    text = "\n"
    if description := details.get("description"):
        text += (
            f"\n## Description\n\n<!-- SECTION:DESCRIPTION:BEGIN -->\n{description}\n<!-- SECTION:DESCRIPTION:END -->\n"
        )
    if criteria := details.get("acceptanceCriteria"):
        items = "".join(f"- [ ] #{n} {item}\n" for n, item in enumerate(criteria, 1))
        text += f"\n## Acceptance Criteria\n<!-- AC:BEGIN -->\n{items}<!-- AC:END -->\n"
    return _plain(frontmatter), text.replace("\r\n", "\n")


def _creator(
    shelf: _Shelf,
    config: BacklogConfig,
    guard: Guard = Guard(),
    link: _Linker = _unlinked,
    cohort_milestone: bool = False,
) -> Callable[..., Written]:
    """A board writer that makes a task, its History, with the next id, in one write.

    It starts in the first lane; any detail beyond the ones the page fills (a `status`, `type`, `references`,
    `documentation`, `definitionOfDone`, `plan`, `notes` or other field `edit` sets) is set as `edit` sets it, so a
    detail it cannot set refuses the create and nothing is written. A refused create keeps the number it took: a counter only rises.
    With `cohort_milestone`, a task created as one of a batch of two or more (`cohort`) must name a `milestone`.
    """
    spelled = shelf.spelled

    def create(title: str, details: Mapping[str, Any], /, actor: str = OPERATOR, cohort: bool = False) -> Written:
        if cohort and cohort_milestone and not str(details.get("milestone") or "").strip():
            return Written(
                False, f"{title}: a batch of two or more tasks is a cohort and needs a `milestone` on each spec"
            )
        task = _next_id(shelf.view, config.prefix)
        write_steps.step("allocate")
        rest = {field: value for field, value in details.items() if field not in _NEW_TASK_DETAILS}
        try:
            _check_new_task(details)
            frontmatter, body = _new_task(task, title, config.statuses[0], details)
            body = _apply(task, frontmatter, body, link(rest), spelled)
            write_steps.step("apply")
            stamped = _stamped(shelf, frontmatter, created=True)
            landed = _land(shelf, task, None, 0, stamped, body, guard, actor)
            if not landed.ok:
                return landed
        except ValueError as refusal:
            return Written(False, f"{title}: {refusal}")
        except OSError as error:
            return Written(False, f"{shelf.root}: {error}")
        return _moved(
            Written(True, task, warnings=landed.warnings), str(frontmatter.get("status") or config.statuses[0])
        )

    return create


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
        `Written.output` is the new milestone's id, and its open move is published on the `milestone` machine once."""
        written = self._create_milestone(title, details)
        if written.ok and self._milestone_log is not None:
            milestone = written.output
            machine_events.publish(
                MILESTONE,
                OPENED,
                actor="starpulse",
                run=milestone,
                event_id=f"{MILESTONE}:{milestone}:{OPENED}",
                log=self._milestone_log,
            )
        return written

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
