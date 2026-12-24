"""A native board's creates as the store's writer files them: the row, `TaskCreated` payload and guard inputs each task
leaves are composed here, and the writer checks, judges and stores them (`writes.CreateTasks`)."""

import json
import time
from collections.abc import Mapping
from typing import Any

from starpulse.board.adapters.native_record import _plain, _record_in, _Spelled, _typed
from starpulse.board.adapters.native_writes import _drafted, _Linker, _moved, _uncohorted
from starpulse.board.adapters.task_history import WRITER, TaskHistory, seed
from starpulse.board.adapters.task_view import TaskView
from starpulse.board.model.judge import Judge
from starpulse.board.model.writes import Written, chain_depth
from starpulse.contracts.writer import writer
from starpulse.event_log import held as held_reads
from starpulse.event_log.readmodel.fold import apply
from starpulse.event_log.store import EventStore, InvalidPayload, NewEvent, StoredEvent
from starpulse.machine_engine.model.state_roles import StateRoles

#: The columns of a folded row the writer draws itself.
_DRAWN = frozenset(
    {"id", "version", "created_on", "entered_on", "updated_on", "updated_by", "comments", "state", "state_id"}
    | {"state_key", "previous", "previous_id", "previous_key", "archived", "archived_on", "completed_on"}
)


class Filing:
    """The creates of one native board, composed for the writer and sent to it."""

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

    def routed(self) -> bool:
        """Whether this process sends the writes of the History's store to its writer."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic

        return (engine := self._history.engine) is not None and client.routes(engine.url.database)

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
            "", "task", "new", 1, "TaskCreated", time.time(), actor, WRITER, None, None, None, payload, 1, ""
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

    def file(self, title: str, details: Mapping[str, Any], actor: str, cohort: bool) -> Written | None:
        """One create of a caller in this process. None when no writer holds the store."""
        task = self.record(title, details, actor)
        if cohort and self._cohort and not task["milestone"]:
            return _uncohorted(title)
        if (answers := self.send([task], time.time())) is None:
            return None
        [answer] = answers
        if "refused" not in answer:
            return _moved(Written(True, answer["task"]), task["status"])
        said = str(answer.get("error") or f"{title}: the create was refused: {answer}")
        return Written(False, said, skill=answer.get("skill", ""))

    def send(
        self, tasks: list[dict[str, Any]], since: float, *, all_or_none: bool = False
    ) -> list[dict[str, Any]] | None:
        """What the writer answered for each of `tasks`, None when no writer holds the store. With `all_or_none` a
        refused one files none of them."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic
        from starpulse.event_log.writer.writes import CreateTasks  # noqa: PLC0415 -- same

        engine = self._history.engine
        assert engine is not None
        roles = self._roles
        board = self.board()
        blockable = (roles.ready, roles.waiting, roles.working, roles.review, roles.attention)
        write = CreateTasks(
            board=board,
            prefix=self._config.prefix,
            cohort_milestone=self._cohort,
            since=since,
            working=roles.working,
            blockable=[lane for lane in blockable if lane],
            tasks=tasks,
            all_or_none=all_or_none,
        )
        if (answer := client.send(engine.url.database, write)) is None:
            return None
        held_reads.drop(engine)
        self._view.release()
        return answer
