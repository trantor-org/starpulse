"""One canonical model per task child table: comments, criteria, links, pull requests, session bindings and spend.

A table's columns, their nullability and each closed set of values are these models'; `tests/unit/contracts/test_task_rows.py`
fails when a table or a response DTO differs from its model. A field with a closed set is a `Literal` (or `Harness`) here
and a `<column> IN (<values>)` CHECK in the table, built from the same values.
"""

from typing import NotRequired, TypedDict

from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue

from starpulse.contracts.harness import Harness, SessionId
from starpulse.contracts.store_values import Checks, CriterionKind, Effort, LinkRole, Mergeable, PullState

__all__ = [
    "Checks",
    "CommentRow",
    "CriterionKind",
    "CriterionRow",
    "Effort",
    "LinkRole",
    "LinkRow",
    "Mergeable",
    "PullRequestRow",
    "PullState",
    "SessionTaskRow",
    "SpendRow",
]


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CommentRow(_Row):
    """`task_comments`: one comment, numbered from 1 in the order the Task's History added them."""

    id: str
    task_id: str
    n: int
    at: AwareDatetime
    actor: str
    text: str
    created: str | None


class CriterionRow(_Row):
    """`task_criteria`: one Acceptance Criterion or Definition of Done item, numbered from 1 within its kind."""

    id: str
    task_id: str
    kind: CriterionKind
    n: int
    text: str
    checked: bool
    evidence: str


class LinkRow(_Row):
    """`task_links`: a pull request a task delivers, cites or is held through."""

    id: str
    task_id: str
    role: LinkRole
    ref: str
    requested_by: str
    at: AwareDatetime
    pull_request_id: str | None


class RequiredCheck(TypedDict):
    name: str
    result: str
    #: When the run or report that set the result happened; absent from a result a read of the forge stored.
    at: NotRequired[float]


class UnresolvedThread(TypedDict):
    id: str
    author: str | None


class PullRequestRow(_Row):
    """`pull_requests`: a pull request the PR store read from GitHub, one row per repository and number."""

    id: str
    repo: str
    number: int
    state: PullState
    is_draft: bool
    mergeable: Mergeable
    base: str
    head: str
    body: str
    checks: Checks
    required: list[RequiredCheck]
    threads: int
    updated_at: str
    merged_at: str | None
    merge_sha: str | None
    fetched_at: AwareDatetime
    detail: dict[str, JsonValue] | None
    head_ref: str | None
    unresolved: list[UnresolvedThread] | None
    title: str | None
    rollup: dict[str, JsonValue] | None
    verdict: dict[str, JsonValue] | None


class SessionTaskRow(_Row):
    """`session_tasks`: the task the board dispatched a session to, so the session's spend bills to it."""

    id: str
    harness: Harness
    session: SessionId
    task_id: str
    at: AwareDatetime | None
    dispatch_name: str | None
    replaces: str | None
    rebind: bool | None
    dispatched_on: AwareDatetime | None
    model: str | None
    effort: str | None
    reason: str | None


class SpendRow(_Row):
    """`task_spend`: what the Model requests of a task spent while it was at the state one event entered, per model and effort."""

    id: str
    machine_event_id: str
    model: str
    effort: Effort
    steps: int
    input: int
    output: int
    cache_read: int
    cache_write: int
    wte: float
    compactions: int
    background: int
