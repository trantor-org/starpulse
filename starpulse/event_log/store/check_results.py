"""The `check_results` rows: what policy commands printed, and which of them still counts."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Engine, and_, func, select

from starpulse.contracts.values.store_values import CheckVerdict
from starpulse.event_log.schema.tables import check_results, pull_requests
from starpulse.event_log.writer import client


class CheckResults:
    """The check results of the store at `engine`."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def keep(self, rows: Sequence[dict[str, Any]], dropped: Sequence[str] = (), *, depth: int | None = None) -> None:
        """Write each of `rows` (`writes.CheckResultRow`) under its id, and delete the `dropped` ones. With `depth`, the
        policy actions behind them, they record a result, which raises its moment; None for rows a run has yet to fill."""
        from starpulse.event_log.writer.writes import KeepCheckResults  # noqa: PLC0415 -- a board loads no pydantic

        write = KeepCheckResults.model_validate({"rows": list(rows), "dropped": list(dropped), "depth": depth})
        client.write(self._engine, write)

    def current_of(self, task_id: str, repo: str, number: int, name: str) -> str | None:
        """The verdict that counts of the result `name` of the task `task_id` for the pull request: the newest one, while
        it is for the pull request's head; None when none counts."""
        row, pull = check_results.c, pull_requests.c
        query = (
            select(row.verdict, row.head_sha, pull.verdict["head"].as_string().label("head"))
            .join_from(check_results, pull_requests, pull.id == row.pull_request_id)
            .where(row.task_id == task_id, row.name == name, pull.repo == repo, pull.number == number)
            .order_by(row.id.desc())
            .limit(1)
        )
        with self._engine.connect() as db:
            newest = db.execute(query).first()
        return newest.verdict if newest and newest.head_sha is not None and newest.head_sha == newest.head else None

    def holding(self, details: str) -> list[list[dict[str, Any]]]:
        """The `ERROR` rows saying `details`, as `keep` takes them, those of one task and name together. A command reports
        only `PASS` or `FAIL`, so none of its rows is one, whatever it printed."""
        row, pull = check_results.c, pull_requests.c
        query = (
            select(row.id, row.task_id, row.name, row.verdict, row.head_sha, pull.repo, pull.number)
            .outerjoin_from(check_results, pull_requests, pull.id == row.pull_request_id)
            .where(row.details == details, row.verdict == CheckVerdict.ERROR)
            .order_by(row.id)
        )
        found: dict[tuple[str, str], list[dict[str, Any]]] = {}
        with self._engine.connect() as db:
            for each in db.execute(query):
                kept = {name: getattr(each, name) for name in ("id", "task_id", "name", "verdict", "head_sha")}
                kept["pull"] = None if each.repo is None else (each.repo, each.number)
                found.setdefault((each.task_id, each.name), []).append(kept)
        return list(found.values())

    def held_by(self, task_id: str, name: str) -> dict[tuple[str, int], str | None]:
        """The pull requests holding a result of `name` for the task `task_id`, by (repository, number), and the head
        each is at."""
        row, pull = check_results.c, pull_requests.c
        query = (
            select(pull.repo, pull.number, pull.verdict["head"].as_string().label("head"))
            .join_from(check_results, pull_requests, pull.id == row.pull_request_id)
            .where(row.task_id == task_id, row.name == name)
            .distinct()
        )
        with self._engine.connect() as db:
            return {(each.repo, each.number): each.head or None for each in db.execute(query)}

    def page(self, task_id: str, after: str, limit: int, *, detailed: bool = False) -> tuple[list[dict[str, Any]], int]:
        """Up to `limit` results of the task `task_id` written since the one `after`, "" for all, oldest first, and how
        many it has, each with its `details` only where `detailed`. `current` is whether a row counts: the newest of its
        name for its pull request, at its head."""
        row = check_results.c
        of_task = row.task_id == task_id
        newest = select(func.max(row.id)).where(of_task).group_by(row.pull_request_id, row.name)
        head = pull_requests.c.verdict["head"].as_string()
        current = and_(row.id.in_(newest), func.coalesce(row.head_sha == head, False)).label("current")
        query = (
            select(*(column for column in check_results.c if detailed or column.name != "details"), current)
            .outerjoin(pull_requests, pull_requests.c.id == row.pull_request_id)
            .where(of_task, row.id > after)
            .order_by(row.id)
            .limit(limit)
        )
        with self._engine.connect() as db:
            found = [dict(each) | {"current": bool(each["current"])} for each in db.execute(query).mappings()]
            total = db.execute(select(func.count()).select_from(check_results).where(of_task)).scalar_one()
        return found, total
