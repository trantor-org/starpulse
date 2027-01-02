"""A native board's creates: the row, `TaskCreated` payload and guard inputs each task leaves are composed here, and the
Board crate checks, judges and stores them (`writes.CreateTasks`), in the store's writer or, with none, in this process."""

import json
import logging
import time
from collections.abc import Mapping
from functools import partial
from typing import TYPE_CHECKING, Any

import _starpulse_board
from sqlalchemy.exc import SQLAlchemyError

from starpulse.board.adapters.native.record import _plain, _record_in, _Spelled, _typed
from starpulse.board.adapters.native.writes import _drafted, _Linker, _moved
from starpulse.board.adapters.task.history import WRITER, TaskHistory, seed
from starpulse.board.adapters.task.view import TaskView
from starpulse.board.model import lane_writes
from starpulse.board.model.judge import Judge
from starpulse.board.model.writes import Written, chain_depth
from starpulse.contracts.requests.writer import writer
from starpulse.contracts.values.state_values import Lane
from starpulse.event_log.database.pinned import writing
from starpulse.event_log.machines import held as held_reads
from starpulse.event_log.readmodel.fold import apply
from starpulse.event_log.store import EventStore, InvalidPayload, NewEvent, StoredEvent
from starpulse.machine_engine.model.state_roles import ATTENTION, READY, REVIEW, WAITING, WORKING, StateRoles

if TYPE_CHECKING:
    from starpulse.board.model.feed.shared import LaneRecorder
    from starpulse.event_log.writer.writes import CreateTasks

logger = logging.getLogger(__name__)

#: The columns of a folded row the writer draws itself.
_DRAWN = frozenset(
    {"id", "version", "created_on", "entered_on", "updated_on", "updated_by", "comments", "state", "state_id"}
    | {"state_key", "previous", "previous_id", "previous_key", "archived", "archived_on", "completed_on"}
)


