"""The closed sets of values a pull request's checks, conflict, state and task link take. GitHub's own words are apart:
an adapter maps them onto these."""

from enum import StrEnum

__all__ = [
    "CheckResult",
    "CheckState",
    "ChecksVerdict",
    "CommitStatus",
    "Conflict",
    "ProposalState",
    "ReadLinkRole",
    "TaskLinkRole",
]


class _Word(StrEnum):
    # pydantic words a rejected `Literal` from each member's repr, which a caller reads as the plain string.
    def __repr__(self) -> str:
        return str.__repr__(self)


class CheckState(_Word):
    """How a required check's report, or the rollup of a head's required checks, stands."""

    PASSED = "passed"
    FAILING = "failing"
    PENDING = "pending"


class CheckResult(_Word):
    """A pull request record's word for one check's result, or for its checks as a whole; `NONE` is no check at all."""

    PASS = "pass"
    FAILING = "failing"
    PENDING = "pending"
    NONE = "none"


class ChecksVerdict(_Word):
    """The checks of a pull request's verdict, which policies read."""

    PASSED = "passed"
    FAILED = "failed"
    PENDING = "pending"


class Conflict(_Word):
    """Whether a pull request merges cleanly."""

    MERGEABLE = "mergeable"
    CONFLICTED = "conflicted"
    UNKNOWN = "unknown"


class ProposalState(_Word):
    """The state of a proposed pull request in its verdict."""

    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"


class TaskLinkRole(_Word):
    """What a task's link says of a pull request."""

    DELIVERS = "delivers"
    CITES = "cites"


class ReadLinkRole(_Word):
    """A role a link is only read under, never stored."""

    #: A `cites` link to a pull request another open task delivers.
    REFERENCE = "reference"


class CommitStatus(_Word):
    """The verdict a policy posts on a commit."""

    PENDING = "pending"
    SUCCESS = "success"
    FAILURE = "failure"
