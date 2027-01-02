"""The words a task's fields take, each set declared once. It imports no model library, so a board load reads them
without `pydantic`."""

from enum import StrEnum

__all__ = [
    "AskCase",
    "Choice",
    "CriteriaKind",
    "DependencyType",
    "EffortLevel",
    "Gate",
    "LiftName",
    "ModelClass",
    "PriorityName",
    "ProofKind",
    "Rating",
    "Resolution",
    "TierName",
]


class _Word(StrEnum):
    """A field's word, which a refusal and a `!r` name as the plain text it is."""

    __repr__ = str.__repr__


class ModelClass(_Word):
    """The class of model a task's sessions run on."""

    STANDARD = "standard"
    DEEP = "deep"


class EffortLevel(_Word):
    """The effort a task's sessions run at."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"
    MAX = "max"


class PriorityName(_Word):
    """A task's priority."""

    URGENT = "urgent"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Rating(_Word):
    """How much a task matters (`impact`) or how soon (`urgency`)."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class TierName(_Word):
    """How soon the scheduler admits a task among Ready tasks."""

    REGRESSION = "regression"
    BUG = "bug"
    STANDARD = "standard"
    DECIDE = "decide"


class ProofKind(_Word):
    """What proves an Acceptance Criterion."""

    WORD = "word"
    EVENT = "event"
    SIGN_OFF = "sign-off"


class CriteriaKind(_Word):
    """The condition type of a Start Criteria entry."""

    EVENT = "event"
    OPERATOR_ANSWER = "operator_answer"
    PAST_ANSWER = "past_answer"
    CHECK = "check"
    PUSHBACK = "pushback"
    MILESTONE = "milestone"
    REJECTED_FINDING = "rejected_finding"


class DependencyType(_Word):
    """The types of `task_relations` row that hold their Task back until the row's release time. A row of any other
    type is a link, which holds nothing."""

    DEPENDS_ON_TASK = "DEPENDS_ON_TASK"
    DEPENDS_ON_EVENT = "DEPENDS_ON_EVENT"
    DEPENDS_ON_MILESTONE = "DEPENDS_ON_MILESTONE"


class Gate(_Word):
    """What a Start Criteria entry holds: the task's start, or a condition on which its work stops."""

    START = "start"
    STOP = "stop"


class Choice(_Word):
    """What an operator's answer chooses."""

    ARCHIVE = "archive"
    REDELIVER = "redeliver"
    WAIT = "wait"
    OTHER = "other"


class LiftName(_Word):
    """What lifts a stuck mark."""

    PULL_REQUEST = "pull_request"
    WAIT = "wait"
    WORK = "work"
    SIGN_OFF = "sign_off"


class AskCase(_Word):
    """Why the board asks the operator about a task, where one ask has several reasons."""

    REPLACED = "replaced"
    PARTLY_REPLACED = "partly_replaced"
    OPEN_CRITERIA = "open_criteria"
    HOOK_BLOCKED = "hook_blocked"


class Resolution(_Word):
    """How a failed run of a cued DAG clears."""

    FORCED = "forced"
    NEXT = "next"
