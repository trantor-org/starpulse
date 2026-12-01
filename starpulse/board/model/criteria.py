"""A task's Start Criteria: the stored field naming the event subjects a Waiting task waits on, or an operator's answer.

Each entry is `{id, kind, subject}`, `kind` either `event` or `operator`, with an optional `ask`, `commit`,
`acceptMet` and `expectBy`. An `event` entry's `subject` is the event (`starpulse.<board>.<entity>.<id>.<event>`) the
task actor waits on, so the first event of any of them releases the task; no command evaluates them.
"""

from collections.abc import Sequence
from typing import Any

__all__ = ["accepting_met", "authored", "commits", "expect_dates", "subjects"]

EVENT = "event"
_Entries = Sequence[dict[str, Any]]


def expect_dates(entries: _Entries) -> list[str]:
    """The `expectBy` dates the Start Criteria declare, in the order written."""
    return [each["expectBy"] for each in entries if each.get("expectBy")]


def authored(entries: _Entries) -> list[dict[str, Any]]:
    """The Start Criteria as the record serves them, `{id, kind, expr}`, `expr` the subject waited on."""
    return [{"id": each["id"], "kind": each["kind"], "expr": each["subject"]} for each in entries]


def subjects(entries: _Entries) -> tuple[str, ...]:
    """The event subjects the Start Criteria wait on, in the order written."""
    return tuple(each["subject"] for each in entries if each["kind"] == EVENT and each["subject"])


def commits(entries: _Entries) -> dict[str, str]:
    """The commit each event subject waits for: only an event whose build contains it releases the task."""
    return {each["subject"]: each["commit"] for each in entries if each["kind"] == EVENT and each.get("commit")}


def accepting_met(entries: _Entries) -> frozenset[str]:
    """The event subjects whose park accepts an event recorded before it (`acceptMet`): the rest wait for a newer one."""
    return frozenset(each["subject"] for each in entries if each["kind"] == EVENT and each.get("acceptMet") is True)
