"""Feed reads: a task, its moves and the machine tasks the page shows."""

import hashlib
import json
import re
from collections.abc import Callable, Collection, Generator, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from sqlalchemy import Engine

from starpulse.board.model.cells import default_cell
from starpulse.board.model.feed.keep import Keep, local_midnight
from starpulse.board.model.feed.machine_index import MachineIndex
from starpulse.board.model.feed.shared import DELIVERS
from starpulse.board.model.feed.views import CARD_READS, done_dot, read_model_detail, summary_task
from starpulse.contracts.pulls.pull_urls import Changes, link_url
from starpulse.contracts.values.pull_values import TaskLinkRole
from starpulse.contracts.values.state_values import Role
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.tasks.incident_scope import INCIDENT_LABEL

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


@dataclass
class _Held:
    """What a thread's `pinned_rows` holds: the read model's position when it loaded them (None for `given_rows` and
    `one_answer`), and by task key each row, stub and set of links read, and whether `hold_rows` found the task ready or ended."""

    position: int | None
    rows: dict[str, Mapping[str, Any] | None] = field(default_factory=dict)
    stubs: dict[str, Mapping[str, Any] | None] = field(default_factory=dict)
    links: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    ready: dict[str, bool] = field(default_factory=dict)
    ended: dict[str, bool] = field(default_factory=dict)


def _memory_digest(memory: Mapping[str, Any]) -> str:
    """A digest of a task's actor memory, which a delta carries so the actor tells its own memory write apart."""
    return hashlib.sha1(json.dumps(memory, sort_keys=True, default=str).encode(), usedforsecurity=False).hexdigest()[
        :12
    ]


