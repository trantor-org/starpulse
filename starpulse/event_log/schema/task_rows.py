"""One canonical model per task child table: comments, criteria, links, pull requests, session bindings and spend.

A table's columns, their nullability and each closed set of values are these models'; `tests/unit/event_log/test_task_rows.py`
fails when a table or a response DTO differs from its model. A field with a closed set is a `Literal` or a named set here
and a `<column> IN (<values>)` CHECK in the table, built from the same values.
"""

from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue

from starpulse.contracts.sessions.harness import HarnessName, HolderId
from starpulse.contracts.values.store_values import Effort, LinkRole, ProofType, PullState, SessionState

__all__ = [
    "CommentRow",
    "CriterionRow",
    "Effort",
    "LinkRole",
    "LinkRow",
    "PullRequestRow",
    "ProofRow",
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
    park_note: bool
    harness: str


class CriterionRow(_Row):
    """`task_acceptance_criteria`: one Acceptance Criterion, numbered from 1, or a pushback's, which has no number."""

    id: str
    task_id: str
    n: int | None
    text: str


class ProofRow(_Row):
    """`task_proofs`: one proof of a criterion."""

    id: str
    task_acceptance_criterion_id: str
    n: int
    type: ProofType
    met: bool
    evidence: str
    #: The machine and the event of an `EVENT` proof, blank for any other.
    machine: str
    event: str
    #: A `PUSHBACK` proof's Start Criteria entry and its place in that list, both null for any other.
    place: int | None
    entry: dict[str, JsonValue] | None


class LinkRow(_Row):
    """`task_links`: a pull request or other ref a task delivers or cites."""

    id: str
    task_id: str
    role: LinkRole
    ref: str
    requested_by: str
    at: AwareDatetime
    pull_request_id: str | None


class PullRequestRow(_Row):
    """`pull_requests`: a pull request's verdict record, one row per repository and number. Every forge value behind it is
    its forge adapter's to keep."""

    id: str
    repo: str
    number: int
    state: PullState
    updated_on: str
    verdict: dict[str, JsonValue] | None


class SessionTaskRow(_Row):
    """`session_tasks`: the task the board dispatched a session to, so the session's spend bills to it."""

    id: str
    harness: HarnessName
    session: HolderId
    task_id: str
    at: AwareDatetime | None
    dispatch_name: str | None
    replaces: str | None
    rebind: bool | None
    dispatched_on: AwareDatetime | None
    model: str | None
    effort: str | None
    reason: str | None
    state: SessionState
    settled_on: AwareDatetime | None
    nudged_on: AwareDatetime | None
    ended_on: AwareDatetime | None
    account: str | None
    terminal: str | None
    harness_ids: list[str] | None
    claimed_on: AwareDatetime | None
    profile_seq: int | None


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
    opening_steps: int
    opening_input: int
    opening_output: int
    opening_cache_read: int
    opening_cache_write: int
    opening_wte: float
    building_steps: int
    building_input: int
    building_output: int
    building_cache_read: int
    building_cache_write: int
    building_wte: float
