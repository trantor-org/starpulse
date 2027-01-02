"""The lanes, state roles and machine states StarPulse's code names, each declared once.

Plain strings, so a value reads, compares, stores and serializes exactly as the text it stands for. The Rust crates
declare the roles they compare in `contracts/write_rules/src/lib.rs`.
"""

from enum import StrEnum
from typing import Final, Literal

__all__ = [
    "HarnessTool",
    "Lane",
    "LaunchState",
    "MachineState",
    "MachineType",
    "MachineTypeName",
    "Role",
    "StepKindName",
    "TieKind",
    "TieKindName",
]


class HarnessTool(StrEnum):
    """The harness tools a lane's `tools` allow or leave out; a tool not listed here is never denied."""

    AGENT = "Agent"
    BASH = "Bash"
    EDIT = "Edit"
    GLOB = "Glob"
    GREP = "Grep"
    NOTEBOOK_EDIT = "NotebookEdit"
    READ = "Read"
    WEB_FETCH = "WebFetch"
    WEB_SEARCH = "WebSearch"
    WRITE = "Write"


class Lane:
    """The lanes of the Boards StarPulse ships, and the creation and archive states beside them."""

    NEW: Final = "new"
    PLANNED: Final = "planned"
    BACKLOG: Final = "backlog"
    READY: Final = "ready"
    WAITING: Final = "waiting"
    IN_PROGRESS: Final = "in_progress"
    REVIEW: Final = "review"
    NEEDS_ATTENTION: Final = "needs_attention"
    DONE: Final = "done"
    ARCHIVED: Final = "archived"


class Role:
    """The roles a machine's State declares, and the meanings the engine reads them as."""

    INITIAL: Final = "initial"
    FINAL: Final = "final"
    DONE: Final = "done"
    WORKING: Final = "working"
    READY: Final = "ready"
    WAITING: Final = "waiting"
    REVIEW: Final = "review"
    ATTENTION: Final = "attention"


class MachineState:
    """The States of the phase machines that code reads by name."""

    START: Final = "start"
    DISCOVERY: Final = "discovery"
    BUILD: Final = "build"
    QA: Final = "qa"
    ADVISED: Final = "advised"
    DELIVER: Final = "deliver"
    REVIEW_FIX: Final = "review_fix"
    PR_OPENED: Final = "pr_opened"
    PR_READY: Final = "pr_ready"


class LaunchState:
    """The States of the launch machine."""

    IDLE: Final = "idle"
    ASKED: Final = "asked"
    ADMITTED: Final = "admitted"
    READY: Final = "ready"
    FAILED: Final = "failed"


MachineTypeName = Literal["machine", "phase machine", "sub-machine"]


class MachineType:
    """What a machine file declares it is."""

    MACHINE: Final = "machine"
    PHASE: Final = "phase machine"
    SUB: Final = "sub-machine"


TieKindName = Literal["declared", "dag"]


class TieKind:
    """How a machine is tied to the one above it."""

    DECLARED: Final = "declared"
    DAG: Final = "dag"


StepKindName = Literal["skill", "operation"]
