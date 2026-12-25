"""The native board's write path: the append every write lands through and the verbs `NativeBoard` binds.

A verb factory takes the `_Shelf` the tasks are held on and returns the writer. A write is judged by the board's rules
and appended to the task's History; no file is written.
"""

import hashlib
import json
import re
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, NamedTuple

from starpulse.board.adapters import item_uuid, native_docs
from starpulse.board.adapters.native_record import (
    _FRONT_KEYS,
    _adding,
    _apply,
    _column_values,
    _comment,
    _comments,
    _dump,
    _file_of,
    _front_of,
    _items,
    _one_line_each,
    _plain,
    _proofs,
    _record_from,
    _record_in,
    _set_front,
    _Spelled,
    _stamped,
    _start_criteria,
    _text,
    _texts,
    _tier,
    _typed,
    _unasked,
)
from starpulse.board.adapters.native_scan import (
    _CRITERIA,
    BacklogConfig,
    _strings,
)
from starpulse.board.adapters.task_history import TaskHistory, created
from starpulse.board.adapters.task_view import TaskView
from starpulse.board.model import start_criteria, write_steps
from starpulse.board.model.acceptance import ADD_CRITERION, proof_of
from starpulse.board.model.judge import Judge, made_edit
from starpulse.board.model.markdown import ARCHIVED_PREFIX
from starpulse.board.model.writes import (
    COMMENT_CAP,
    FLAGGED,
    HELD,
    MERGE_EVIDENCE,
    OPERATOR,
    TASK_ACTOR,
    Written,
    lane_request,
    noted,
)
from starpulse.event_log.readmodel.fold import Row
from starpulse.event_log.readmodel.queries import CARD_COLUMNS
from starpulse.event_log.store import StaleVersion
from starpulse.machine_engine.model.board_lanes import status_key
from starpulse.machine_engine.model.state_roles import StateRoles

#: The judge of a write no rules of a board bind.
_NO_RULES = Judge()


class _Shelf(NamedTuple):
    """Where a board holds its tasks: their Histories, as `view` replays them. A task's file text is drawn from its row when
    a write is judged and is written nowhere."""

    root: Path
    view: TaskView
    spelled: _Spelled
    done: str | None
    final: str | None
    #: A block whose writes of several tasks land together, or not at all when it raises.
    together: Callable[[], AbstractContextManager[Any]]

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


#: Returned by `_land` when the task's History moved after the write was made over it.
_STALE = Written(False, "the task's History changed while it was being written")
#: How many times `_edited` redoes an edit on a task that changed under it before it gives up.
_ATTEMPTS = 5
#: Returned by `_edited` when the task is not the one a write was judged over (`over`): no refusal, so it is judged again.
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


def _land(task: str, frontmatter: dict, body: str, guard: Judge, actor: str) -> Written:
    """Append the new task `task` to its History unless `guard` refuses `actor`'s write: the refusal, or once it landed an
    ok `Written` naming the lane rules it broke. The lane it enters runs its entry effects first."""
    text = body.replace("\r\n", "\n")
    criteria = [item["text"] for item in _items(_CRITERIA, text)]
    frontmatter = dict(guard.entered(frontmatter, None, criteria))
    record = _record_in(_plain(frontmatter), text)
    with _scanned():
        judged = guard.verdict(None, frontmatter, body, actor, typed=_typed(record))
    write_steps.step("guard")
    if not judged.ok:
        return judged
    try:
        created(str(record["id"] or task), record, actor)
    except StaleVersion:
        return _STALE
    write_steps.step("land")
    return Written(True, warnings=judged.warnings)


def _held_record(shelf: _Shelf, row: Row) -> dict[str, Any]:
    """The record of `row` as the Board crate reads it: its comments are their text."""
    record = _record_from(row, shelf.spelled)
    return record | {"comments": [item["text"] for item in record["comments"]]}


def _held_state(shelf: _Shelf, row: Row) -> dict[str, Any]:
    """What the Board crate's edit reads of `row` beyond its record."""
    lane = row["state_key"] or ""
    return {
        "state": lane,
        "label": row["state"] or "",
        "assignee": row["assignee"] or "",
        "plan_revisions": row["plan_revisions"] or 0,
        "criteria": [
            {key: item[key] for key in ("kind", "n", "text", "checked")}
            | {"evidence": item.get("evidence") or ""}
            | proof_of(item)
            for item in row["criteria"]
        ],
        "archived": row["archived_on"] is not None,
        "role": "done" if lane == shelf.done else "final" if lane == shelf.final else None,
        "previous": [row["previous_key"], row["previous"]] if row["previous_key"] and row["previous"] else None,
    }


