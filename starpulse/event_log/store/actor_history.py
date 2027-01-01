"""What the task actor did: each action kept before it runs, closed once it ends, and read newest first."""

from collections.abc import Collection, Sequence
from operator import eq, ge, gt, le, lt
from typing import Any
from uuid import uuid4

from sqlalchemy import ColumnElement, Engine, and_, func, or_, select

from starpulse.contracts.requests.filters import Term
from starpulse.contracts.values.store_values import ActionOutcome
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.schema import fixed_sql
from starpulse.event_log.schema.tables import actor_history

__all__ = ["ACTOR_FAULT", "ActorHistory"]

#: The kind of the failed entry that keeps a task actor fault.
ACTOR_FAULT = "actor_fault"

#: The column each field of a filter compares; `kind` is the name the deprecated `actionRuns` gives `action`.
_FIELDS = {
    "taskId": actor_history.c.task_id,
    "policy": actor_history.c.policy,
    "rule": actor_history.c.rule,
    "action": actor_history.c.kind,
    "kind": actor_history.c.kind,
    "outcome": actor_history.c.outcome,
    "startedOn": actor_history.c.started_on,
}
_COMPARED = {"=": eq, "<": lt, ">": gt, "<=": le, ">=": ge}
#: The kind whose entry stays `waiting` after its action returned, until the start it asked for is made or fails.
_START = "launch"
#: The kinds a start is made of, whose entry stays `waiting` while the start is held up.
_STARTS = (_START, "make_workspace")
#: The kinds whose entry stays `waiting` until a settle, which a restart does not lose.
SETTLE_KINDS = ("sleep", "wake")
#: The kinds whose entry waits while the operator's last message keeps a session, which a restart does not lose either.
HELD_KINDS = ("stop", "remove_workspace")
#: The task record's faults as fixed SQL.
_FAULTS = (
    f'SELECT "reason", "started_on" FROM "{actor_history.name}" '
    f'WHERE "task_id" = {task_uuid.stored_sql(":task")} AND "kind" = :kind ORDER BY "id"'
)


def _matches(term: Term) -> ColumnElement[bool]:
    column = _FIELDS[term.field]
    if term.field == "taskId":  # a task is named by its key or its UUID
        term = term._replace(value=task_uuid.of(term.value))
    if term.op == "!=":  # an entry naming no task is not the one named
        return column.is_distinct_from(term.value)
    if term.op == ":":
        return func.instr(column, term.value) > 0
    return _COMPARED[term.op](column, term.value)


