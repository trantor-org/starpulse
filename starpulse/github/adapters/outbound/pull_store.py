"""The GitHub adapter's pull request store: `PullStore` with the adapter's working values (per-check results, required
set, rollup, mergeability, changed files, CI trail) in `github_pulls`, beside the verdict record the pull store keeps.

A record read here is the whole one the adapter writes. Saving it keeps those values and publishes the verdict record
they amount to (`translated`) to the pull store, in one transaction. A record's `said` is the verdict the events
projected, None until one says something, and its `verdict` the one the pull store holds, which every reader judges."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import Engine, Select, select, tuple_

from starpulse.event_log.tables import github_pulls, pull_requests
from starpulse.event_log.writer.client import send
from starpulse.event_log.writer.writes import SavePulls
from starpulse.github.model.verdict import checks_verdict, current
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

    def _stored_row(self, db: Any, record: Mapping[str, Any]) -> Any:
        """The stored `(state, fields, detail)` of the record's pull request, None when there is none."""
        query = select(pull_requests.c.state, github_pulls.c.fields, github_pulls.c.detail)
        return db.execute(
            query.join_from(pull_requests, github_pulls).where(*_of(record["repo"], record["number"]))
        ).first()

    def _admitted(self, db: Any, record: dict[str, Any]) -> dict[str, Any] | None:
        """`record` as it may be saved, or None when it would undo a pull request's end. A merged record never changes
        state, whichever writer saves: a read begun before the merge, or an event or job entry built from the record
        before it, lands after it. A closed one goes back to open only for a write no older than the close (a reopen).
        A ready one goes back to draft only for a write no older than the ready event. A write older than the stored
        record of the same head keeps its required checks and `fetchedAt`: a read begun while Validate ran, saved after
        the job result event, must not put the check back to pending. A record with no rollup, or an older one than the
        stored, keeps the stored one: a `pr-checks` rollup event writes it, and so does a read that sees every required
        check of its head pass (a `passed` rollup at the read's start), which a stored `pending` or other-head rollup, or
        an older `failing` one, never outvotes a second time; a snapshot taken before a rollup never does. A read of the
        rollup's head begun before the rollup passed it never leaves a required check unposted: the push's read can land
        after the rollup, which names the new head before the record holds it, and no later rollup event comes to settle
        them. An open record's `checks` are its head's rollup (`checks_verdict`), whatever the record says."""
        row = {name: record[name] for name in ("repo", "number", "state", "updatedAt", *_FIELDS)}
        row |= {name: record.get(name) for name in _LATER} | {"detail": record.get("detail")}
        if (held := self._stored_row(db, row)) is not None:
            guarded = self._guarded(held.state, held.fields, row)
            if guarded is None:
                return None
            row = guarded
        checks = checks_verdict(row["state"], row["checks"], row["headRefOid"], row["rollup"], row["requiredChecks"])
        return row | {"checks": checks}

    @staticmethod
    def _guarded(state: str, stored: Mapping[str, Any], row: dict[str, Any]) -> dict[str, Any] | None:
        fetched = stored["fetchedAt"]
        if row["said"] is None:  # a writer that never saw the verdict leaves it as it was
            row = row | {"said": stored.get("verdict")}
        rollup = stored.get("rollup")
        if row["rollup"] is None or (rollup or {}).get("at", 0) > row["rollup"].get("at", 0):
            row = row | {"rollup": rollup}
        rolled = row["rollup"] or {}

        def settled(checks: list[dict[str, Any]], fetched_at: float) -> list[dict[str, Any]]:
            if (
                rolled.get("state") != "passed"
                or rolled.get("sha") != row["headRefOid"]
                or fetched_at >= rolled.get("at", 0)
            ):
                return checks
            return [{**c, "result": "pass"} if c["result"] in {"pending", "missing"} else c for c in checks]

        row = row | {"requiredChecks": settled(row["requiredChecks"], row["fetchedAt"])}
        if state == "MERGED":
            return row if row["state"] == "MERGED" else None
        if state == "OPEN" and not stored["isDraft"] and row["isDraft"] and row["fetchedAt"] < fetched:
            return None  # a read begun while the PR was draft, saved after the ready event
        if state == "CLOSED" and row["state"] == "OPEN" and row["fetchedAt"] < fetched:
            return None
        if stored["headRefOid"] == row["headRefOid"] and row["fetchedAt"] < fetched:
            return row | {"requiredChecks": settled(stored["requiredChecks"], fetched), "fetchedAt": fetched}
        return row

    def _persist(self, records: list[dict[str, Any]]) -> list[tuple[str, int]]:
        """The store's writer makes the save where this process routes to one: it judges `_admitted`'s rules itself, so each
        record goes as the adapter read it, and answers the (repository, number) of each it kept."""
        pulls = [
            {
                "repo": record["repo"],
                "number": record["number"],
                "state": record["state"],
                "updatedAt": record["updatedAt"],
                "fields": {name: record[name] for name in _FIELDS} | {name: record.get(name) for name in _LATER},
                "detail": record.get("detail"),
            }
            for record in records
        ]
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
        held = self._stored_row(db, record)
        return (
            held is not None
            and (held.fields, held.detail) == (self._values(record), record["detail"])
            and super()._same(db, record)
        )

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
