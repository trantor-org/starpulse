"""The closed sets of values a store column holds, apart from `store_rows` and `task_rows` so loading a table loads no pydantic."""

from enum import StrEnum
from typing import Literal

__all__ = [
    "ENTRY_WAITS",
    "CriterionKind",
    "Deed",
    "Proof",
    "Effort",
    "Harness",
    "LinkRole",
    "MachineStateRole",
    "PolicyEnd",
    "PullState",
    "RunStatus",
]

#: The engine's six roles, and the `initial` and `final` a machine's state declares by its flags.
MachineStateRole = Literal["initial", "final", "ready", "working", "review", "attention", "done", "waiting"]
#: The end of a binding's Transition hook a policy state names.
PolicyEnd = Literal["from", "to"]
#: What a link says of a pull request; `holds` is written only by the task actor, so a session's ask names the other two.
LinkRole = Literal["delivers", "cites", "holds"]
CriterionKind = Literal["ac", "dod"]
#: What proves an Acceptance Criterion: the agent's word, an event a machine posts or the operator's sign-off.
Proof = Literal["word", "event", "sign-off"]
#: What a write does to an Acceptance Criterion that its writer may not do.
Deed = Literal["check", "strike", "removal", "no_reason", "approval"]
#: The Start Criteria kinds a Waiting task waits on, each held as a row of `task_waits`.
ENTRY_WAITS = ("event", "milestone")
PullState = Literal["OPEN", "MERGED", "CLOSED"]
#: Every status a run or a step reports: an adapter maps its engine's states onto these and may keep the engine's own in `raw`.
RunStatus = Literal["not_started", "queued", "running", "succeeded", "failed", "aborted", "skipped"]
#: The effort a model step ran at (the five a task's effort takes); empty when the harness recorded none.
Effort = Literal["", "low", "medium", "high", "xhigh", "max"]


class Harness(StrEnum):
    """A harness arrives with its adapter in a release, so its name is one of these and no other."""

    CLAUDE_CODE = "claude-code"
    CURSOR = "cursor"
