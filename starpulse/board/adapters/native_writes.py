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
    _PLAN,
    _adding,
    _apply,
    _column_values,
    _comment,
    _comments,
    _dump,
    _file_of,
    _front_of,
    _items,
    _meet,
    _one_line_each,
    _plain,
    _proofs,
    _pushbacks,
    _record_from,
    _record_in,
    _record_of,
    _recorded,
    _section,
    _set_front,
    _Spelled,
    _split_record,
    _stamped,
    _start_criteria,
    _storing,
    _text,
    _texts,
    _tier,
    _typed,
    _unasked,
    numbering,
)
from starpulse.board.adapters.native_scan import (
    _CRITERIA,
    BacklogConfig,
    _strings,
)
from starpulse.board.adapters.task_history import (
    ARCHIVED_PREFIX,
    Judgement,
    RuleRefused,
    TaskHistory,
    appended,
    edited_by_writer,
    judging,
    revises_plan,
    writer_judges,
)
from starpulse.board.adapters.task_view import TaskView
from starpulse.board.model import start_criteria, write_steps
from starpulse.board.model.judge import Judge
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
    guard: Judge,
    actor: str,
    *,
    audit: bool = False,
    leaving: bool = False,
    ruleless: bool = False,
) -> Written:
    """Append `task`'s write to its History at `head`, the one `before` (the split text of the task as it was, None: a
    new task) was drawn at, unless `guard` refuses `actor`'s write or the History moved: the refusal (`_STALE` for a
    moved History), or once it landed an ok `Written` naming the lane rules it broke. The lane the write enters runs its
    entry effects first, whoever writes. An `audit` appends nothing: it is the verdict of the rules on the write. A
    `ruleless` write is one `guard` holds no rules for, so the store's writer judges it with none either."""
    earlier = was = None
    if before is not None:
        was = _record_in(*before)
        earlier = (before[0] | _typed(was), before[1])
    text = body.replace("\r\n", "\n")
    criteria = [item["text"] for item in _items(_CRITERIA, text)]
    frontmatter = dict(guard.entered(frontmatter, None if earlier is None else earlier[0], criteria))
    record = _record_in(_plain(frontmatter), text)

    def verdict() -> Written:
        with _scanned():
            return guard.verdict(
                earlier,
                frontmatter,
                body,
                actor,
                audit=audit,
                leaving=leaving,
                ruleless=ruleless,
                typed=_typed(record),
            )

    judged_over = {
        "earlier": None if earlier is None else {"front": dict(earlier[0]), "body": earlier[1]},
        "after": {"front": _plain(frontmatter), "body": text},
        "typed": _typed(record),
        "ruleless": ruleless,
    }
    # the store's writer judges what it saves, so a verdict here first would judge the write twice. The task actor's
    # stays here: it tells a holder of a refusal by its `lint`, which the writer's refusal does not set.
    if audit or actor == TASK_ACTOR or not writer_judges():
        judged = verdict()
        write_steps.step("guard")
        if audit or not judged.ok:
            return judged
        judgement = Judgement(judged_over, warnings=judged.warnings)
    else:
        judgement = Judgement(judged_over, pending=verdict)
    try:
        with judging(judgement):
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
    except RuleRefused as refused:
        return Written(False, str(refused), refused.skill, rule=refused.rule)
    write_steps.step("land")
    return Written(True, warnings=judgement.warnings)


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
    guard: Judge = Judge(),
    actor: str = OPERATOR,
    *,
    audit: bool = False,
    over: str = "",
    leaving: bool = False,
    ruleless: bool = False,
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
        version = _version(was) if audit or over else ""
        if over and version != over:
            return _CHANGED
        frontmatter = _plain(was[0])
        with numbering():
            body = edit(frontmatter, was[1])
            landed = _land(
                shelf,
                str(row["id"]),
                was,
                row["version"],
                _stamped(frontmatter),
                body,
                guard,
                actor,
                audit=audit,
                leaving=leaving,
                ruleless=ruleless,
            )
        if not audit:  # an audit wrote nothing, so the row it read still stands
            shelf.view.release()  # written or found moved: the next read is the History's
        if landed.ok:
            return Written(True, f"Updated task {task}", warnings=landed.warnings, version=version if audit else "")
        if landed is not _STALE:
            return landed
    return _STALE


