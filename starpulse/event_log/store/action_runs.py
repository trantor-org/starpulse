"""The action runs: one recorded fact for each action a binding ran."""

import time
from collections.abc import Mapping
from typing import Any, NamedTuple

from sqlalchemy import Engine, select
from sqlalchemy.dialects import sqlite

from starpulse.event_log.store.tables import action_runs

__all__ = ["ActionRun", "ActionRuns"]


class ActionRun(NamedTuple):
    source: str
    policy: str
    policy_version: str
    binding: str
    task: str
    hook: Mapping[str, Any]
    kind: str
    result: str
    reason: str | None = None


_COLUMNS = [action_runs.c[name] for name in ActionRun._fields]


class ActionRuns:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def record(self, run: ActionRun) -> None:
        """Keep `run`; a run of the same raise, policy and binding already kept stays as it is."""
        with self._engine.begin() as db:
            db.execute(sqlite.insert(action_runs).values(**run._asdict(), at=time.time()).on_conflict_do_nothing())

    def ran(self, source: str, policy: str, binding: str) -> bool:
        c = action_runs.c
        query = select(c.id).where(c.source == source, c.policy == policy, c.binding == binding)
        with self._engine.connect() as db:
            return db.execute(query).first() is not None

    def of(self, task: str) -> list[ActionRun]:
        """The runs on `task`, oldest first."""
        query = select(*_COLUMNS).where(action_runs.c.task == task).order_by(action_runs.c.at, action_runs.c.id)
        with self._engine.connect() as db:
            return [ActionRun(**row) for row in db.execute(query).mappings()]
