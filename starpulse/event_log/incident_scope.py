"""What an incident's scope is made of, shared by the task actor that parks on it and the bridge that delivers it.

`Reach` is which held tasks an incident type reaches (`[bridge.incidents.<type>]`): a task is in reach when it matches
every selector the type declares, any one of its `kinds` (the task's `kind` field) and any one of its `areas`
(`area-*` labels). `token` is a value as one NATS subject token, and `wait_key` the spelling a wait on an event subject
is matched by.
"""

import re
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: The label of an incident's owner task, and the key its scope is kept under in the owner's actor memory.
INCIDENT_LABEL = "incident"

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


def finders(incident: Mapping[str, Any]) -> list[str]:
    """The sessions that opened or joined the incident; a record kept before joins were names its one `finder`."""
    return incident.get("finders") or [incident["finder"]]


def chosen(kinds: list[str] | None, areas: list[str] | None, default: Reach | None) -> Reach | None:
    """The scope an open selects: the `kinds` and `areas` it passed, else the type's `default`; `None` when it selects
    nothing, since an empty scope would hold every task."""
    found = default if kinds is None and areas is None else Reach(tuple(kinds or ()), tuple(areas or ()))
    return found if found and (found.kinds or found.areas) else None


def dependency_closure(owner: str, dependencies_of: Callable[[str], Iterable[str]]) -> set[str]:
    """Every task `owner` waits on, directly or through another dependency: holding one of them on the owner's incident
    would make the owner wait on itself."""
    seen: set[str] = set()
    pending = list(dependencies_of(owner))
    while pending:
        if (dep := pending.pop()) not in seen and dep != owner:
            seen.add(dep)
            pending.extend(dependencies_of(dep))
    return seen


def holds(owner: dict[str, Any], scope: dict[str, Any], agent: dict[str, Any], waits_on: Container[str]) -> bool:
    """Whether the incident `scope`, recorded on the task `owner`, holds `agent`: its `Reach` selects it, an incident
    narrowed to failing pull requests holds none, and its owner and the tasks it `waits_on` (its dependency closure)
    are exempt."""
    return (
        not scope.get("failingPull")
        and agent["id"] != owner["id"]
        and agent["id"] not in waits_on
        and Reach(tuple(scope["kinds"]), tuple(scope["areas"])).selects(agent)
    )


def token(value: object) -> str:
    """`value` as one subject token: a run of characters NATS reads as structure (`.`, `*`, `>`, space) becomes `_`."""
    return _UNSAFE.sub("_", str(value)).strip("_")


def wait_key(subject: str) -> str:
    """`subject` as a wait on it is matched: two spellings of an alert rule that differ only in case and punctuation, as
    some rules' uid and title do, are one rule."""
    parts = subject.split(".")
    if len(parts) == 5 and parts[2] == "alert":
        parts[3] = re.sub(r"[\W_]", "", parts[3]).casefold()
    return ".".join(parts)