def _refuse_start_criteria(held: list[dict[str, Any]], values: Mapping[str, Any], answer: Any) -> None:
    """Raise for Start Criteria of a shape the task does not take: what the writer is about to store over `held`."""
    written = _storing({"start_criteria": held}, values)
    if "startCriteria" not in written and answer is None:
        return
    stored = [dict(each) for each in written.get("startCriteria", held)]
    if answer is not None:
        start_criteria.meet_answer(stored, answer)
    _start_criteria().validate_python(stored)


def _version(drawn: tuple[dict, str]) -> str:
    """What names the task `drawn` as it stands, for a write made over the one an audit judged."""
    return hashlib.sha256(json.dumps(drawn, default=str).encode()).hexdigest()


def _sent_to_writer(
    shelf: _Shelf,
    task: str,
    changes: Mapping[str, Any],
    link: _Linker,
    edit: Mapping[str, Any],
    over: str = "",
    takes: Callable[[dict[str, Any]], None] = lambda _: None,
) -> Written | None:
    """The field edit or lane move of `changes` to `task` made by the store's writer, which is sent the change and `edit`
    rather than the task; None for one this process builds: a change of another field, a move into the final lane (an
    archive), or no writer holds the store. `takes` raises for a row that takes no such write."""
    fields = dict(changes)
    added = fields.pop("appendNotes", None)
    if added is not None and not (added := _text("appendNotes", added)):
        raise ValueError("appendNotes cannot be empty")
    if added is not None and "notes" in fields:
        return None
    if (values := _column_values(link(fields), shelf.spelled)) is None:
        return None
    target = shelf.spelled.key_of(values["status"]) if "status" in values else None
    if target is not None and target == shelf.final:
        return None
    for _ in range(_ATTEMPTS):
        if (row := shelf.row(task)) is None:
            return shelf.absent(task)
        takes(row)
        if over and _version(shelf.drawn(row)) != over:
            return _CHANGED
        _refuse_start_criteria(row["start_criteria"], values, edit.get("answer"))
        try:
            written = edited_by_writer(str(row["id"]), row, {**edit, "changes": values, "append_notes": added})
        except StaleVersion:
            shelf.view.release()
            continue
        if written is not None:
            write_steps.step("land")
            shelf.view.release()
        return written
    return _STALE