class ReadMethods:
    _read_model: ReadModel
    _aliases: dict[str, str]  # each alias beside the Task listing it, filled by the feed
    _rows: Any  # the thread's held rows (`threading.local`), set by the feed
    _machine_index: MachineIndex
    _default_profiles: Mapping[str, Any]
    _roles: Any  # the board's `StateRoles`, set by the feed
    _lane_moves: Mapping[str, Mapping[str, dict]]  # each lane's declared moves, set by the feed
    zone: ZoneInfo
    _publish: Callable[[str, dict], None]
    changes: Changes  # the forge's URL translation, set by the feed

    if TYPE_CHECKING:  # `ViewMethods` defines it

        def _pull_links(self, rows: Sequence[Mapping[str, Any]]) -> dict[str, list[tuple[str, str]]]: ...

    def continuation(self, task_id: str) -> str:
        """The id a branch or resume gave the conversation holding the task; empty for none."""
        return session_tasks.continuation(self.engine, task_id)

    def task(self, task_id: str, *, lean: bool = False) -> dict | None:
        """The open Board task as the page draws it, or None when the Board holds no open task by that id, spelled as
        the board or its key scheme spells it. A `lean` read of the read model leaves out the verdicts of the board's
        rules on its moves and its description, for a caller that reads only its fields.

        It takes no lock, so opening a task never waits on the feed: one dict read is atomic, and a placed task's
        entry is replaced, never changed in place.
        """
        key, row = self._found(task_id)
        return None if row is None else self._read_model_task(key, lean, row)

    def default_profile(self, task_id: str) -> tuple[str | None, str | None, bool]:
        """The default tier and effort of the kind and size of the stored task `task_id`, archived or not, and whether a
        render approval among its criteria lifted them; neither for no such task or a cell `default_profiles` lacks."""
        row = self._row(task_id) or {}
        read = {name: row.get(name) for name in ("kind", "size")}
        read["acceptance_criteria"] = [each["text"] for each in row.get("criteria") or []]
        cell = default_cell(read, self._default_profiles)
        lifted = cell != default_cell(read | {"acceptance_criteria": []}, self._default_profiles)
        return cell.get("model"), cell.get("effort"), lifted

    def default_of_sizing(self, sizing: Sequence[Any] | None) -> tuple[str | None, str | None]:
        """The default tier and effort of a Task of the kind, size and criterion texts `sizing` holds, as
        `default_profile` gives them; neither for None."""
        if sizing is None:
            return None, None
        kind, size, texts = sizing
        cell = default_cell({"kind": kind, "size": size, "acceptance_criteria": texts}, self._default_profiles)
        return cell.get("model"), cell.get("effort")

    def launch_default(self, task_id: str) -> tuple[str | None, str | None, bool]:
        """What a session of `task_id` starts on when nothing else is asked and it replaces none: the model and effort the
        task names, else `default_profile`."""
        if (row := self._row(task_id)) and row.get("model"):
            return row["model"], row.get("effort"), False
        return self.default_profile(task_id)

    @property
    def engine(self) -> Engine:
        """The database the Board's Tasks and Events are read from."""
        return self._read_model.engine

    def uuid_of(self, task_id: str) -> str | None:
        """The stored UUID of the Task `task_id` names (its key, an alias or the UUID), archived or not; None when it has none."""
        row = self._row(task_id)
        return row["uuid"] or None if row else None

    def _row(self, key: str, *, lean: bool = False) -> Mapping[str, Any] | None:
        """The read model's row of `key`: within this thread's `pinned_rows`, the one it loaded first, a miss included.
        `lean`, for a caller that reads only the stub's fields, reads the stub where no row is held, and holds the stub apart."""
        held: _Held | None = getattr(self._rows, "held", None)
        rows = {} if held is None else held.rows
        if key in rows:
            return rows[key]
        stubs = {} if held is None else held.stubs
        if lean:
            if key not in stubs:
                stubs[key] = found = self._read_model.stub(key)
                if found is not None:
                    stubs.setdefault(str(found["id"]), found)  # named by UUID or alias, read again by its key
            return stubs[key]
        rows[key] = self._read_model.task(key)
        return rows[key]

    def _lean(self, key: str) -> Mapping[str, Any] | None:
        return self._row(key, lean=True)

    def pinned(self) -> AbstractContextManager[None]:
        """Within the block this thread's reads share one connection, for a read of one task: it asks for no row again,
        so none is held and no position is read to tell whether a held one is stale."""
        return self._read_model.pinned()

    @contextmanager
    def pinned_rows(self, ids: Collection[str] = ()) -> Iterator[None]:
        """Within the block this thread loads each task's row from the read model once, for a pass that asks for the same
        rows again and again, and its reads share one connection. `repin` drops them when the read model moved, so a row
        is never older than the position the pass last saw. The rows of `ids` stored under those names are loaded
        together on entry, and each task's links are read once, until `relinked` or `repin` drops them."""
        if getattr(self._rows, "held", None) is not None:
            yield
            return
        with self._read_model.pinned():
            self._rows.held = _Held(self._read_model.position(), dict(self._read_model.tasks(ids)) if ids else {})
            try:
                yield
            finally:
                self._rows.held = None

    def hold_rows(self, ids: Collection[str]) -> None:
        """Within `pinned_rows`, read together what `task`, `is_open` and `finished` answer for each of `ids` not yet
        held: its row, its links and whether it is ready and has ended. The reads are as many however many ids there
        are; of an id that names no stored row only whether it has ended is held."""
        held: _Held | None = getattr(self._rows, "held", None)
        # `given_rows` holds no position: a write there changes what these would answer, and `one_answer` names no list
        if held is None or held.position is None:
            return
        if not (wanted := [each for each in dict.fromkeys(ids) if each not in held.ended]):
            return
        if unread := [each for each in wanted if each not in held.rows]:
            held.rows.update(self._read_model.tasks(unread))
        rows = {each: row for each in wanted if (row := held.rows.get(each)) is not None}
        links = self._pull_links(list(rows.values()))
        held.links.update({each: links.get(str(row["id"]), []) for each, row in rows.items()})
        ready = self._read_model.ready_among(rows)
        held.ready.update({each: each in ready for each in rows})
        ended = set(self.finished(wanted))
        held.ended.update({each: each in ended for each in wanted})

    @contextmanager
    def given_rows(self, rows: Mapping[str, Mapping[str, Any]]) -> Generator[None]:
        """Within the block this thread answers each task of `rows` from the row given, for a write that has read it
        already; every other row is loaded once, as in `pinned_rows`, with no connection held, since a write takes its
        own, and no position read. `repin` drops them all."""
        if getattr(self._rows, "held", None) is not None:
            yield
            return
        self._rows.held = _Held(None, dict(rows))
        try:
            yield
        finally:
            self._rows.held = None

    @contextmanager
    def one_answer(self) -> Generator[None]:
        """Within the block this thread's reads share one connection and load each task's row once, for one answer about
        one task: it is over before a held row could matter, so it reads no position to tell a stale one by."""
        with self.pinned(), self.given_rows({}):
            yield

    def repin(self) -> bool:
        """Within `pinned_rows`, forget the rows held when the read model has moved since they were loaded, and say
        whether it forgot them."""
        if (held := getattr(self._rows, "held", None)) is None or held.position == (
            position := self._read_model.position()
        ):
            return False
        self._rows.held = _Held(position)
        return True

    def _found(
        self, task_id: str, load: Callable[[str], Mapping[str, Any] | None] | None = None
    ) -> tuple[str, Mapping[str, Any] | None]:
        """The key the read model holds `task_id` under, with its row: its own key, else the id it was renamed to. A
        task renamed on disk keeps its old row until its stream is rewritten, so both spellings must find it; an archived
        row yields to the live row the id was renamed to."""
        candidates = (task_id, self._aliases.get(task_id))
        rows = {key: (load or self._row)(key) for key in candidates if key}
        held = [key for key, row in rows.items() if row is not None]
        live = [key for key in held if rows[key]["archived_on"] is None]
        key = next(iter(live or held), task_id)
        if (row := rows.get(key)) is not None and str(row["id"]) != key:
            key = str(row["id"])  # a UUID or alias the read model resolved: draw it under the task's own key
        return key, row

    def _read_model_moves(self, summary: Mapping[str, Any]) -> dict:
        """The moves a read-model Task offers: the Board machine's out of its lane, a done Task's reopen among them."""
        return self._lane_moves.get(summary["state_key"], {})

    def _guarded(self, task_id: str, moves: Mapping[str, dict]) -> dict[str, dict]:
        """`moves` with each one the board's rules refuse for the task as its file stands now marked refused."""
        standing = self._standing(task_id, moves.keys())
        return {
            lane: move if (refused := standing.get(lane)) is None else {**move, **refused}
            for lane, move in moves.items()
        }

    def _read_model_readable(self, summary: Mapping[str, Any]) -> dict[str, str]:
        """The verdict of the board's `readable` rules on an open task's description, which a done task never carries."""
        done = self._roles.has(Role.DONE, summary["state_key"])
        return {"readable": "" if done else self._readable(summary, summary["description"])}

    def _read_model_task(
        self, task_id: str, lean: bool = False, row: Mapping[str, Any] | None = None, settled_done: bool = False
    ) -> dict | None:
        row = row or self._read_model.task(task_id)
        if row is None or (
            row["archived_on"] is not None and not (settled_done and self._roles.has(Role.DONE, row["state_key"]))
        ):
            return None
        row = {**row, "assignee": row["holder"]}
        held: _Held | None = getattr(self._rows, "held", None)
        ready = None if held is None else held.ready.get(task_id)
        if ready is None:
            ready = bool(self._read_model.ready(row["state_key"], task_id))
        links = None if held is None else held.links.get(task_id)
        if links is None:
            links = self._pull_links([row]).get(task_id, [])
            if held is not None:
                held.links[task_id] = links
        moves = self._read_model_moves(row)
        task = summary_task(row, ready, moves if lean else self._guarded(task_id, moves), self._default_profiles)
        if task["state"] != self._roles.meant(Role.WORKING) or not task["assignee"]:
            task["awaiting"] = None  # only a held working task awaits, whatever its memory still holds
        detail = read_model_detail(row, self._roles.meant(Role.ATTENTION), links)
        task = task | detail | {"final_summary": row["final_summary"], "references": list(row["references"])}
        return task if lean else task | self._read_model_readable(row)

    def follow_read_model(self, limit: int = 1000, *, states_only: bool = False) -> int:
        """Publish a `task` delta for each Task the read model changed since the last call, an archived one as gone, each
        carrying the count archived today, the row's version and a digest of its actor memory, and return how many; each write is followed by a call, so a page open on `tasks` sees the change.

        With `states_only` each delta carries the task the summary alone draws (its state and labels, no moves, readable
        verdict, activity or count), which the one query of the pass reads: a follower that asks nothing more of a
        Task, as the Scheduler's loop does, costs no judging of the board's rules."""
        changed = self._read_model.since(self._followed, limit)
        archived_today = (
            self._read_model.archived_since(self.day_start(self._clock())) if changed and not states_only else None
        )
        for summary in changed:
            for alias in summary["aliases"]:
                self.alias(alias, summary["id"])
            if states_only:
                archived = summary["archived_on"] is not None
                task = None if archived else summary_task(summary, False, {}, self._default_profiles)
                self._publish("task", {"id": summary["id"], "agent": task, "settled": None, "archived_today": None})
                continue
            task_id, settled = summary["id"], None
            if summary["archived_on"] is not None:
                settled = self.settled(task_id).get(task_id)
                known = task_id in self._gone  # a task the page already lacks, edited with nothing settled to draw
                self._gone.add(task_id)
                if known and settled is None:
                    continue
            else:
                self._gone.discard(task_id)
            task = None if summary["archived_on"] is not None else self._read_model_task(task_id)
            if task and task["state"] == self._roles.resting_end:
                task = done_dot(task)
            elif task:
                task = self._active(task)
            self._publish(
                "task",
                {
                    "id": summary["id"],
                    "agent": task,
                    "settled": settled,
                    "archived_today": archived_today,
                    "version": summary["version"],
                    "memory": _memory_digest(summary["actor_memory"]),
                },
            )
        if changed:
            self._followed = changed[-1]["seq"]
        return len(changed)

    def held(self, task_id: str, *, lean: bool = False) -> dict | None:
        """The open Board task as `task` has it, `lean` as there, or a settled Done one, which a reopen reaches. A held
        working task carries its holder's `session_activity`, as a list of cards does."""
        key, row = self._found(task_id)
        task = None if row is None else self._read_model_task(key, lean, row, settled_done=True)
        return task if task is None or lean else self._active(task)

    def recorded_assignee(self, task_id: str) -> str:
        """The Assignee the task actor last wrote on the task, empty with none: what its next write compares against."""
        _, row = self._found(task_id)
        return "" if row is None else row["assignee"]

    def stored_row(self, task_id: str) -> Mapping[str, Any] | None:
        """The task's row, every field of it, some of which the Task drawn from it leaves out; None where none."""
        return self._found(task_id)[1]

    def held_fields(self, task_id: str) -> dict | None:
        """The `state`, `assignee`, `dependencies` and `archived` of the task's row, None where the Board holds none, read
        from its stub: a walk over other tasks reads no criteria or comments of theirs."""
        _, row = self._found(task_id, self._lean)
        if row is None:
            return None
        return {
            "state": row["state_key"],
            "assignee": row["holder"],
            "dependencies": list(row["dependencies"]),
            "archived": row["archived_on"] is not None,
        }

    def _held_stub(self, task_id: str) -> tuple[str, Mapping[str, Any] | None]:
        key, row = self._found(task_id, self._lean)
        lacked = row is None or row["archived"]
        return key, None if lacked else row

    def lane_moves(self) -> Mapping[str, Mapping[str, dict]]:
        """The moves the Board machine declares out of each lane, judged for no task."""
        return self._lane_moves

    def moves_of(self, task_id: str) -> dict[str, dict]:
        """The moves `held`'s answer carries, judged without building the rest of the card."""
        key, row = self._held_stub(task_id)
        return {} if row is None else self._guarded(key, self._read_model_moves(row))

    def named(self, task_id: str) -> dict | None:
        """`held`'s answer for a read that draws nothing of the card: the task's id alone, none for a task `held` lacks."""
        row = self._held_stub(task_id)[1]
        return None if row is None else {"id": str(row["id"])}

    def current_id(self, task_id: str) -> str:
        """The id the task answers to now: `task_id` itself unless a rename gave the task another or it is the task's UUID."""
        if (named := self._aliases.get(task_id)) is not None:
            return named
        return (self._read_model.resolve(task_id) if _UUID.fullmatch(task_id) else None) or task_id

    def is_open(self, task_id: str) -> bool:
        """Whether `held` finds the task, without building the moves and standing verdicts (one read of the task's file
        for each lane) that its answer carries."""
        row = self._found(task_id)[1]
        return row is not None and not row["archived"]

    def finished(self, ids: Collection[str]) -> list[str]:
        """The ids among `ids` a dependency no longer waits on, in their order: each task archived or ended however long ago,
        read under the id a rename gave it, in any case, in one read; an id the Board does not hold still waits."""
        held: _Held | None = getattr(self._rows, "held", None)
        ended = {} if held is None else held.ended
        current = {
            task_id: self._aliases.get(task_id) or self._aliases.get(task_id.upper(), task_id)
            for task_id in ids
            if task_id not in ended
        }
        named = {name for key in current.values() for name in (key, key.upper(), key.lower())}
        done = {task_id.upper() for task_id in self._read_model.finished(named)} if named else set()
        read = {task_id: key.upper() in done for task_id, key in current.items()}
        return [task_id for task_id in dict.fromkeys(ids) if ended.get(task_id, read.get(task_id))]

    def filed_under(self, source_prefix: str, ids: Collection[str]) -> set[str]:
        """The ids among `ids` of Tasks filed under a source opening with `source_prefix`, in one read."""
        return self._read_model.filed_under(source_prefix, ids)

    def done_with_source(self, source: str) -> list[str]:
        """The ids of the Done tasks filed under `source`, archived or not, in id order: where a failure's owner, done,
        is found once the board lists no Done task."""
        return self._read_model.done_with_source(source, self._roles.resting_end)

    def citing(self, ref: str, any_case: bool = False) -> list[str]:
        """The ids of open tasks with a `delivers` or `cites` link to the change `ref`, in id order."""
        return self._read_model.citing(ref, any_case)

    def linking(self, ref: str) -> list[str]:
        """The ids of tasks, archived or not, with a `delivers` or `cites` link to the change `ref`, in id order."""
        return self._read_model.linking(ref)

    def citers(self, refs: Collection[str], done: str | None = None) -> list[str]:
        """The ids of tasks with a `cites` link to any of `refs`, archived or not, less those in the `done` lane."""
        return self._read_model.citers(refs, done)

    def cited(self, task_id: str) -> list[str]:
        """The pages of the pull requests the task has a `delivers` or `cites` link to, open or settled; none for a task the Board does not hold."""
        return [url for _, url in self._links(task_id)]

    def stored_prs(self, ids: Collection[str]) -> dict[str, list[dict[str, Any]]]:
        """The pull requests each task's row holds: the scalar fields its card draws, as the pull store held them when its saves or the task's links last moved them."""
        return self._read_model.stored_prs(ids)

    def delivered(self, task_id: str) -> list[str]:
        """The pages of the pull requests the task has a `delivers` link to: the ones it ships through."""
        return [url for role, url in self._links(task_id) if role in DELIVERS]

    def work_pulls(self, task_id: str, held: bool) -> list[str]:
        """The pages of the pull requests that are the task's work: each it `delivers`, else, on a task `held` from Done
        until its merge, each it `cites` that no other open task delivers. A cited one moves no lane while a word
        criterion is open, which the caller judges."""
        if (own := self.delivered(task_id)) or not held or not self.cited(task_id):
            return own
        return [
            url
            for link in self.links(task_id)
            if link["role"] == TaskLinkRole.CITES
            and (url := link_url(self.changes, link["ref"]))
            and not any(url in self.delivered(other) for other in self.citing(link["ref"]))
        ]

    def links(self, task_id: str) -> list[dict[str, Any]]:
        """Every link the task holds, of any role, with who asked for it and when; none for a task the Board does not hold."""
        row = self._found(task_id, self._lean)[1]
        return [] if row is None else self._read_model.links(row["uuid"])

    def _links(self, task_id: str) -> list[tuple[str, str]]:
        held: _Held | None = getattr(self._rows, "held", None)
        read = {} if held is None else held.links  # within `pinned_rows`, each task's links are read once
        if task_id not in read:
            row = self._found(task_id, self._lean)[1]
            read[task_id] = [] if row is None else self._pull_links([row]).get(str(row["id"]), [])
        return read[task_id]

    def turned(self, task_id: str) -> None:
        """Tell the feed the session holding the task moved, which moves no task row: the page gets the task again when
        its holder's `session_activity` state differs from the one the page was last sent, so a turn's start or end is
        drawn. The row alone decides that, so a turn that changes nothing builds no task."""
        row = self._found(task_id)[1]
        if (
            row is None
            or row["archived_on"] is not None
            or not self._roles.has(Role.WORKING, row["state_key"])
            or not row["holder"]
        ):
            return
        activity = self._activity(row["holder"], self.continuation(str(row["id"])))
        if self._turned.get(str(row["id"])) == activity.get("state"):
            return
        if (task := self.task(task_id)) is not None:
            self._publish(
                "task", {"id": task["id"], "agent": self._active(task), "settled": None, "archived_today": None}
            )

    def redraw(self, task_id: str) -> None:
        """Publish the Task again, where something its card draws changed that moves no task row; a Done one stays as
        its dot."""
        if (task := self.held(task_id)) is not None and task["state"] != self._roles.resting_end:
            self._publish("task", {"id": task["id"], "agent": task, "settled": None, "archived_today": None})

    def relinked(self, task_id: str) -> None:
        """Tell the feed a link of the task was written or removed, which moves no task row: the page gets the task again."""
        if (held := getattr(self._rows, "held", None)) is not None:
            held.links.clear()
        self.redraw(task_id)
        self._open_index.touch(task_id)
        for listener in self._relink_listeners:
            listener(task_id)

    def on_relinked(self, listener: Callable[[str], None]) -> None:
        """Call `listener` with the task's id after each `relinked`: the pull request projection and the task actor read a task's pull requests from its links."""
        self._relink_listeners.append(listener)

    def open_tasks(self, reads: Collection[str] = CARD_READS) -> list[dict]:
        """Every open Board task as the page draws it, drawn from only what `reads` names (`listed`), read from the read
        model on each call."""
        return self.listed(reads)

    def scheduled_tasks(self) -> list[dict]:
        """Every open Board task as the scheduler reads it (`INDEX_READS`), from the index the read model's changes keep
        current, so it costs the change since the last call, not the board; within this thread's `one_read` the list that
        read took."""
        if (held := getattr(self._pinned, "tasks", None)) is not None:
            return list(held)
        return self._open_index.tasks()

    def open_incidents(self) -> list[dict]:
        """Each open task recording an incident that is not Done, as the scheduler reads it with the incident's record
        under `incident`: the task actor keeps the record in the owner's memory, and the owner's Done closes the incident."""
        return [
            {**card, "incident": scope}
            for card in self.scheduled_tasks()
            if INCIDENT_LABEL in card["labels"]
            and card["state"] != self._roles.resting_end
            and (scope := ((self._row(card["id"]) or {}).get("actor_memory") or {}).get(INCIDENT_LABEL))
        ]

    @contextmanager
    def one_read(self) -> Generator[None]:
        """Within the block this thread's `scheduled_tasks` takes the list once, for a caller that asks for it a dozen
        times to compose one answer. The pinned list ends with the block."""
        if getattr(self._pinned, "tasks", None) is not None:
            yield
            return
        self._pinned.tasks = self._open_index.tasks()
        try:
            yield
        finally:
            self._pinned.tasks = None

    def is_done(self, task_id: str) -> bool:
        """Whether the task is done: completed, or in the done lane; a task the Board does not hold is not."""
        row = self._found(task_id, self._lean)[1]
        return row is not None and self._roles.has(Role.DONE, row["state_key"])

    def is_archived(self, task_id: str) -> bool:
        """Whether the Board holds the task as archived, a Done one included: it left the lanes by archive."""
        row = self._found(task_id, self._lean)[1]
        return row is not None and row["archived_on"] is not None

    def locate(self, token: str) -> tuple[str, bool, bool, float | None]:
        """The key the task a key, UUID or alias names answers to now, then what `placement` gives, from one lookup of its row."""
        return self._located(token, self._lean)

    def locate_many(self, tokens: Collection[str]) -> dict[str, tuple[str, bool, bool, float | None]]:
        """`locate` of each of `tokens`, their rows read together: as many statements however many."""
        if not tokens:
            return {}
        names = {*tokens, *(alias for token in tokens if (alias := self._aliases.get(token)))}
        places = self._read_model.places(names)
        return {token: self._located(token, places.get) for token in tokens}

    def _located(
        self, token: str, load: Callable[[str], Mapping[str, Any] | None]
    ) -> tuple[str, bool, bool, float | None]:
        key, row = self._found(token, load)
        if row is None:
            return key, False, False, None
        return key, not row["archived"], bool(row["archived"]), row["updated_on"]

    def lane_of(self, token: str) -> tuple[str, str | None]:
        """The key the task a key, UUID or alias names answers to now, and the lane it is in, an archived one too; no lane
        for a task the Board does not hold."""
        key, row = self._found(token, self._lean)
        return key, None if row is None else row["state_key"] or ""

    def placement(self, task_id: str) -> tuple[bool, bool, float | None]:
        """Whether the task is open, whether it is archived, and when the read model last changed its row (for a
        settled Done task, when it entered Done), from one lookup of its row. The last is None without a row."""
        return self.locate(task_id)[1:]

    def cell_fields(self, key: str) -> dict[str, Any]:
        """The `kind`, `size` and `labels` of the task keyed `key`, which place it in its spend cell: off the row this
        thread already holds within `pinned_rows`."""
        row = self._lean(key)
        return {} if row is None else {name: row[name] for name in ("kind", "size", "labels")}

    def titled(self, ids: Collection[str] | None = None) -> dict[str, dict]:
        """Every Board task's `title`, `labels` and `milestone`, open, cold or settled, by id; a settled task
        saved before its labels were kept has none, and a cold done task has them from the scan after a restart. With a
        read model's query answers, archived Tasks included; `ids` limits them to those tasks."""
        return self._read_model.titled(ids)

    def open_keys(self) -> set[str]:
        """The keys of the open Tasks: unarchived, outside the done lane and in no end state."""
        return self._read_model.open_keys(self._roles.resting_end)

    def event_row(self, event_id: str) -> str | None:
        """The row id of the machine event appended as `event_id`; None for one the log keeps no history of."""
        return self._read_model.event_row(event_id)

    def task_events(
        self, task: str, machine: str | None = None
    ) -> dict[str, list[tuple[str, str | None, datetime, str, str | None]]]:
        """Every event the log holds of `task` (`machine`: that one's alone), by machine and oldest first, as (event, state
        it left the task in, when, id, actor)."""
        return self._read_model.task_events(task, machine)

    def machine_tasks(self, flow: str, since: float | None = None) -> list[dict]:
        """Every task as `flow`'s machine last placed it, and at or after `since` when given, as the snapshot draws it,
        read from `machine_tasks`; none for a machine the feed does not draw."""
        if since is None:
            return self._read_model.machine_tasks(flow, since)
        return self._machine_index.window(flow, since)

    def ended_in(self, flow: str, lane: str | None) -> set[str]:
        """The tasks in `lane` whose session record, `flow`'s machine, places them `ended`: no process runs for each."""
        held = [task["id"] for task in self.scheduled_tasks() if task["state"] == lane]
        return {key for key, task in self._read_model.machine_agents(flow, held).items() if task["state"] == "ended"}

    def machine_task_ids(self, flow: str) -> list[str]:
        """The ids of the tasks `machine_tasks` holds for `flow`, read without their records."""
        return self._read_model.machine_task_ids(flow)

    def keeps(self) -> tuple[Keep, ...]:
        """How each view keeps a Done card, as Admin sets it now."""
        return tuple(self._keeps())

    def day_start(self, at: float) -> float:
        """The midnight that opened the board's day `at` falls in."""
        return local_midnight(at, self.zone)

    def done_since(self, now: float | None = None) -> float:
        """The earliest finish a Done card counts from at `now`: the longest keep of any view, as the views each draw
        what they keep from what the snapshot holds. An open task has no such bound."""
        at = self._clock() if now is None else now
        return min((keep.since(at, self.zone) for keep in self._keeps()), default=Keep().since(at, self.zone))

    def machine_task(self, flow: str, task_id: str) -> dict | None:
        """The task as `flow`'s machine last placed it, or None when it has not been placed there."""
        # outside a `one_read` a caller sees its own write, which the follower has not heard yet
        if getattr(self._pinned, "tasks", None) is None:
            return self._read_model.machine_task(flow, task_id)
        return self._machine_index.task(flow, task_id)

    def follow_machines(self) -> None:
        """Hold the machine rows read, as the caller now passes `hold_machine_row` every row an event places."""
        self._machine_index.follow()

    def hold_machine_row(self, flow: str, task_id: str, task: dict | None) -> None:
        """Keep the row `flow`'s machine now has for `task_id`, None when it has none."""
        self._machine_index.hold(flow, task_id, task)

    def publish_move(self, flow: str, task: dict) -> None:
        """Publish one machine row the Board child folded as a `move` delta; the feed places nothing itself."""
        with self._lock:
            self._publish("move", {"machine": flow, "id": task["id"], "agent": {**task, "model": task["model"] or ""}})

    def await_stream(self) -> None:
        """Say the stream has not been reached yet, so a page shows that instead of an empty Board."""
        with self._lock:
            self._awaiting = True

    def wait_replayed(self, timeout: float | None = None) -> bool:
        """Block until the stream has been read up to where it stood at the start, or `timeout` seconds pass, and say
        whether it has; at once for a feed that reads none."""
        # adr-exempt: handshake
        return self.ready.wait(timeout) if self._awaiting else True