class Filing:
    """The creates of one native board, composed for the Board crate and made by the writer or this process."""

    def __init__(
        self,
        history: TaskHistory,
        view: TaskView,
        config: Any,
        spelled: _Spelled,
        link: _Linker,
        guard: Judge,
        roles: StateRoles,
        cohort_milestone: bool,
    ) -> None:
        self._history, self._view, self._config, self._spelled, self._link = history, view, config, spelled, link
        self._guard, self._roles, self._cohort = guard, roles, cohort_milestone

    def draft(self, title: str, details: Mapping[str, Any], actor: str) -> dict[str, Any]:
        """The writer's record of the task `details` names: its `front`, `body`, `typed`, `row`, `seed`, `status` and
        `lane`, or why the details make none under `unfit`."""
        status = self._config.statuses[0]
        empty: dict[str, Any] = {"front": {}, "body": "", "typed": {}, "row": {}, "seed": {}}
        try:
            front, body = _drafted("", title, details, status, self._link, self._spelled)
            front, text = _plain(front), body.replace("\r\n", "\n")
            record = _record_in(front, text)
            payload = json.loads(json.dumps(seed(record, 0.0), default=str))  # a front matter date is a datetime
            EventStore.check([NewEvent("TaskCreated", payload, actor, WRITER)])
        except InvalidPayload as refusal:
            return empty | {"unfit": f"{title}: its History could not be appended to: {refusal}", "status": status}
        except ValueError as refusal:
            return empty | {"unfit": f"{title}: {refusal}", "status": status}
        created = StoredEvent(
            "", "task", Lane.NEW, 1, "TaskCreated", time.time(), actor, WRITER, None, None, None, payload, 1, ""
        )
        row = {key: value for key, value in apply(None, created).items() if key not in _DRAWN}
        status = str(front.get("status") or status)
        return {
            "unfit": "",
            "front": front,
            "body": text,
            "typed": _typed(record),
            "row": row,
            "seed": payload,
            "status": status,
        }

    def lane(self, status: str) -> str:
        """The key of the lane `status` names, else the status itself."""
        return self._roles.key_of(status) or status

    def board(self) -> dict[str, Any]:
        """The board's lanes, statuses and rules as the writer's `Config` takes them."""
        return self._guard.config()

    def record(self, title: str, details: Mapping[str, Any], actor: str) -> dict[str, Any]:
        """The writer's `NewTask` of `title`, as a caller with no session, claim, block or lane record sends it."""
        draft = self.draft(title, details, actor)
        status = draft.pop("status")
        return draft | {
            "title": title,
            "description": str(details.get("description") or "").replace("\r\n", "\n").strip(),  # as a create stores it
            "actor": actor,
            "by": writer() or actor,
            "created_by": str(details.get("created_by") or ""),
            "depth": str(chain_depth() or ""),
            "session": "",
            "filed": None,
            "repeats": None,
            "after": [],
            "claim": False,
            "holding": [],
            "barred": False,
            "milestone": str(details.get("milestone") or "").strip(),
            "dependencies": details.get("dependencies", []),
            "blocks": [],
            "status": status,
            "lane": self.lane(status),
            "who": None,
            "logged": False,
        }

    def judged(self, title: str, details: Mapping[str, Any], actor: str, guard: Judge) -> Written:
        """What `guard` says of the create `details` names, which takes no key and stores nothing."""
        record = self.record(title, details, actor)
        if record["unfit"]:
            return Written(False, record["unfit"])
        front = {**record["front"], "id": f"{self._config.prefix}-0"}
        return guard.verdict(None, front, record["body"], actor, typed=record["typed"])

    def file(self, title: str, details: Mapping[str, Any], actor: str, *, composed: bool = False) -> Written:
        """One create of a caller in this process, which names no one for its lane: a feed's recorder does. A task
        StarPulse `composed` itself is filed though the validation profile refuses it."""
        task = self.record(title, details, actor)
        try:
            [answer] = self.send([task], time.time(), composed=composed)
        except (OSError, SQLAlchemyError) as error:  # this caller takes a refusal for a store that cannot take it
            return Written(False, f"{title}: its History could not be appended to: {error}")
        if "refused" not in answer:
            return _moved(Written(True, answer["task"]), task["status"])
        said = str(answer.get("error") or f"{title}: the create was refused: {answer}")
        return Written(False, said, skill=answer.get("skill", ""))

    def send(
        self,
        tasks: list[dict[str, Any]],
        since: float,
        *,
        all_or_none: bool = False,
        lanes: LaneRecorder | None = None,
        composed: bool = False,
        again: bool = True,
    ) -> list[dict[str, Any]]:
        """What the Board crate answered for each of `tasks`, filed by the writer or, when none holds the store, here,
        each lane move then kept by `lanes`. With `all_or_none` a refused one files none of them.

        Each is checked against the validation profile first; one it refuses is answered `validation_profile` with its
        violations, unless `composed`, which only logs them. A profile that moves before the commit is checked `again`."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic
        from starpulse.event_log.writer.writes import CreateTasks  # noqa: PLC0415 -- same

        engine = self._history.engine
        assert engine is not None
        roles = self._roles
        board = self.board()
        blockable = (
            roles.meant(READY),
            roles.meant(WAITING),
            roles.meant(WORKING),
            roles.meant(REVIEW),
            roles.meant(ATTENTION),
        )
        revision, refused = self._refused(tasks)
        if composed:
            for at, answer in refused.items():
                logger.warning(
                    "%s is filed though the validation profile refuses it: %s", tasks[at]["title"], answer["error"]
                )
            refused = {}
        write = CreateTasks(
            board=board,
            prefix=self._config.prefix,
            cohort_milestone=self._cohort,
            since=since,
            profile_revision=revision,
            working=roles.meant(WORKING),
            blockable=[lane for lane in blockable if lane],
            # a refused one keeps its place, which a later create's `after` counts, and the Board crate files nothing of it
            tasks=[task | {"unfit": refused[at]["error"]} if at in refused else task for at, task in enumerate(tasks)],
            all_or_none=all_or_none,
        )
        try:
            if (answer := client.send(engine.url.database, write)) is None:
                answer = self._filed_here(write, lanes)
        except client.WriteInvalid as moved:
            if moved.code != "profile_moved" or not again:
                raise
            return self.send(tasks, since, all_or_none=all_or_none, lanes=lanes, composed=composed, again=False)
        held_reads.drop(engine)
        self._view.release()
        return [refused.get(at, filed) for at, filed in enumerate(answer)]

    def _refused(self, tasks: list[dict[str, Any]]) -> tuple[int, dict[int, dict[str, Any]]]:
        """The revision of the validation profile `tasks` are checked at, and the answer for each it refuses, by its
        place. A task an earlier send filed is not checked."""
        revision, judge = self._history.applied_profile()
        refused = {}
        for at, task in enumerate(tasks):
            if task["unfit"] or task["filed"] is not None:
                continue
            front = task["front"]  # what the create names, without the default the row takes for a field it leaves out
            sent = {"kind": front.get("kind"), "type": front.get("type"), "description": task["description"]}
            violations, why = judge(sent, None)
            if violations:
                refused[at] = {
                    "refused": "validation_profile",
                    "violations": violations,
                    "error": f"{task['title']}: {why}",
                }
        return revision, refused

    def _filed_here(self, write: CreateTasks, lanes: LaneRecorder | None) -> list[dict[str, Any]]:
        engine = self._history.engine
        assert engine is not None
        rules = self._guard.rules()  # read before the write opens: it may take a connection of its own
        with writing(engine) as db:

            def lane(event_id: str, task: str, status: str, at: float, actor: str, entry: str | None) -> None:
                if lanes is not None:
                    event = None if entry is None else json.loads(entry)
                    lanes.record_lane(event_id, task, status, at, event=event, actor=actor, connection=db)

            restate = partial(self._history.restate_phase, db)
            answers = json.loads(_starpulse_board.create_tasks(db, rules, write.model_dump_json(), restate, lane))
            if lanes is None and (recorder := lane_writes.recorder()) is not None:  # one create inside a feed's write
                for task, answer in zip(write.tasks, answers, strict=True):
                    if "refused" not in answer:
                        recorder(answer["task"], task["lane"], time.time(), str(task["row"].get("type") or ""))(db)
            return answers