def _made(
    shelf: _Shelf,
    history: TaskHistory,
    row: Row,
    edit: Mapping[str, Any],
    guard: Judge,
    enters: str = "",
    audit: bool = False,
) -> Written:
    """Make `edit` (an `EditTask`'s own fields) over `row`: the store's writer is sent it, and with no writer, or for an
    `audit` that appends nothing, the Board crate makes and judges it here. A task past `row` raises `StaleVersion`."""
    task, actor = str(row["id"]), edit["actor"]
    write = history.edit_write(task, row, edit, enters)

    def draw() -> dict[str, Any]:
        return made_edit(write.model_dump_json(), _held_record(shelf, row), _held_state(shelf, row))

    made = None
    if write.answer is not None or write.changes.keys() & {"startCriteria", "ask", "stuck"}:
        made = draw()
        _validate_start_criteria(write.changes.get("startCriteria"), made)
    if not audit and (written := history.edit_by_writer(write)) is not None:
        write_steps.step("land")
        return written
    made = made or draw()
    archived, ruleless = edit.get("archived"), edit.get("ruleless", False)
    warnings: tuple[str, ...] = ()
    if made["judged"]:
        with _scanned():
            judged = guard.verdict(
                (made["earlier"]["front"], made["earlier"]["body"]),
                made["after"]["front"],
                made["after"]["body"],
                actor,
                audit=audit or bool(archived),
                leaving=bool(archived),
                ruleless=ruleless,
                typed=made["typed"],
            )
        write_steps.step("guard")
        if not judged.ok:
            return judged
        warnings = judged.warnings
    if not audit:
        history.append(
            task,
            actor,
            [(kind, payload) for kind, payload in made["events"]],
            head=row["version"],
            lane=(shelf.final or "") if archived and enters else "",
        )
        write_steps.step("land")
    return Written(True, f"Updated task {task}", warnings=warnings)


def _edited(
    shelf: _Shelf,
    history: TaskHistory,
    task: str,
    edit_of: Callable[[Row], Mapping[str, Any]],
    guard: Judge = _NO_RULES,
    *,
    audit: bool = False,
    over: str = "",
    takes: Callable[[Row], None] = lambda _: None,
) -> Written:
    """Make the edit `edit_of` draws from the row of `task` (`_made`); an `audit` names the task as it stood as
    `version`. With `over`, a task that is not the one an audit named is `_CHANGED`. `takes` raises for a row that takes
    no such write.

    A task whose History moved between the read and the write is read and edited again, so another writer's change is
    kept; after `_ATTEMPTS` such races the edit is refused."""
    for _ in range(_ATTEMPTS):
        if (row := shelf.row(task)) is None:
            return shelf.absent(task)
        takes(row)
        version = _version(shelf.drawn(row)) if audit or over else ""
        if over and version != over:
            return _CHANGED
        try:
            written = _made(shelf, history, row, edit_of(row), guard, audit=audit)
        except StaleVersion:
            shelf.view.release()
            continue
        if not audit:  # an audit wrote nothing, so the row it read still stands
            shelf.view.release()
        return written._replace(version=version) if audit and written.ok else written
    return _STALE


def _validate_start_criteria(sent: Any, made: Mapping[str, Any]) -> None:
    """Raise for Start Criteria of a shape the task does not take: the ones the edit `made` leaves, or a `sent` value
    that is no list."""
    left = made["after"]["front"].get("start_criteria") or []
    _start_criteria().validate_python(left if sent is None or isinstance(sent, list) else sent)


def _version(drawn: tuple[dict, str]) -> str:
    """What names the task `drawn` as it stands, for a write made over the one an audit judged."""
    return hashlib.sha256(json.dumps(drawn, default=str).encode()).hexdigest()


