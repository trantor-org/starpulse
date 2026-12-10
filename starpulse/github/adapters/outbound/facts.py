"""`Facts` read from the inbox sqlite file, read-only, until the stream's own fact tables replace it."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

__all__ = ["SUBJECT_PATHS", "InboxFacts", "dig", "parse_body"]

CHECK_EVENTS = ("check_run", "check_suite")
#: Where each event's body names the commit or thing it is about.
SUBJECT_PATHS: dict[str, tuple[str, ...]] = {
    "pull_request": ("pull_request", "head", "sha"),
    "push": ("after",),
    "check_run": ("check_run", "head_sha"),
    "check_suite": ("check_suite", "head_sha"),
    "merge_group": ("merge_group", "head_sha"),
    "workflow_job": ("workflow_job", "id"),
    "pull_request_review": ("review", "id"),
    "pull_request_review_comment": ("comment", "id"),
    "deployment_status": ("deployment", "sha"),
    "status": ("sha",),
}  # fmt: skip


def dig(payload: Any, path: tuple[str, ...]) -> str:
    if not path:
        return ""
    for key in path:
        if not isinstance(payload, dict):
            return ""
        payload = payload.get(key, "")
    return str(payload)


def parse_body(body: bytes) -> dict[str, Any] | None:
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


class InboxFacts:
    def __init__(self, path: Path) -> None:
        self._uri = f"{path.resolve().as_uri()}?mode=ro"

    def _select(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        try:
            with closing(sqlite3.connect(self._uri, uri=True, timeout=5.0)) as connection:
                return connection.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []

    def _rows(self, repository: str, sha: str, after: float, where: str, *params: str) -> list[tuple[str, float]]:
        rows = self._select(
            "SELECT event, received_at, body FROM github_inbox WHERE repository = ? AND received_at > ?"  # noqa: S608
            f" AND instr(body, ?) > 0 {where} ORDER BY received_at",
            repository,
            after,
            sha.encode(),
            *params,
        )
        return [
            (str(event), float(received_at))
            for event, received_at, body in rows
            if dig(parse_body(body), SUBJECT_PATHS.get(event, ())) == sha
        ]

    def completed_checks(self, repository: str, sha: str, after: float) -> list[tuple[str, float]]:
        return self._rows(repository, sha, after, "AND event IN (?, ?) AND action = 'completed'", *CHECK_EVENTS)

    def delivered(self, repository: str, sha: str, after: float) -> bool:
        return bool(self._rows(repository, sha, after, ""))

    def deployment_states(self, repository: str, after: float) -> list[tuple[str, str, str]]:
        rows = self._select(
            "SELECT body FROM github_inbox WHERE repository = ? AND received_at > ? AND event = 'deployment_status'"
            " ORDER BY received_at",
            repository,
            after,
        )
        payloads = [parse_body(body) for (body,) in rows]
        return [
            (
                dig(payload, ("deployment", "sha")),
                dig(payload, ("deployment", "environment")),
                dig(payload, ("deployment_status", "state")),
            )
            for payload in payloads
        ]
