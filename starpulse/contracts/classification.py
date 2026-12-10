"""A task's classification: the kind of work it is, its size in points, and whether a person attends it.

Each was a `kind-*`, `size-*` or `mode-*` label, named by the field and a hyphen, before it was a field.
"""

from collections.abc import Iterable
from typing import Literal, get_args

Kind = Literal["mechanical", "execute", "diagnose", "decide", "spike", "one-off"]
TaskType = Literal["spike", "story", "bug", "chore", "incident", "check", "retro"]
Size = Literal[1, 2, 3, 5, 8]
Mode = Literal["attended", "unattended"]

#: Each field's allowed values, in the order a refusal names them.
ALLOWED: dict[str, tuple[str | int, ...]] = {"kind": get_args(Kind), "size": get_args(Size), "mode": get_args(Mode)}


def from_labels(labels: list[str]) -> dict[str, str | int]:
    """The fields `labels` name, each only when one label names an allowed value of it."""
    fields: dict[str, str | int] = {}
    for field, allowed in ALLOWED.items():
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
    return next((field for field in ALLOWED if label.startswith(f"{field}-")), None)


def refuse_shape(labels: Iterable[str]) -> None:
    """Raise for the first of `labels` that names a field by its prefix: a task carries its kind, size and mode as fields."""
    for label in labels:
        if field := shape_of(label):
            raise ValueError(f"label `{label}` names the `{field}` field: set `{field}`, not a label")
