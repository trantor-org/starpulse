"""A task's Start Criteria: the stored field naming the event subjects a Waiting task waits on, or an operator's answer.

Each entry is `{id, kind, subject}`, `kind` the condition type (`event`, `operator_answer` or `check`), with an
optional `gate` (`start`, the default, or `stop`), `met`, `evidence`, `ask`, `commit`, `acceptMet` and `expectBy`. An `event` entry's `subject` is the event (`starpulse.<board>.<entity>.<id>.<event>`) the
task actor waits on, so the first event of any of them releases the task; no command evaluates them.
"""

import re
from collections.abc import Sequence
from typing import Any

from starpulse.board.model.markdown import PROVEN_CITATION

__all__ = [
    "OPERATOR_ANSWER",
    "accepting_met",
    "authored",
    "commits",
    "expect_dates",
    "meet_answer",
    "proves_answer",
    "questions",
    "stop_entries",
    "subjects",
    "waits",
    "written",
]

EVENT = "event"
OPERATOR_ANSWER = "operator_answer"
_Entries = Sequence[dict[str, Any]]
#: A comment that opens as an answer, alone or after the move it requests: one that only quotes the line is none.
#: Group 1 is the opening of the citation, without which the comment records no answer; group 2 is a proven one
#: (`PROVEN_CITATION`), never an `agent:` one, which is an agent's own words and meets nothing.
_ANSWER = re.compile(rf"(?:Move requested: [^.\n]+\. )?Operator answer\b( \()?({PROVEN_CITATION}\):)?")


def expect_dates(entries: _Entries) -> list[str]:
    """The `expectBy` dates the Start Criteria declare, in the order written."""
    return [each["expectBy"] for each in entries if each.get("expectBy")]


def authored(entries: _Entries) -> list[dict[str, Any]]:
    """The start-gate Start Criteria as the record serves them, `{id, kind, expr}`, `expr` the subject waited on, with the
    `status` of one that holds a `met` state."""
    return [
        {"id": each["id"], "kind": each["kind"], "expr": each["subject"]}
        | ({"status": "met" if each["met"] else "unmet"} if "met" in each else {})
        for each in entries
        if each.get("gate", "start") == "start"
    ]


def written(held: _Entries, entries: _Entries | None, question: str | None) -> list[dict[str, Any]]:
    """What a write stores over `held`. `entries` replace the held ones of their own kind and gate, `[]` the event
    waits; a `question` not already held unmet adds the unmet `operator_answer` criterion that replaces the earlier one."""
    replaced = set() if entries is None else {_scope(each) for each in entries} or {(EVENT, "start")}
    added = list(entries or [])
    if question and not any(_unmet_answer(each) and each["subject"] == question for each in held):
        entry = {"id": "operator-answer", "kind": OPERATOR_ANSWER, "gate": "start", "subject": question, "met": False}
        added = [*(each for each in added if each["kind"] != OPERATOR_ANSWER), entry]
        replaced.add(_scope(entry))
    return [*(each for each in held if _scope(each) not in replaced), *added]


def _scope(entry: dict[str, Any]) -> tuple[str, str]:
    return entry["kind"], entry.get("gate", "start")


def questions(entries: _Entries) -> list[str]:
    """The questions the `operator_answer` criteria ask, whether answered or not."""
    return [each["subject"] for each in entries if each["kind"] == OPERATOR_ANSWER]


def proves_answer(text: str) -> bool:
    """Whether `text` opens as a proven cited answer, never an `agent:` one."""
    found = _ANSWER.match(text.strip())
    return bool(found and found[2])


def meet_answer(held: _Entries, comments: Sequence[str]) -> None:
    """Mark the unmet `operator_answer` criterion met by the first of `comments` that is a proven cited answer, its
    evidence. Refuse an answer lacking the `(` citation opening, which would leave the answered question unmet; an
    `agent:` citation records and meets nothing."""
    unmet = [each for each in held if _unmet_answer(each)]
    answers = [found for each in comments if (found := _ANSWER.match(each.strip()))]
    cited = next((found.string for found in answers if found[2]), None)
    if unmet and answers and not any(found[1] for found in answers):
        raise ValueError(
            "this comment lacks the `Operator answer (` citation, so the question would stay unmet: "
            "record the answer with `backlog-task answer`"
        )
    for each in unmet if cited else ():
        each |= {"met": True, "evidence": cited}


def answered(entries: _Entries) -> bool:
    """Whether an `operator_answer` criterion is met by a recorded answer."""
    return any(each["kind"] == OPERATOR_ANSWER and each.get("met") for each in entries)


def _unmet_answer(entry: dict[str, Any]) -> bool:
    return entry["kind"] == OPERATOR_ANSWER and not entry.get("met")


def stop_entries(conditions: Sequence[str]) -> list[dict[str, Any]]:
    """One unmet `stop` criterion per stop condition, a `check` an agent judges."""
    return [
        {"id": f"stop-{n}", "kind": "check", "gate": "stop", "subject": text, "met": False}
        for n, text in enumerate(conditions, 1)
    ]


def waits(entries: _Entries) -> list[dict[str, Any]]:
    """The entries the task actor reads: the `event` ones, which release a Waiting task."""
    return [each for each in entries if each["kind"] == EVENT]


def subjects(entries: _Entries) -> tuple[str, ...]:
    """The event subjects the Start Criteria wait on, in the order written."""
    return tuple(each["subject"] for each in entries if each["kind"] == EVENT and each["subject"])


def commits(entries: _Entries) -> dict[str, str]:
    """The commit each event subject waits for: only an event whose build contains it releases the task."""
    return {each["subject"]: each["commit"] for each in entries if each["kind"] == EVENT and each.get("commit")}


def accepting_met(entries: _Entries) -> frozenset[str]:
    """The event subjects whose park accepts an event recorded before it (`acceptMet`): the rest wait for a newer one."""
    return frozenset(each["subject"] for each in entries if each["kind"] == EVENT and each.get("acceptMet") is True)
