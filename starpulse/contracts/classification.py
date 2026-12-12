"""A task's classification: the kind of work it is, its size in points, whether a person attends it, and the model and
effort its sessions run on.

Each of kind, size and mode was a `kind-*`, `size-*` or `mode-*` label, named by the field and a hyphen, before it was a
field; model and effort were one `@agent-<model>-<effort>` profile string.
"""

import re
from collections.abc import Iterable
from typing import Literal, get_args

from starpulse.contracts.routing import LEVELS
from starpulse.contracts.tiers import OVERRIDE

Kind = Literal["mechanical", "execute", "diagnose", "decide", "spike", "one-off"]
TaskType = Literal["spike", "story", "bug", "chore", "incident", "check", "retro"]
Priority = Literal["urgent", "high", "medium", "low"]
Size = Literal[1, 2, 3, 5, 8]
Mode = Literal["attended", "unattended"]
Model = Literal["standard", "deep"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]

#: The fields a label named by its prefix before they were fields; `model` and `effort` never were labels.
LABELLED = ("kind", "size", "mode")
#: Each field's allowed values, in the order a refusal names them.
ALLOWED: dict[str, tuple[str | int, ...]] = {
    "kind": get_args(Kind),
    "size": get_args(Size),
    "mode": get_args(Mode),
    "model": get_args(Model),
    "effort": get_args(Effort),
}

#: The columns a task's row holds to a closed set that is no label prefix, each by its allowed values: `impact` and `urgency`
#: are the routing levels, `tier` the one override a task stores.
CHECKED: dict[str, tuple[str, ...]] = {
    "type": get_args(TaskType),
    "priority": get_args(Priority),
    "impact": LEVELS,
    "urgency": LEVELS,
    "tier": (OVERRIDE,),
}
#: Each type a task once took that the enum retired, with the one it reads as now; any other value outside the enum reads as `chore`.
RETIRED_TYPES = {
    **dict.fromkeys(("feature", "enhancement"), "story"),
    **dict.fromkeys(("task", "docs", "refactor", "perf", "execute"), "chore"),
    "fix": "bug",
    "validation": "check",
}


def settled(field: str, value: object) -> str | None:
    """`value` as a `CHECKED` field holds it: its allowed spelling, a retired type as its replacement, else a type `chore`
    and any other field none (a task that names no priority, or a level or tier the board lacks, has none)."""
    named = str(value or "").strip().lower()
    if named in CHECKED[field]:
        return named
    return RETIRED_TYPES.get(named, "chore") if field == "type" else None


def from_labels(labels: list[str]) -> dict[str, str | int]:
    """The fields `labels` name, each only when one label names an allowed value of it."""
    fields: dict[str, str | int] = {}
    for field in LABELLED:
        allowed = ALLOWED[field]
        prefix = f"{field}-"
        named = {parsed(label.removeprefix(prefix)) for label in labels if label.startswith(prefix)} & set(allowed)
        if len(named) == 1:
            fields[field] = named.pop()
    return fields


def parsed(text: str) -> str | int:
    """The value `text` names: a size's digits as its number, else the text."""
    return int(text) if text.isdigit() else text


def shape_of(label: str) -> str | None:
    """The field `label` names by its prefix (`size-3` names `size`), None for a label that names none."""
    return next((field for field in LABELLED if label.startswith(f"{field}-")), None)


def refuse_shape(labels: Iterable[str]) -> None:
    """Raise for the first of `labels` that names a field by its prefix: a task carries its kind, size and mode as fields."""
    for label in labels:
        if field := shape_of(label):
            raise ValueError(f"label `{label}` names the `{field}` field: set `{field}`, not a label")


#: The profile a task's `model` and `effort` read as for the readers that still parse one string: `@agent-<model>-<effort>`
#: (`@agent-<model>` with no effort). `fast`, retired as a class, reads as `standard`.
_PROFILE = re.compile(
    rf"@agent-(?P<model>fast|{'|'.join(get_args(Model))})(?:-(?P<effort>{'|'.join(get_args(Effort))}))?"
)


def split_profile(profile: str | None) -> tuple[str | None, str | None]:
    """The `(model, effort)` an `@agent-<class>[-<effort>]` profile names; `(None, None)` for any other text."""
    named = _PROFILE.fullmatch(profile or "")
    if not named:
        return None, None
    return ("standard" if named["model"] == "fast" else named["model"]), named["effort"]


def profile_of(model: str | None, effort: str | None) -> str | None:
    """The profile string a task's `model` and `effort` make; None while it names no model."""
    return f"@agent-{model}{f'-{effort}' if effort else ''}" if model else None
