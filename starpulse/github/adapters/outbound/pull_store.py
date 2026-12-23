"""The GitHub adapter's pull request store: `PullStore` with the adapter's working values (per-check results, required
set, rollup, mergeability, changed files, CI trail) in `github_pulls`, beside the verdict record the pull store keeps.

A record read here is the whole one the adapter writes. Saving it keeps those values and publishes the verdict record
they amount to (`translated`) to the pull store, in one transaction. A record's `said` is the verdict the events
projected, None until one says something, and its `verdict` the one the pull store holds, which every reader judges."""

import json
from collections.abc import Mapping
from typing import Any

import _starpulse_pulls
from sqlalchemy import Engine, Select, select, tuple_

from starpulse.event_log.tables import github_pulls, pull_requests
from starpulse.event_log.writer.client import send
from starpulse.event_log.writer.writes import SavePulls
from starpulse.github.model.verdict import current
from starpulse.pulls.adapters.outbound.pulls import INSERTS, PullStore

__all__ = ["GitHubPulls", "check_standings", "last_standing"]

#: The working values a record always holds, and those one saved before they were kept may lack.
_FIELDS = (
    "isDraft",
    "mergeable",
    "baseRefName",
    "headRefOid",
    "body",
    "checks",
    "requiredChecks",
    "threads",
    "mergedAt",
    "mergeSha",
    "fetchedAt",
)
#: `said` is kept under the `verdict` key of `github_pulls.fields`.
_LATER = ("headRefName", "unresolvedThreads", "title", "rollup", "said")


def _of(repo: str, number: int) -> tuple[Any, Any]:
    return pull_requests.c.repo == repo, pull_requests.c.number == number


class GitHubPulls(PullStore):
    """Pull request records with GitHub's working values, for the processes that make GitHub's reads and writes."""

    def _query(self, detailed: bool) -> Select:
        columns = [pull_requests.c[name] for name in ("repo", "number", "state", "updated_on")]
        columns += [github_pulls.c.fields, *([github_pulls.c.detail] if detailed else [])]
        return select(*columns).join_from(pull_requests, github_pulls)

    def _record(self, row: Any) -> dict[str, Any]:
        identity = {"repo": row["repo"], "number": row["number"], "state": row["state"], "updatedAt": row["updated_on"]}
        fields = dict(row["fields"])
        said = fields.pop("verdict", None)
        return current(identity | fields | {"said": said, "detail": row.get("detail")})

    @staticmethod
    def _sent(record: Mapping[str, Any]) -> dict[str, Any]:
        """A record as Pulls' rules read it, the writer's and this process's alike."""
        return {
            "repo": record["repo"],
            "number": record["number"],
            "state": record["state"],
            "updatedAt": record["updatedAt"],
            "fields": {name: record[name] for name in _FIELDS} | {name: record.get(name) for name in _LATER},
            "detail": record.get("detail"),
        }

    def _stored_row(self, db: Any, record: Mapping[str, Any]) -> str | None:
        """What the store holds of the record's pull request, as JSON text, None when it holds nothing."""
        columns = [pull_requests.c[name] for name in ("state", "updated_on", "verdict")]
        query = select(*columns, github_pulls.c.fields, github_pulls.c.detail).join_from(pull_requests, github_pulls)
        row = db.execute(query.where(*_of(record["repo"], record["number"]))).mappings().first()
        return None if row is None else json.dumps(dict(row))

    def _admitted(self, db: Any, record: dict[str, Any]) -> dict[str, Any] | None:
        """`record` as Pulls' rules let it be saved, None when it would undo a pull request's end."""
        judged = _starpulse_pulls.admitted(json.dumps(self._sent(record)), self._stored_row(db, record))
        if judged is None:
            return None
        sent = json.loads(judged)
        return {name: sent[name] for name in ("repo", "number", "state", "updatedAt", "detail")} | sent["fields"]

    def _persist(self, records: list[dict[str, Any]]) -> list[tuple[str, int]]:
        """The store's writer makes the save where this process routes to one: it judges `_admitted`'s rules itself, so each
        record goes as the adapter read it, and answers the (repository, number) of each it kept."""
        pulls = [self._sent(record) for record in records]
        if (kept := send(self._engine.url.database, SavePulls(pulls=pulls))) is None:
            return super()._persist(records)
        return [(repo, number) for repo, number in kept]

    @staticmethod
    def _row(record: dict[str, Any]) -> dict[str, Any]:
        return PullStore._row(current(record))

    @staticmethod
    def _values(record: Mapping[str, Any]) -> dict[str, Any]:
        values = {name: record[name] for name in (*_FIELDS, *_LATER)}
        values["verdict"] = values.pop("said")
        return values

    def _same(self, db: Any, record: dict[str, Any]) -> bool:
        return _starpulse_pulls.unchanged(json.dumps(self._sent(record)), self._stored_row(db, record))

    def _write(self, db: Any, records: list[dict[str, Any]]) -> None:
        super()._write(db, records)
        keys = [(record["repo"], record["number"]) for record in records]
        query = select(pull_requests.c.repo, pull_requests.c.number, pull_requests.c.id)
        query = query.where(tuple_(pull_requests.c.repo, pull_requests.c.number).in_(keys))
        ids = {(row.repo, row.number): row.id for row in db.execute(query)}
        upsert = INSERTS[db.dialect.name](github_pulls)
        values = {name: upsert.excluded[name] for name in ("fields", "detail")}
        rows = [
            {
                "pull_request_id": ids[record["repo"], record["number"]],
                "fields": self._values(record),
                "detail": record["detail"],
            }
            for record in records
        ]
        db.execute(upsert.on_conflict_do_update(index_elements=["pull_request_id"], set_=values), rows)


def check_standings(engine: Engine, prs: tuple[tuple[str, int], ...]) -> dict[tuple[str, int], tuple[str, float]]:
    """The rollup state and time of each of `prs`, (repository, number), that has one."""
    if not prs:
        return {}
    query = select(pull_requests.c.repo, pull_requests.c.number, github_pulls.c.fields).join_from(
        pull_requests, github_pulls
    )
    with engine.connect() as db:
        found = db.execute(query.where(tuple_(pull_requests.c.repo, pull_requests.c.number).in_(prs)))
        held = ((row.repo, row.number, row.fields.get("rollup")) for row in found)
        return {(repo, number): (rollup["state"], rollup["at"]) for repo, number, rollup in held if rollup}


def last_standing(engine: Engine, _task: str, repository: str, number: int) -> Mapping[str, Any] | None:
    """The `{sha, state, check, at}` of the pull request's last rollup, `check` and `at` naming the required check that
    failed it again, else None."""
    query = select(github_pulls.c.fields).join_from(pull_requests, github_pulls).where(*_of(repository, number))
    with engine.connect() as db:
        stored = (db.execute(query).scalar() or {}).get("rollup")
    if not stored:
        return None
    return {"sha": stored["sha"], "state": stored["state"], "check": stored.get("check"), "at": stored.get("failed_at")}
