"""What an incident's scope is made of, shared by the task actor that parks on it and the bridge that delivers it.

`Reach` is which held tasks an incident type reaches (`[bridge.incidents.<type>]`): a task is in reach when it matches
every selector the type declares, any one of its `kinds` (the task's `kind` field) and any one of its `areas`
(`area-*` labels). `token` is a value as one NATS subject token.
"""

import re
from dataclasses import dataclass
from typing import Any

_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


@dataclass(frozen=True)
class Reach:
    kinds: tuple[str, ...] = ()
    areas: tuple[str, ...] = ()

    def covers(self, agent: dict[str, Any], working: str) -> bool:
        return agent["state"] == working and self.selects(agent)

    def selects(self, agent: dict[str, Any]) -> bool:
        """Whether `agent` matches the selectors, whatever its lane."""
        labels = set(agent.get("labels", ()))
        return (not self.kinds or agent.get("kind") in self.kinds) and (
            not self.areas or any(f"area-{area}" in labels for area in self.areas)
        )


@dataclass(frozen=True)
class Situation:
    """A situation a CI producer may open an incident for (`[bridge.situations.<name>]`): the incident `type`, and a
    `reach` of its own when it is not the type's."""

    type: str
    reach: Reach | None = None


def chosen(kinds: list[str] | None, areas: list[str] | None, default: Reach | None) -> Reach | None:
    """The scope an open selects: the `kinds` and `areas` it passed, else the type's `default`; `None` when it selects
    nothing, since an empty scope would hold every task."""
    found = default if kinds is None and areas is None else Reach(tuple(kinds or ()), tuple(areas or ()))
    return found if found and (found.kinds or found.areas) else None


def token(value: object) -> str:
    """`value` as one subject token: a run of characters NATS reads as structure (`.`, `*`, `>`, space) becomes `_`."""
    return _UNSAFE.sub("_", str(value)).strip("_")