def _settled(
    shelf: _Shelf,
    history: TaskHistory,
    row: Row,
    actor: str,
    guard: Judge = _NO_RULES,
    enters: str = "",
    **change: Any,
) -> Written:
    """The archive, retire, complete or restore of the task `row` names, made from `change` (an `EditTask`'s own
    fields)."""
    park = not change["archived"] and noted(str(row["id"])) is not None  # a task leaving the board takes no park note
    edit = {"actor": actor, "changes": {}, "noted": park, "ruleless": True, **change}
    written = _made(shelf, history, row, edit, guard, enters)
    shelf.view.release()
    return written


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
    history: TaskHistory,
    guard: Judge = _NO_RULES,
    link: _Linker = _unlinked,
    attention: str | None = None,
    unstarted: frozenset[str] = frozenset(),
    audit: bool = False,
    review: str | None = None,
) -> Callable[..., Written]:
    """A board writer that applies every change to a task in one write, or refuses the whole edit. With `audit` it
    writes nothing and answers what the board's rules say of the edit by `actor` (`NativeBoard.judge`).

    `changes` holds the new value of each field `read` names except `comments`, which `comment` appends to: one text, or a
    list appended in order, each blank one skipped; `appendNotes` is one more, text added to the end of the notes. An
    empty priority, milestone, profile or type and an empty references, documentation or modified-files list removes its
    key, a status is spelled as its lane is, a checklist item without a number is new, and `link` reads a doc id in the
    documentation list as its file. A move to the `attention` lane with comment text and no `ask` stores an ask holding
    that text. The `## Needs attention` section, the reason the lane's guard reads, is the stored ask's paragraph. `answer` is no field: the operator's answer meets
    the stored question's `operator_answer` criterion. `met` is no field either: what met each Acceptance Criterion it
    numbers, which is checked with it. `planReason` is no field either: a plan rewritten on a task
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
        if attention and reason and key_of(status) == attention and not {"ask", "stuck"} & changes.keys():
            changes = {**changes, "ask": _unasked(reason)}

        plan_reason = str(changes.get("planReason") or "").strip()
        answer = changes.get("answer")
        met: Any = changes.get("met")  # by criterion number, what met it
        withdraws = bool(changes.get(start_criteria.WITHDRAW_ASK))
        clears_stops = bool(changes.get(start_criteria.CLEAR_STOPS))
        drops = changes.get(start_criteria.DROP_WAITS) or []
        if note := noted(task):
            texts = [*texts, note]
        changes = {
            field: value
            for field, value in changes.items()
            if field not in ("planReason", "answer", "met")
            and field not in (start_criteria.WITHDRAW_ASK, start_criteria.CLEAR_STOPS, start_criteria.DROP_WAITS)
        }

        # A comment changes no field a rule judges, and the comment that names a refusal must land;
        # an archive request is judged, as the archive it asks for is.
        asked = (request := lane_request()) is not None and request.kind == "archive"
        ruleless = not (changes or asked)

        def edit_of(row: Row) -> dict[str, Any]:
            fields = dict(changes)
            added = fields.pop("appendNotes", None)
            if added is not None and not (added := _text("appendNotes", added)):
                raise ValueError("appendNotes cannot be empty")
            if ADD_CRITERION in fields:
                fields = dict(_adding(shelf.front(row), shelf.drawn(row)[1], fields))
            if "incidentParks" in fields:
                marked = {"dependency_kinds": dict(row["dependency_kinds"])}
                _set_front(marked, "incidentParks", fields.pop("incidentParks"), spelled)
                fields["dependencyKinds"] = marked["dependency_kinds"]
            values = _column_values(link(fields), spelled)
            return {
                "actor": actor,
                "changes": values,
                "append_notes": added,
                "comments": list(texts),
                "noted": note is not None,
                "plan_reason": plan_reason,
                "unstarted": sorted(unstarted),
                "review": review,
                "answer": answer,
                "met": met or {},
                "withdraw_ask": withdraws,
                "clear_stops": clears_stops,
                "drop_waits": list(drops),
                "ruleless": ruleless,
                "attention": attention,
            }

        try:
            written = _edited(shelf, history, task, edit_of, guard, audit=audit, over=over)
        except ValueError as refusal:  # raised before anything is written
            return Written(False, f"{task}: {refusal}")
        if audit:
            return written
        return _moved(written, spelled.get(key_of(status) or "", status)) if status else written

    return edit


def _stored_comment(text: str, actor: str) -> list[str]:
    # as the edit stores it: the text the task's file form would read back, none for an actor that form cannot name
    return [item["text"] for item in _comments(_comment("", text.replace("\r\n", "\n"), actor))]


def _commenter(shelf: _Shelf, history: TaskHistory) -> Callable[[str, str, str], Written | None]:
    """A board writer that adds one comment to a task's row, reading none of the task. None, for the edit to judge and
    write, when the comment is more than text to store: one over the cap, a record the edit dedupes, an actor the task's
    file form cannot name, or a task the board may not write."""

    def takes(row: Mapping[str, Any]) -> bool:
        return not row["archived"]  # an archived Done task keeps Done, so it still takes a comment

    def comment(task: str, text: str, actor: str = OPERATOR) -> Written | None:
        if len(text) > COMMENT_CAP or text.startswith((MERGE_EVIDENCE, HELD, FLAGGED)):
            return None
        stored = _stored_comment(text, actor)
        return history.commented(task, stored, actor, takes) if stored else None

    return comment


def _archiver(shelf: _Shelf, history: TaskHistory, guard: Judge = _NO_RULES) -> Callable[..., Written]:
    """A board writer that archives a task's History, from any lane, after recording a non-blank reason as a comment.

    A dependent keeps its link to the archived task, which counts as finished: the task actor releases one that waits on
    nothing else. The reason's comment and the archive land together: a failed step leaves the task as it was."""

    def archive(task: str, reason: str, /, actor: str = OPERATOR) -> Written:
        with shelf.together():
            if (row := shelf.row(task)) is None:
                return shelf.absent(task)
            if row["archived"]:
                return Written(False, f"{task} is already archived")
            front = shelf.front(row)
            if refusal := guard.frozen_refusal(front, front | {"status": shelf.final}, actor):
                return Written(False, refusal)
            judged = bool(reason.strip()) or actor != TASK_ACTOR  # as its comment would be; else it meets no rule
            comment = f"{ARCHIVED_PREFIX} {reason.strip()}"
            final = shelf.spelled.get(shelf.final or "", shelf.final or "")
            written = _settled(
                shelf,
                history,
                row,
                actor,
                guard,
                final,
                archived=True,
                final_status=final or None,
                comments=[comment] if judged else [],
                ruleless=not judged,
            )
            if not written.ok:
                return written
            return _moved(Written(True, f"Archived task {task}"), shelf.final or "")

    return archive


