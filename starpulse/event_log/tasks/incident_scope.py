"""What an incident's record says, shared by the task actor that keeps it, the scheduler that pauses on it and the bridge
that delivers it.

An incident is posted to a topic (`incident.<topic>.<key>`) naming a shared thing tasks use. The board parks no task on
one but its finder, and only a `GLOBAL` incident pauses admission and blocks the tasks already Waiting. `token` is a value as one NATS subject token, and
`wait_key` the spelling a wait on an event subject is matched by.
"""

import re
from collections.abc import Callable, Container, Iterable, Mapping
from typing import Any

#: The label of an incident's owner task, and the key its scope is kept under in the owner's actor memory.
INCIDENT_LABEL = "incident"

GLOBAL = "global"
"""The board-wide incident topic: it pauses admission, every task holder hears it, and its finder's CLI publishes it itself so
it reaches the sessions while the board is down; the task actor publishes every other topic."""

_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


def incident_source(subject: str) -> str:
    """The `source` of the incident whose messages go to `subject` (`incident.<topic>.<key>`)."""
    return f"incident:{subject.removeprefix('incident.')}".lower()


def incident_name(source: str) -> str:
    """The name a person reads of the incident `source`: its subject, `incident.<topic>.<key>`."""
    return f"incident.{source.removeprefix('incident:')}"


def topic_of(source: str) -> str:
    """The topic of the incident `source` (`incident:<topic>.<key>`)."""
    return source.removeprefix("incident:").split(".")[0]


def finders(incident: Mapping[str, Any]) -> list[str]:
    """The sessions that opened or joined the incident; a record kept before joins were names its one `finder`."""
    return incident.get("finders") or [incident["finder"]]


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


def holds(owner: dict[str, Any], incident: dict[str, Any], agent: dict[str, Any], waits_on: Container[str]) -> bool:
    """Whether the `incident` recorded on the task `owner` holds `agent` from starting: a `GLOBAL` one holds every task
    but its owner and the tasks it `waits_on` (its dependency closure); an incident of any other topic holds none."""
    return topic_of(incident["source"]) == GLOBAL and agent["id"] != owner["id"] and agent["id"] not in waits_on


def token(value: object) -> str:
    """`value` as one subject token: a run of characters NATS reads as structure (`.`, `*`, `>`, space) becomes `_`."""
    return _UNSAFE.sub("_", str(value)).strip("_")


def alert_subject(board: str, rule: object, event: str) -> str:
    """The subject the bridge publishes the alert `rule`'s `event` on."""
    return f"starpulse.{board}.alert.{token(rule)}.{event}"


def wait_key(subject: str) -> str:
    """`subject` as a wait on it is matched: two spellings of an alert rule that differ only in case and punctuation, as
    some rules' uid and title do, are one rule."""
    parts = subject.split(".")
    if len(parts) == 5 and parts[2] == "alert":
        parts[3] = re.sub(r"[\W_]", "", parts[3]).casefold()
    return ".".join(parts)
