"""The runs of policy actions: opened before an action, closed once it ends, and read newest first."""

from collections.abc import Collection, Sequence
from operator import eq, ge, gt, le, lt
from typing import Any
from uuid import uuid4

from sqlalchemy import ColumnElement, Engine, and_, func, or_, select

from starpulse.contracts.requests.filters import Term
from starpulse.contracts.values.store_values import ActionOutcome
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.schema import fixed_sql
from starpulse.event_log.schema.tables import action_runs

__all__ = ["ACTOR_FAULT", "ActionRuns"]

#: The kind of the failed run that keeps a task actor fault.
ACTOR_FAULT = "actor_fault"

#: The column each field of a filter compares.
_FIELDS = {
    "taskId": action_runs.c.task_id,
    "policy": action_runs.c.policy,
    "rule": action_runs.c.rule,
    "kind": action_runs.c.kind,
    "outcome": action_runs.c.outcome,
    "startedOn": action_runs.c.started_on,
}
_COMPARED = {"=": eq, "<": lt, ">": gt, "<=": le, ">=": ge}
#: The kind whose run stays `waiting` after its action returned, until the start it asked for is made or fails.
_START = "launch"
#: The kinds whose run stays `waiting` until a settle, which a restart does not lose.
SETTLE_KINDS = ("sleep", "wake")
#: The kinds whose run waits while the operator's last message keeps a session, which a restart does not lose either.
HELD_KINDS = ("stop", "remove_workspace")
#: The task record's faults as fixed SQL.
_FAULTS = (
    f'SELECT "reason", "started_on" FROM "{action_runs.name}" '
    f'WHERE "task_id" = {task_uuid.stored_sql(":task")} AND "kind" = :kind ORDER BY "id"'
)


def _matches(term: Term) -> ColumnElement[bool]:
    column = _FIELDS[term.field]
    if term.field == "taskId":  # a task is named by its key or its UUID
        term = term._replace(value=task_uuid.of(term.value))
    if term.op == "!=":  # a run naming no task is not the one named
        return column.is_distinct_from(term.value)
    if term.op == ":":
        return func.instr(column, term.value) > 0
    return _COMPARED[term.op](column, term.value)


class ActionRuns:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def open(
        self, *, key: str, task_id: str | None, policy: str, version: str, rule: str, kind: str, depth: int
    ) -> str | None:
        """The id of the run `key` names, kept waiting; None when it ended, so its action is not taken again."""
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

    def fail(self, task: str, kind: str, reason: str) -> None:
        """Keep a failed run of `kind` on the task keyed `task`, of no policy, for a failure no action made."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic
        from starpulse.event_log.writer.writes import KeepFailedRun  # noqa: PLC0415 -- loading a board loads no pydantic

        client.write(self._engine, KeepFailedRun(key=f"{kind}:{uuid4()}", task=task, kind=kind, reason=reason))

    def actor_faults(self, task: str) -> list[dict[str, Any]]:
        """The `reason` and `startedOn` of each task actor fault kept on the task `task` names, oldest first."""
        with self._engine.connect() as db:
            found = db.exec_driver_sql(_FAULTS, {"task": task, "kind": ACTOR_FAULT}).mappings()
            rows = [fixed_sql.decode(action_runs, row) for row in found]
        return [{"reason": row["reason"], "startedOn": row["started_on"]} for row in rows]

    def waiting(self, task: str, *kinds: str) -> dict[str, list[str]]:
        """The waiting runs of `kinds` on the task `task` names, by kind."""
        query = select(action_runs.c.kind, action_runs.c.id).where(
            action_runs.c.outcome == ActionOutcome.WAITING,
            action_runs.c.kind.in_(kinds),
            action_runs.c.task_id == task_uuid.of(task),
        )
        found: dict[str, list[str]] = {}
        with self._engine.connect() as db:
            for kind, run in db.execute(query):
                found.setdefault(kind, []).append(run)
        return found

    def waiting_starts(self, task: str) -> list[str]:
        """The runs that wait on a start of the task `task` names."""
        return self.waiting(task, _START).get(_START, [])

    def waiting_but(self, resent: Collection[str]) -> list[str]:
        """Every waiting run a restart cuts off: not those on a settle or a kept session, nor on the start of a task `resent` names by key."""
        key = task_uuid.key_of(action_runs.c.task_id).label("task")
        query = select(action_runs.c.id, action_runs.c.kind, key).where(
            action_runs.c.kind.not_in(SETTLE_KINDS + HELD_KINDS)
        )
        with self._engine.connect() as db:
            found = db.execute(query.where(action_runs.c.outcome == ActionOutcome.WAITING)).all()
        return [run.id for run in found if not (run.kind == _START and run.task in resent)]

    def page(self, groups: Sequence[Sequence[Term]], after: str | None, size: int) -> tuple[list[dict[str, Any]], int]:
        """Up to `size` runs that meet `groups`, newest first, starting past the run `after`, and how many meet them."""
        kept = and_(True, *(or_(*map(_matches, group)) for group in groups))
        query = select(action_runs).where(kept).order_by(action_runs.c.id.desc()).limit(size)
        if after:
            query = query.where(action_runs.c.id < after)  # ids are UUIDv7s, so the newest run has the greatest
        with self._engine.connect() as db:
            total = db.execute(select(func.count()).select_from(action_runs).where(kept)).scalar_one()
            return [dict(row) for row in db.execute(query).mappings()], total