class ActorHistory:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def open(
        self, *, key: str, task_id: str | None, policy: str, version: str, rule: str, kind: str, depth: int
    ) -> str | None:
        """The id of the entry `key` names, kept waiting; None when it ended, so its action is not taken again."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic
        from starpulse.event_log.writer.writes import OpenRun  # noqa: PLC0415 -- loading a board loads no pydantic

        named = {"key": key, "task_id": task_id, "policy": policy, "version": version, "rule": rule, "kind": kind}
        return client.write(self._engine, OpenRun(**named, depth=depth))

    def close(self, ids: Sequence[str], failed: str | None, note: str | None = None) -> list[dict[str, str]]:
        """End each of `ids` still waiting, as failed with the reason `failed`, else as done with `note`; answers the
        policy, rule and kind of each ended."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic
        from starpulse.event_log.writer.writes import CloseRuns  # noqa: PLC0415 -- loading a board loads no pydantic

        if not ids:
            return []
        outcome = ActionOutcome.DONE if failed is None else ActionOutcome.FAILED
        return client.write(self._engine, CloseRuns(ids=list(ids), outcome=outcome, reason=failed or note))

    def rules(self, ids: Sequence[str]) -> set[tuple[str, str]]:
        """The policy and rule of each of the entries `ids`."""
        query = select(actor_history.c.policy, actor_history.c.rule).where(actor_history.c.id.in_(ids))
        with self._engine.connect() as db:
            return {(row.policy, row.rule) for row in db.execute(query)}

    def drop(self, run: str) -> None:
        """Delete the entry `run` if it still waits, leaving no record of it."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic
        from starpulse.event_log.writer.writes import DiscardRun  # noqa: PLC0415 -- loading a board loads no pydantic

        client.write(self._engine, DiscardRun(id=run))

    def fail(self, task: str, kind: str, reason: str) -> None:
        """Keep a failed entry of `kind` on the task keyed `task`, of no policy, for a failure no action made."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic
        from starpulse.event_log.writer.writes import KeepFailedRun  # noqa: PLC0415 -- loading a board loads no pydantic

        client.write(self._engine, KeepFailedRun(key=f"{kind}:{uuid4()}", task=task, kind=kind, reason=reason))

    def actor_faults(self, task: str) -> list[dict[str, Any]]:
        """The `reason` and `startedOn` of each task actor fault kept on the task `task` names, oldest first."""
        with self._engine.connect() as db:
            found = db.exec_driver_sql(_FAULTS, {"task": task, "kind": ACTOR_FAULT}).mappings()
            rows = [fixed_sql.decode(actor_history, row) for row in found]
        return [{"reason": row["reason"], "startedOn": row["started_on"]} for row in rows]

    def waiting(self, task: str, *kinds: str) -> dict[str, list[str]]:
        """The waiting entries of `kinds` on the task `task` names, by kind."""
        query = select(actor_history.c.kind, actor_history.c.id).where(
            actor_history.c.outcome == ActionOutcome.WAITING,
            actor_history.c.kind.in_(kinds),
            actor_history.c.task_id == task_uuid.of(task),
        )
        found: dict[str, list[str]] = {}
        with self._engine.connect() as db:
            for kind, run in db.execute(query):
                found.setdefault(kind, []).append(run)
        return found

    def waiting_starts(self, task: str) -> list[str]:
        """The entries that wait on a start of the task `task` names."""
        return [run for runs in self.waiting(task, *_STARTS).values() for run in runs]

    def waiting_run(self, task_id: str, policy: str, rule: str, kind: str) -> str | None:
        """The entry of `rule` of `policy` that waits on the task `task_id` names, None for none."""
        query = select(actor_history.c.id).where(
            actor_history.c.outcome == ActionOutcome.WAITING,
            actor_history.c.task_id == task_uuid.of(task_id),
            actor_history.c.policy == policy,
            actor_history.c.rule == rule,
            actor_history.c.kind == kind,
        )
        with self._engine.connect() as db:
            return db.execute(query.limit(1)).scalar_one_or_none()

    def waiting_but(self, resent: Collection[str]) -> dict[str, str | None]:
        """Every waiting entry a restart cuts off, to the key of its task: not those on a settle or a kept session, nor
        on the start of a task `resent` names by key."""
        key = task_uuid.key_of(actor_history.c.task_id).label("task")
        query = select(actor_history.c.id, actor_history.c.kind, key).where(
            actor_history.c.kind.not_in(SETTLE_KINDS + HELD_KINDS)
        )
        with self._engine.connect() as db:
            found = db.execute(query.where(actor_history.c.outcome == ActionOutcome.WAITING)).all()
        return {run.id: run.task for run in found if not (run.kind == _START and run.task in resent)}

    def page(self, groups: Sequence[Sequence[Term]], after: str | None, size: int) -> tuple[list[dict[str, Any]], int]:
        """Up to `size` entries that meet `groups`, newest first, starting past the entry `after`, and how many meet them."""
        kept = and_(True, *(or_(*map(_matches, group)) for group in groups))
        query = select(actor_history).where(kept).order_by(actor_history.c.id.desc()).limit(size)
        if after:
            query = query.where(actor_history.c.id < after)  # ids are UUIDv7s, so the newest entry has the greatest
        with self._engine.connect() as db:
            total = db.execute(select(func.count()).select_from(actor_history).where(kept)).scalar_one()
            return [dict(row) for row in db.execute(query).mappings()], total
