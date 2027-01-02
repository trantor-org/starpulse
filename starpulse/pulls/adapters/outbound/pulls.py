"""Pulls' reads of the pull request records: `PullStore`, the store that writes them (`event_log.tasks.pull_records`,
which a forge adapter extends too), and `StoredPulls`, which reads them for a process that does not write the store,
keeping none."""

import json
from collections.abc import Collection
from typing import Any

from sqlalchemy import Engine, select

from starpulse.event_log.database.pinned import connected
from starpulse.event_log.schema.tables import pull_requests
from starpulse.event_log.tasks.pull_records import PullStore, row_ids

__all__ = ["PullStore", "StoredPulls", "stored_head", "stored_updated_at"]

#: One statement answering one packed row: SQLite gives up Python's interpreter lock at each row it steps.
_CITED = (
    "SELECT json_group_array(json_array(held.repo, held.number, held.state, held.updated_on, json(held.verdict))) "
    f"FROM json_each(:keys) AS asked CROSS JOIN {pull_requests.name} AS held "
    "ON held.repo = asked.value ->> 0 AND held.number = asked.value ->> 1"
)
_OPEN_COUNTS = (
    "SELECT json_group_object(repo, open) FROM "
    f"(SELECT repo, sum(state = 'OPEN') AS open FROM {pull_requests.name} GROUP BY repo)"
)


class StoredPulls:
    """Pull request records read from the database at each call, none kept, for a reader of what another process
    saves. Each call runs one statement answering one row, and reads only what it names."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def cited(self, keys: Collection[tuple[str, int]]) -> dict[tuple[str, int], dict[str, Any]]:
        """The record of each (repository, number) of `keys` the database has, as `PullStore.cited` answers it."""
        if not keys:
            return {}
        with connected(self._engine) as db:
            packed = db.exec_driver_sql(_CITED, {"keys": json.dumps(list(keys))}).scalar_one()
        return {
            (repo, number): {
                "repo": repo,
                "number": number,
                "state": state,
                "updatedAt": updated,
                "verdict": verdict,
            }
            for repo, number, state, updated, verdict in json.loads(packed)
        }

    def ids(self, keys: Collection[tuple[str, int]]) -> dict[tuple[str, int], str]:
        """The id of the row of each (repository, number) of `keys` the database has."""
        return row_ids(self._engine, keys)

    def open_counts(self) -> dict[str, int]:
        """The open pull requests of each repository the database holds a record of, 0 for one with none."""
        with connected(self._engine) as db:
            return json.loads(db.exec_driver_sql(_OPEN_COUNTS).scalar_one())


def stored_head(engine: Engine, repo: str, number: int) -> str | None:
    """The head the database holds for `repo`'s pull request `number`, None when it holds none: read from the database,
    not a `PullStore`'s memory, which a save in another process leaves behind."""
    verdict = _stored(engine, pull_requests.c.verdict, repo, number)
    return None if verdict is None else verdict["head"]


def stored_updated_at(engine: Engine, repo: str, number: int) -> str | None:
    """The `updatedAt` the database holds for `repo`'s pull request `number`, None when it holds none, read as
    `stored_head` reads the head."""
    return _stored(engine, pull_requests.c.updated_on, repo, number)


def _stored(engine: Engine, column: Any, repo: str, number: int) -> Any:
    with engine.connect() as db:
        query = select(column).where(pull_requests.c.repo == repo, pull_requests.c.number == number)
        return db.execute(query).scalar()