def _settled_by_writer(shelf: _Shelf, row: Row, actor: str, enters: str = "", **change: Any) -> Written | None:
    """The archive, retire, complete or restore of the task `row` names made by the store's writer, which is sent
    `change` (an `EditTask`'s own fields) rather than the task; None when no writer holds the store."""
    if not writer_judges():
        return None
    task = str(row["id"])
    park = not change["archived"] and noted(task) is not None  # a task leaving the board takes no park note
    edit = {"actor": actor, "changes": {}, "noted": park, "ruleless": True, **change}
    if (written := edited_by_writer(task, row, edit, enters)) is not None:
        write_steps.step("land")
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
    guard: Judge = Judge(),
    link: _Linker = _unlinked,
    attention: str | None = None,
    unstarted: frozenset[str] = frozenset(),
    audit: bool = False,
    review: str | None = None,
) -> Callable[..., Written]:
    """A board writer that applies every change to a task in one History append, or refuses the whole edit. With `audit` it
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

        def apply(frontmatter: dict, body: str) -> str:
            if "plan" in changes and not plan_reason:
                started = key_of(frontmatter.get("status")) or ""
                if revises_plan(started, _section(_PLAN, body), str(changes["plan"] or "").strip(), unstarted):
                    raise ValueError("the plan needs a reason once work has started: pass --reason")
            gated = {item["id"] for item in start_criteria.waits(frontmatter.get("start_criteria") or [])}
            now, target = key_of(frontmatter.get("status")), (key_of(status) or status) if status else ""
            held = guard.has_waiting(now) and target in {"", guard.waiting}
            leaving = guard.has_waiting(now) and target not in {"", guard.waiting, attention or ""}
            held_asks = start_criteria.asks(frontmatter.get("start_criteria") or [])
            listed, declared = _items(_CRITERIA, body), _pushbacks(frontmatter)
            body = _apply(
                task, frontmatter, body, link(_storing(frontmatter, _adding(frontmatter, body, changes))), spelled
            )
            if met:
                body = _meet(frontmatter, body, met)
            if now == review and actor != OPERATOR and not actor.startswith("starpulse/"):
                known = {item["text"] for item in listed}  # by text: a removal beside an addition counts as added
                added = [item for item in _items(_CRITERIA, body) if item["text"] not in known]
                if len(added) > _pushbacks(frontmatter) - declared:
                    raise ValueError(
                        "a criterion added to a Review task is a pushback: declare each in startCriteria as "
                        '{"id", "kind": "pushback", "subject": <what resolves it>, "needsCommit": <bool>}'
                    )
            if (
                leaving and "ask" not in changes
            ):  # a wait on a task ends with its question moot: the holder reads the recorded answer
                frontmatter.pop("ask", None)
                frontmatter.pop("stuck", None)
            if drops:  # before the gate check: a Waiting task left with none is refused
                frontmatter["start_criteria"] = [
                    each for each in frontmatter.get("start_criteria") or [] if each["kind"] not in drops
                ]
            # An edit may re-gate a Waiting task onto other subjects or onto tasks, never leave it with no gate, except
            # the operator's answer, which releases the task.
            answered = answer is not None
            ungated = not start_criteria.waits(frontmatter.get("start_criteria") or []) and not _strings(
                frontmatter.get("dependencies")
            )
            if held and "startCriteria" in changes and gated and ungated and not answered:
                raise ValueError(f"a Waiting task keeps its Start Criteria; the edit drops {', '.join(sorted(gated))}")
            # A follow-up ask replaced the paragraph this edit's answer answers, so the new one stays unmet.
            if answer is not None and start_criteria.asks(frontmatter.get("start_criteria") or []) == held_asks:
                start_criteria.meet_answer(frontmatter.get("start_criteria") or [], answer)
            if withdraws or clears_stops or drops:
                kept = frontmatter.get("start_criteria") or []
                kept = start_criteria.withdrawn(kept) if withdraws else kept
                kept = start_criteria.cleared_stops(kept) if clears_stops else kept
                if kept:
                    frontmatter["start_criteria"] = kept
                else:
                    frontmatter.pop("start_criteria", None)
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
        ruleless = not (changes or asked)
        try:
            written = None
            # the task actor's field edit is composed here; its moves are the writer's, as any other's
            if not audit and not met and (actor != TASK_ACTOR or status) and writer_judges():
                written = _sent_to_writer(
                    shelf,
                    task,
                    changes,
                    link,
                    {
                        "actor": actor,
                        "comments": list(texts),
                        "noted": note is not None,
                        "plan_reason": plan_reason,
                        "unstarted": sorted(unstarted),
                        "review": review,
                        "answer": answer,
                        "withdraw_ask": withdraws,
                        "clear_stops": clears_stops,
                        "drop_waits": list(drops),
                        "ruleless": ruleless,
                        "attention": attention,
                    },
                    over,
                )
            if written is None:
                written = _update(shelf, task, apply, guard, actor, audit=audit, over=over, ruleless=ruleless)
        except ValueError as refusal:  # raised before the History is appended to, so a refusal writes nothing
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


def _archiver(shelf: _Shelf, guard: Judge = Judge()) -> Callable[..., Written]:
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
            written = _settled_by_writer(
                shelf,
                row,
                actor,
                final,
                archived=True,
                final_status=final or None,
                comments=[comment] if judged else [],
                ruleless=not judged,
            )
            if written is not None:
                if not written.ok:
                    return written
                return _moved(Written(True, f"Archived task {task}"), shelf.final or "")
            noted = Written(True, "")
            if judged:
                noted = _update(  # `leaving`: the task leaves its lane
                    shelf,
                    task,
                    lambda _, body: _comment(body, comment, actor),
                    guard,
                    actor,
                    audit=True,
                    leaving=True,
                )
            if not noted.ok:
                return noted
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
            return _moved(Written(True, f"Archived task {task}"), shelf.final or "")

    return archive


def _retirer(shelf: _Shelf, roles: StateRoles) -> Callable[..., Written]:
    """A board writer that settles a finished task: a Done task is archived, keeping Done, and an archived one is left as it is.

    An open task is refused. The task's rows stay where they are, so a retire moves no text."""

    def retire(task: str, /) -> Written:
        if (row := shelf.view.row(task)) is None:
            return Written(False, f"{task} is not on the board")
        if row["archived_on"] is None:
            if not roles.has("done", row["state_key"]):
                return Written(False, f"{task} is {row['state'] or 'without a status'}, neither Done nor archived")
            written = _settled_by_writer(shelf, row, OPERATOR, archived=True)
            if written is None:
                appended(str(row["id"]), None, OPERATOR, head=row["version"])
            elif not written.ok:
                return written
        return Written(True, f"Retired task {task}")

    return retire


