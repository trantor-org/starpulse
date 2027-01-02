"""The closed sets of values a store column, a reply or a job's row holds, apart from `store_rows` and `task_rows` so loading a table loads no pydantic."""

from enum import StrEnum
from typing import Any, Literal

from starpulse.contracts.values.pull_values import TaskLinkRole
from starpulse.contracts.values.task_values import CriteriaKind, DependencyType, EffortLevel, ProofKind

__all__ = [
    "Ability",
    "AccountState",
    "ActionOutcome",
    "Activity",
    "BlockName",
    "CheckStatus",
    "CheckVerdict",
    "ENTRY_WAITS",
    "CriterionKind",
    "Deed",
    "Density",
    "Dimension",
    "Proof",
    "ProofType",
    "Effort",
    "Harness",
    "JobPhase",
    "KeepMode",
    "LimitSource",
    "LinkRole",
    "PolicyEnd",
    "PullState",
    "RESULT_FIELD",
    "RunStatus",
    "START_MODES",
    "SessionReport",
    "SessionState",
    "StateChangeType",
    "Verdict",
]


class _FieldSet(StrEnum):
    """A named set a model field is typed with: a JSON schema lists its values in place, under no name of its own."""

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: Any) -> Any:
        from pydantic_core import core_schema  # noqa: PLC0415 - only pydantic calls this, so a table loads none

        return core_schema.literal_schema([member.value for member in cls])


class SessionState(_FieldSet):
    """How a session's link to a task stands."""

    WORKING = "working"
    SETTLED = "settled"
    STOPPED = "stopped"
    ENDED = "ended"


class StateChangeType(_FieldSet):
    """What a `task_state_changes` row records."""

    TRANSITION = "TRANSITION"
    FREEZE = "FREEZE"
    UNFREEZE = "UNFREEZE"
    ASK = "ASK"
    ANSWER = "ANSWER"
    ARCHIVE = "ARCHIVE"
    UNARCHIVE = "UNARCHIVE"


class Activity(_FieldSet):
    """What the session holding a task is doing."""

    WORKING = "working"
    IDLE = "idle"
    UNKNOWN = "unknown"


class SessionReport(_FieldSet):
    """What a session says of itself."""

    OPENED = "opened"
    SETTLED = "settled"
    ENDED = "ended"
    ACTIVE = "active"


class AccountState(_FieldSet):
    """Whether an account's machine answers."""

    UP = "up"
    DOWN = "down"


class Ability(_FieldSet):
    """What a harness may be able to do with a session."""

    LAUNCH = "launch"
    STOP = "stop"
    FREEZE = "freeze"
    WATCH = "watch"
    PUSH = "push"


class Dimension(_FieldSet):
    """A capacity the scheduler admits against."""

    CPU = "cpu"
    MEMORY = "memory"
    SESSIONS = "sessions"
    REVIEW = "review"


class BlockName(_FieldSet):
    """A gate holding admission back: a `Dimension`, or the starter's live-session limit."""

    CPU = Dimension.CPU
    MEMORY = Dimension.MEMORY
    SESSIONS = Dimension.SESSIONS
    REVIEW = Dimension.REVIEW
    START_LIMIT = "start-limit"


class Verdict(_FieldSet):
    """What the scheduler says of its next task."""

    STARTING = "starting"
    WAITS = "waits"


class LimitSource(_FieldSet):
    """Where a limit in force comes from."""

    ADMIN = "admin"
    CONFIG = "starpulse.toml"


class UsagePeriod(_FieldSet):
    """How a harness's usage renews."""

    FIVE_HOUR_WEEKLY = "FIVE_HOUR_WEEKLY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"


class Density(_FieldSet):
    """How close the page packs its rows."""

    COMFORTABLE = "comfortable"
    COMPACT = "compact"


class KeepMode(_FieldSet):
    """How long a Done card stays."""

    MIDNIGHT = "midnight"
    HOURS = "hours"
    OFF = "off"


class CheckStatus(_FieldSet):
    """How one contract check came out."""

    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


class ActionOutcome(_FieldSet):
    """How a run of a policy action stands."""

    WAITING = "WAITING"
    DONE = "DONE"
    FAILED = "FAILED"


#: Before a result's name, the pull request field a condition reads its verdict from (`checkResult.lint`).
RESULT_FIELD = "checkResult."


class CheckVerdict(_FieldSet):
    """What a check result says: the command's `PASS` or `FAIL`, or `ERROR` for a run that gave neither."""

    PASS = "PASS"
    FAIL = "FAIL"
    ERROR = "ERROR"


#: The end of a binding's Transition hook a policy state names.
PolicyEnd = Literal["from", "to"]
#: What a link says of a pull request.
LinkRole = Literal[TaskLinkRole.DELIVERS, TaskLinkRole.CITES]
CriterionKind = Literal["ac"]
#: What proves an Acceptance Criterion: the agent's word, an event a machine posts or the operator's sign-off.
Proof = Literal[ProofKind.WORD, ProofKind.EVENT, ProofKind.SIGN_OFF]
#: The type of a stored proof: a `Proof` in capitals, or a pushback on a Review task.
ProofType = Literal["WORD", "EVENT", "SIGN_OFF", "PUSHBACK"]
#: What a write does to an Acceptance Criterion that its writer may not do.
Deed = Literal["check", "strike", "removal", "rewording", "no_reason", "approval"]
#: The Start Criteria kinds a Waiting task waits on, each held as a `task_relations` row of the type named here.
ENTRY_WAITS = {
    CriteriaKind.EVENT: DependencyType.DEPENDS_ON_EVENT,
    CriteriaKind.MILESTONE: DependencyType.DEPENDS_ON_MILESTONE,
}
PullState = Literal["OPEN", "MERGED", "CLOSED"]
#: The modes a session start takes; `interactive` is the default.
START_MODES = ("interactive", "headless")


class RunStatus(_FieldSet):
    """Every status a run or a step reports: an adapter maps its engine's states onto these and may keep the engine's own
    in `raw`."""

    NOT_STARTED = "NOT_STARTED"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    ABORTED = "ABORTED"
    SKIPPED = "SKIPPED"


class JobPhase(_FieldSet):
    """What a job's runs say of it now."""

    RUNNING = "RUNNING"
    QUEUED = "QUEUED"
    FAILED = "FAILED"
    IDLE = "IDLE"
    OK = "OK"


#: The effort a model step ran at (the five a task's effort takes); empty when the harness recorded none.
Effort = Literal["", EffortLevel.LOW, EffortLevel.MEDIUM, EffortLevel.HIGH, EffortLevel.XHIGH, EffortLevel.MAX]


class Harness(StrEnum):
    """A harness arrives with its adapter in a release, so its name is one of these and no other."""

    CLAUDE_CODE = "claude-code"
    CURSOR = "cursor"
    GROK = "grok"