def _retirer(shelf: _Shelf, history: TaskHistory, roles: StateRoles) -> Callable[..., Written]:
    """A board writer that settles a finished task: a Done task is archived, keeping Done, and an archived one is left as it is.

    An open task is refused. The task's rows stay where they are, so a retire moves no text."""

    def retire(task: str, /) -> Written:
        if (row := shelf.view.row(task)) is None:
            return Written(False, f"{task} is not on the board")
        if row["archived_on"] is None:
            if not roles.has("done", row["state_key"]):
                return Written(False, f"{task} is {row['state'] or 'without a status'}, neither Done nor archived")
            written = _settled(shelf, history, row, OPERATOR, archived=True)
            if not written.ok:
                return written
        return Written(True, f"Retired task {task}")

    return retire


def _restorer(
    shelf: _Shelf, history: TaskHistory, migrations: Mapping[str, str], guard: Judge
) -> Callable[..., Written]:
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

    def enter(row: Row, held: str, lane: str) -> Written:
        """The task `row` names back on the board in `lane`: a lane other than the one it was held in is entered through
        the guard."""
        moved = lane != held
        change = {"changes": {"status": lane}, "ruleless": False} if moved else {}
        written = _settled(shelf, history, row, OPERATOR, guard, lane, archived=False, **change)
        return _moved(written, lane)  # it leaves the final lane even when its status is unchanged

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
        landed = enter(row, held, lane)
        return landed._replace(output=f"Restored task {task}") if landed.ok else landed

    return restore


def _moved(written: Written, lane: str) -> Written:
    """`written` once it landed, with the `lane` it put the task in and the moment, for the server to record with the
    request's actor; a refused write moved nothing."""
    return written._replace(lane=lane, at=time.time()) if written.ok else written


def _writer(
    shelf: _Shelf, history: TaskHistory, roles: StateRoles, guard: Judge = _NO_RULES
) -> Callable[[str, str, str], Written]:
    """A board writer that sets a task's status. A lane's status is the board's own spelling of it.
    A move to `archived` is an archive, so `restore` finds it; a move out of Done returns a completed task to the board.
    """
    spelled = shelf.spelled
    archive = _archiver(shelf, history, guard)

    def write(task: str, status: str, actor: str) -> Written:
        key = spelled.key_of(status) or ""
        if roles.has("final", key):
            return archive(task, "", actor)

        lane = spelled.get(key, status)
        edit = {"actor": actor, "changes": {"status": lane}, "moves": True}
        return _moved(_edited(shelf, history, task, lambda _: edit, guard), lane)

    return write


class _Unheld(Exception):
    """The task file no longer holds the State a write judged."""