def _restorer(shelf: _Shelf, migrations: Mapping[str, str], guard: Judge) -> Callable[..., Written]:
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
        written = _settled_by_writer(shelf, row, OPERATOR, lane, archived=False, **change)
        if written is not None:
            return _moved(written, lane) if moved else written
        key, text, head = str(row["id"]), shelf.text(row), row["version"]
        if not moved:
            appended(key, _record_of(text) | {"status": lane}, OPERATOR, rehydrates=True, head=head)
            return Written(True, "")
        was = _split_record(text)
        return _moved(_land(shelf, key, was, head, _stamped(was[0] | {"status": lane}), was[1], guard, OPERATOR), lane)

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


def _writer(shelf: _Shelf, roles: StateRoles, guard: Judge = Judge()) -> Callable[[str, str, str], Written]:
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

        lane = spelled.get(key, status)
        written = None
        if key in spelled and writer_judges():
            written = _sent_to_writer(shelf, task, {"status": lane}, _unlinked, {"actor": actor, "moves": True})
        if written is None:
            written = _update(shelf, task, edit, guard, actor)
        return _moved(written, lane)

    return write


class _Unheld(Exception):
    """The task file no longer holds the State a write judged."""


def _reopener(shelf: _Shelf, roles: StateRoles, guard: Judge = Judge()) -> Callable[..., Written]:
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

        def edit(frontmatter: dict, body: str) -> str:
            done(str(frontmatter.get("status") or ""))
            frontmatter["status"] = landing
            return _comment(body, text, actor)

        try:
            written = None
            # a reason over the cap, or one this process stores none of, is the composed write's
            stored = _stored_comment(text, actor)
            if writer_judges() and stored and len(text) <= COMMENT_CAP:
                sent = {"actor": actor, "comments": stored}
                written = _sent_to_writer(
                    shelf,
                    task,
                    {"status": landing},
                    _unlinked,
                    sent,
                    takes=lambda row: done(str(shelf.front(row).get("status") or "")),
                )
            if written is None:
                written = _update(shelf, task, edit, guard, actor)
        except _Unheld as unheld:
            return Written(False, str(unheld))
        return _moved(written, landing)

    return reopen


def _keeps(kept: re.Pattern[str], frontmatter: dict) -> bool:
    return any(kept.fullmatch(label) for label in _strings(frontmatter.get("labels")))


def _completer(shelf: _Shelf, roles: StateRoles, keep: object = None, guard: Judge = Judge()) -> Callable[..., Written]:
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
        settled = _settled_by_writer(shelf, row, OPERATOR, archived=True)
        if settled is None:
            appended(str(row["id"]), None, OPERATOR, head=row["version"])
        elif not settled.ok:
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
    guard: Judge = Judge(),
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
            landed = _land(shelf, task, None, 0, stamped, body, guard, actor)
            if not landed.ok:
                return landed
        except ValueError as refusal:
            return Written(False, f"{title}: {refusal}")
        except OSError as error:
            return Written(False, f"{shelf.root}: {error}")
        return _moved(Written(True, task, warnings=landed.warnings), str(stamped.get("status") or config.statuses[0]))

    return create
