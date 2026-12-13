"""The pushed jobs kept in the store (`tables.jobs`), as the Jobs view draws each: `<instance>/<name>`, or a bare name."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import Engine, and_, delete, or_, select
from sqlalchemy.dialects import sqlite

from starpulse.event_log.tables import jobs

_COLUMNS = {
    "status": "status",
    "runId": "run_id",
    "startedAt": "started_at",
    "finishedAt": "finished_at",
    "steps": "steps",
}


def _split(key: str) -> tuple[str, str]:
    """The instance and name of a job's key: an instance name holds no `/`, a workflow name may."""
    instance, slash, name = key.partition("/")
    return (instance, name) if slash else ("", key)


class Jobs:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def load(self) -> dict[str, dict[str, Any]]:
        """Each kept job by its key, drawn as a job with no schedule, statistics or rerun safety: a push reports none."""
        with self._engine.connect() as db:
            rows = db.execute(select(jobs)).mappings().all()
        kept: dict[str, dict[str, Any]] = {}
        for row in rows:
            key = f"{row['instance']}/{row['name']}" if row["instance"] else row["name"]
            job = {field: row[column] for field, column in _COLUMNS.items()}
            kept[key] = {"name": key, **job, "schedule": [], "stats": None, "rerun": None}
        return kept

    def save(self, dags: Mapping[str, Mapping[str, Any]]) -> None:
        """Keep `dags` as the pushed jobs, in one transaction: each upserted on its instance and name, the rest deleted."""
        keys = {_split(key): dag for key, dag in dags.items()}
        with self._engine.begin() as db:
            gone = [and_(jobs.c.instance == i, jobs.c.name == n) for i, n in self._keys(db) - set(keys)]
            if gone:
                db.execute(delete(jobs).where(or_(*gone)))
            for (instance, name), dag in keys.items():
                values = {column: dag[field] for field, column in _COLUMNS.items()}
                insert = sqlite.insert(jobs).values(instance=instance, name=name, **values)
                db.execute(insert.on_conflict_do_update(index_elements=["instance", "name"], set_=values))

    @staticmethod
    def _keys(db: Any) -> set[tuple[str, str]]:
        return {(row.instance, row.name) for row in db.execute(select(jobs.c.instance, jobs.c.name))}
