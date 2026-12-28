"""The closed sets of values a store column holds, apart from `store_rows` and `task_rows` so loading a table loads no pydantic."""

from enum import StrEnum
from typing import Literal

from starpulse.contracts.values.task_values import CriteriaKind, EffortLevel, ProofKind

__all__ = [
    "ActionOutcome",
    "ENTRY_WAITS",
    "CriterionKind",
    "Deed",
    "Proof",
    "Effort",
    "Harness",
    "LinkRole",
    "PolicyEnd",
    "PullState",
    "RunStatus",
    "START_MODES",
]

#: How a run of a policy action stands.
ActionOutcome = Literal["waiting", "done", "failed"]
#: The end of a binding's Transition hook a policy state names.
PolicyEnd = Literal["from", "to"]
#: What a link says of a pull request.
LinkRole = Literal["delivers", "cites"]
CriterionKind = Literal["ac", "dod"]
#: What proves an Acceptance Criterion: the agent's word, an event a machine posts or the operator's sign-off.
Proof = Literal[ProofKind.WORD, ProofKind.EVENT, ProofKind.SIGN_OFF]
#: What a write does to an Acceptance Criterion that its writer may not do.
Deed = Literal["check", "strike", "removal", "no_reason", "approval"]
#: The Start Criteria kinds a Waiting task waits on, each held as a row of `task_waits`.
ENTRY_WAITS = (CriteriaKind.EVENT, CriteriaKind.MILESTONE)
PullState = Literal["OPEN", "MERGED", "CLOSED"]
#: The modes a session start takes; `interactive` is the default.
START_MODES = ("interactive", "headless")
#: Every status a run or a step reports: an adapter maps its engine's states onto these and may keep the engine's own in `raw`.
RunStatus = Literal["not_started", "queued", "running", "succeeded", "failed", "aborted", "skipped"]
#: The effort a model step ran at (the five a task's effort takes); empty when the harness recorded none.
Effort = Literal["", EffortLevel.LOW, EffortLevel.MEDIUM, EffortLevel.HIGH, EffortLevel.XHIGH, EffortLevel.MAX]


class Harness(StrEnum):
    """A harness arrives with its adapter in a release, so its name is one of these and no other."""

    CLAUDE_CODE = "claude-code"
    CURSOR = "cursor"
