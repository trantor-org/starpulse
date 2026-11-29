"""A task's classification: the kind of work it is, its size in points, and whether a person attends it.

Each was a `kind-*`, `size-*` or `mode-*` label, named by the field and a hyphen, before it was a field.
"""

from typing import Literal, get_args

Kind = Literal["mechanical", "execute", "diagnose", "decide", "spike", "one-off"]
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
