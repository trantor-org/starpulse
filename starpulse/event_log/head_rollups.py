"""The rollup of a pull request's head the `pr-checks` events last published, read back from the pull request's row."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import Engine, select

from starpulse.event_log.tables import pull_requests

__all__ = ["last_rollup"]


def last_rollup(engine: Engine, _task: str, repository: str, number: int) -> Mapping[str, Any] | None:
    """The `{sha, state, check, at}` of the pull request's last rollup, `check` and `at` naming the required check that
    failed it again, else None."""
    query = select(pull_requests.c.rollup).where(pull_requests.c.repo == repository, pull_requests.c.number == number)
    with engine.connect() as db:
        stored = db.execute(query).scalar()
    if not stored:  # no row, or a row with no rollup (JSON null reads as None)
        return None
    return {"sha": stored["sha"], "state": stored["state"], "check": stored.get("check"), "at": stored.get("failed_at")}
