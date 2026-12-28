"""A task's routing data: who it is for and how soon, what filed it, what it follows and what caused it.

Each was a key of the task's `meta` bag before it was a field; the record and the `meta` bag name it by the key,
the read model's column and an Event's payload by the field.
"""

import re
from collections.abc import Mapping
from typing import Any, Literal, get_args

from starpulse.contracts.tasks.tiers import OVERRIDE
from starpulse.contracts.values.task_values import Rating

Level = Literal[Rating.HIGH, Rating.MEDIUM, Rating.LOW]
LEVELS: tuple[str, ...] = get_args(Level)

#: The record's routing keys that a `FieldsEdited` sets, each with the field it is held as. `frozen` is the eighth routing
#: field: its own Events set it, so no edit names it.
ROUTED: dict[str, str] = {
    "impact": "impact",
    "urgency": "urgency",
    "tier": "tier",
    "source": "source",
    "follows": "follows",
    "createdBy": "created_by",
    "causedBy": "caused_by",
}
#: Every routing field of the read model's row, `frozen` last.
FIELDS: tuple[str, ...] = (*ROUTED.values(), "frozen")

#: The change a bug came from: a task key (`TASK-N`) or a pull request (`owner/name#N`).
_CAUSE = re.compile(r"[A-Za-z][A-Za-z0-9]*-\d+|[\w.-]+/[\w.-]+#\d+")


def cause(value: str) -> str:
    if not _CAUSE.fullmatch(value):
        raise ValueError("must be a task key (TASK-N) or a pull request (owner/name#N)")
    return value


_VOCABULARY = {"impact": LEVELS, "urgency": LEVELS, "tier": (OVERRIDE,)}


def held(mapping: Mapping[str, Any]) -> dict[str, Any]:
    """The routing fields a record or a task's `meta` holds, by field name, each None while unset or outside its
    vocabulary; `meta` keeps whatever it was given, so a value a field refuses stays visible beside the field that lacks it."""
    fields = dict.fromkeys(FIELDS)
    for key, name in ROUTED.items():
        value = mapping.get(key) or None
        if value in _VOCABULARY.get(key, (value,)):
            fields[name] = value
    fields["frozen"] = dict(mapping.get("frozen") or {}) or None
    return fields
