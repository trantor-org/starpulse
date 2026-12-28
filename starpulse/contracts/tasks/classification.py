"""A task's classification: the kind of work it is, its size in points, and the model and effort
its sessions run on.

Each of kind and size was a `kind-*` or `size-*` label, named by the field and a hyphen, before it was a field;
model and effort were one `@agent-<model>-<effort>` profile string.
"""

import re
from collections.abc import Iterable
from typing import Literal, get_args

from starpulse.contracts.tasks.routing import LEVELS
from starpulse.contracts.tasks.tiers import OVERRIDE
from starpulse.contracts.values.spelling import spelled
from starpulse.contracts.values.state_values import MachineState
from starpulse.contracts.values.task_values import EffortLevel, ModelClass, PriorityName

Priority = Literal[PriorityName.URGENT, PriorityName.HIGH, PriorityName.MEDIUM, PriorityName.LOW]
Size = Literal[1, 2, 3, 5, 8]
#: The phases a task's In Progress time is timed in.
TIMED_PHASES = ("implement", MachineState.QA, MachineState.DELIVER, MachineState.REVIEW_FIX)
#: The phase of the In Progress time a task's stopped session waits on its pull request's checks: no work phase.
CI_WAIT = "ci_wait"
#: The phase of the rest of the In Progress time from a failed check of the pull request to its next push.
RED_CHECKS = "red_checks"
Model = Literal[ModelClass.STANDARD, ModelClass.DEEP]
Effort = Literal[EffortLevel.LOW, EffortLevel.MEDIUM, EffortLevel.HIGH, EffortLevel.XHIGH, EffortLevel.MAX]

#: The fields a label named by its prefix before they were fields; `model` and `effort` never were labels.
LABELLED = ("kind", "size")
#: Each closed field's allowed values, in the order a refusal names them.
ALLOWED: dict[str, tuple[str | int, ...]] = {
    "size": get_args(Size),
    "model": get_args(Model),
    "effort": get_args(Effort),
}
#: The fields that shape a task: its kind, which the owner lists, and each of `ALLOWED`.
SHAPE = ("kind", *ALLOWED)

#: The columns a task's row holds to a closed set that is no label prefix, each by its allowed values: `impact` and `urgency`
#: are the routing levels, `tier` the one override a task stores.
CHECKED: dict[str, tuple[str, ...]] = {
    "priority": get_args(Priority),
    "impact": LEVELS,
    "urgency": LEVELS,
    "tier": (OVERRIDE,),
}


def settled(field: str, value: object) -> str | None:
    """`value` as a `type` or `CHECKED` field holds it: a type as written, `chore` when the task names none, and any other
    field its allowed spelling or none (a task that names no priority, or a level or tier the board lacks, has none)."""
    named = str(value or "").strip()
    if field == "type":
        return named or "chore"
    held = spelled(named, CHECKED[field])
    return held if held in CHECKED[field] else None


def from_labels(labels: list[str]) -> dict[str, str | int]:
    """The fields `labels` name, each only when one label names a value of it: any kind, or an allowed size."""
    fields: dict[str, str | int] = {}
    for field in LABELLED:
        prefix = f"{field}-"
        named = {parsed(label.removeprefix(prefix)) for label in labels if label.startswith(prefix)} - {""}
        if field in ALLOWED:
            named &= set(ALLOWED[field])
        if len(named) == 1:
            fields[field] = named.pop() if field in ALLOWED else str(named.pop())
    return fields


def parsed(text: str) -> str | int:
    """The value `text` names: a size's digits as its number, else the text."""
    return int(text) if text.isdigit() else text


def shape_of(label: str) -> str | None:
    """The field `label` names by its prefix (`size-3` names `size`), None for a label that names none."""
    return next((field for field in LABELLED if label.startswith(f"{field}-")), None)


def refuse_shape(labels: Iterable[str]) -> None:
    """Raise for the first of `labels` that names a field by its prefix: a task carries its kind and size as fields."""
    for label in labels:
        if field := shape_of(label):
            raise ValueError(f"label `{label}` names the `{field}` field: set `{field}`, not a label")


#: The profile string an older Event or task file holds in place of `model` and `effort`: `@agent-<model>-<effort>`
#: (`@agent-<model>` with no effort). `fast`, retired as a class, reads as `standard`.
_PROFILE = re.compile(
    rf"@agent-(?P<model>fast|{'|'.join(get_args(Model))})(?:-(?P<effort>{'|'.join(get_args(Effort))}))?",
    re.IGNORECASE,
)


def split_profile(profile: str | None) -> tuple[str | None, str | None]:
    """The `(model, effort)` an `@agent-<class>[-<effort>]` profile names; `(None, None)` for any other text."""
    named = _PROFILE.fullmatch(profile or "")
    if not named:
        return None, None
    model = ModelClass.STANDARD if named["model"].lower() == "fast" else named["model"]
    effort = named["effort"] and spelled(named["effort"], get_args(Effort))
    return spelled(model, get_args(Model)), effort