def _reopener(
    shelf: _Shelf, history: TaskHistory, roles: StateRoles, guard: Judge = _NO_RULES
) -> Callable[..., Written]:
    """A board writer that returns a Done task to the working State, or to Ready when `ready`, in one write, `reason`
    as the comment the Board machine's REOPEN requires, and a completed task off the archive; a task that is not
    Done is refused untouched."""
    working = shelf.spelled.get(roles.working or "", "")
    ready_lane = shelf.spelled.get(roles.ready or "", "")

    def reopen(task: str, reason: str, /, actor: str = TASK_ACTOR, ready: bool = False) -> Written:
        landing = ready_lane if ready else working
        text = f"Reopened from Done: {reason.strip()}"

        def done(held: str) -> None:
            if not roles.has("done", shelf.spelled.key_of(held)):
                raise _Unheld(f"{task} is {held or 'without a status'}, not Done")

        edit = {
            "actor": actor,
            "changes": {"status": landing},
            "comments": _stored_comment(text, actor),
            "reopens": True,
        }
        try:
            written = _edited(
                shelf,
                history,
                task,
                lambda _: edit,
                guard,
                takes=lambda row: done(str(shelf.front(row).get("status") or "")),
            )
        except _Unheld as unheld:
            return Written(False, str(unheld))
        return _moved(written, landing)

    return reopen


def _keeps(kept: re.Pattern[str], frontmatter: dict) -> bool:
    return any(kept.fullmatch(label) for label in _strings(frontmatter.get("labels")))


def _completer(
    shelf: _Shelf, history: TaskHistory, roles: StateRoles, keep: object = None, guard: Judge = _NO_RULES
) -> Callable[..., Written]:
    """A board writer that archives a Done task's History, where the reader and the projection still find it.

    The move enters the `completed` lane where the board has one; a board without it keeps the task in Done. A task
    with a label that fully matches the regex `keep` stays on the board, Done and writable."""
    kept = re.compile(str(keep)) if keep else None
    swept = shelf.spelled.swept

    def complete(task: str, /) -> Written:
        if (row := shelf.view.row(task)) is None or row["archived"]:
            return shelf.absent(task)
        if row["archived_on"] is not None:
            return Written(False, f"{task} is already completed")
        frontmatter = shelf.front(row)
        status = str(frontmatter.get("status") or "")
        if not roles.has("done", shelf.spelled.key_of(status)):
            return Written(False, f"{task} is {status or 'without a status'}, not Done")
        if swept and (refusal := guard.frozen_refusal(frontmatter, frontmatter | {"status": swept}, OPERATOR)):
            return Written(False, refusal)
        if kept is not None and _keeps(kept, frontmatter):
            return Written(False, f"{task} carries a label that keeps it on the board")
        settled = _settled(shelf, history, row, OPERATOR, archived=True)
        if not settled.ok:
            return settled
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
        if field == "acceptanceCriteria" and isinstance(value, list):  # one naming its proof is an object
            value = [each.get("text") if isinstance(each, dict) else each for each in value]
        (_text if field not in _NEW_TASK_LISTS else _texts)(field, value)
        if field == "acceptanceCriteria":
            _one_line_each(field, value)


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
        listed = [{"n": n, "text": e} if isinstance(e, str) else e | {"n": n} for n, e in enumerate(criteria, 1)]
        items = "".join(f"- [ ] #{each['n']} {str(each['text']).strip()}\n" for each in listed)
        _set_front(frontmatter, "criterionProofs", _proofs(listed), {})
        text += f"\n## Acceptance Criteria\n<!-- AC:BEGIN -->\n{items}<!-- AC:END -->\n"
    return _plain(frontmatter), text.replace("\r\n", "\n")


def _drafted(
    task: str, title: str, details: Mapping[str, Any], status: str, link: _Linker, spelled: _Spelled
) -> tuple[dict, str]:
    """The front matter and body of the new task `task` in the lane `status`, stamped; a detail it cannot take raises
    ValueError."""
    rest = {field: value for field, value in details.items() if field not in _NEW_TASK_DETAILS}
    _check_new_task(details)
    frontmatter, body = _new_task(task, title, status, details)
    body = _apply(task, frontmatter, body, link(rest), spelled)
    write_steps.step("apply")
    return _stamped(frontmatter, created=True), body


def _uncohorted(title: str) -> Written:
    return Written(False, f"{title}: a batch of two or more tasks is a cohort and needs a `milestone` on each spec")


def _creator(
    shelf: _Shelf,
    config: BacklogConfig,
    guard: Judge = _NO_RULES,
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
            return _uncohorted(title)
        task = _next_id(shelf.view, config.prefix)
        write_steps.step("allocate")
        try:
            stamped, body = _drafted(task, title, details, config.statuses[0], link, spelled)
            landed = _land(task, stamped, body, guard, actor)
            if not landed.ok:
                return landed
        except ValueError as refusal:
            return Written(False, f"{title}: {refusal}")
        except OSError as error:
            return Written(False, f"{shelf.root}: {error}")
        return _moved(Written(True, task, warnings=landed.warnings), str(stamped.get("status") or config.statuses[0]))

    return create
