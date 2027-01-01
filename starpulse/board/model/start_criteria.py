"""A task's Start Criteria: the stored field naming the event subjects a Waiting task waits on, or an operator's answer.

Each entry is `{id, kind, subject}`, `kind` the condition type (`event`, `operator_answer`, `check`, `pushback` or `milestone`,
or one of two records that are no condition: `past_answer`, an earlier ask's answer, and `rejected_finding`), with an
optional `gate` (`start`, the default, or `stop`), `met`, `evidence`, `ask`, `commit`, `acceptMet`, `expectBy` and `by`. An `event` entry's `subject` is the event (`starpulse.<board>.<entity>.<id>.<event>`) the
task actor waits on, and the first event of any of them clears the one wait they make; no command evaluates them. A `milestone`
entry's `subject` is a milestone key: the task actor waits on it as `milestone:<key>`, met once the milestone holds
another task and every other task in it is Done or Archived.
"""

import json
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import _starpulse_board

from starpulse.contracts.values.store_values import ENTRY_WAITS
from starpulse.contracts.values.task_values import Choice, CriteriaKind, Gate

if TYPE_CHECKING:  # annotation only: a native board loads no pydantic model
    from starpulse.contracts.tasks.operator_ask import OperatorAnswer, OperatorAsk

__all__ = [
    "OPERATOR_ANSWER",
    "accepting_met",
    "answer_of",
    "asks",
    "authored",
    "cleared_stops",
    "commits",
    "expect_dates",
    "meet_answer",
    "released",
    "spent",
    "stop_conditions",
    "stop_entries",
    "subjects",
    "waits",
    "withdrawn",
    "written",
]

EVENT = CriteriaKind.EVENT
MILESTONE = CriteriaKind.MILESTONE
#: The kinds whose entries gate a Waiting task.
WAITS = ENTRY_WAITS
_MILESTONE_WAIT = "milestone:"
PUSHBACK = CriteriaKind.PUSHBACK
#: The kinds that record history and are no criterion.
_RECORDS = (CriteriaKind.PAST_ANSWER, CriteriaKind.REJECTED_FINDING)
OPERATOR_ANSWER = CriteriaKind.OPERATOR_ANSWER
#: The edit change, no record field, that drops the unmet `operator_answer` criterion of an ask its holder withdrew.
WITHDRAW_ASK = "withdrawAsk"
#: The edit change, no record field, that drops the `check` stop criteria of a description naming no stop condition.
CLEAR_STOPS = "clearStops"
#: The edit change, no record field, naming the wait kinds whose held waits it removes: left out of a list, or past.
DROP_WAITS = "dropWaits"
_Entries = Sequence[dict[str, Any]]


def expect_dates(entries: _Entries) -> list[str]:
    """The `expectBy` dates the Start Criteria declare, in the order written."""
    return [each["expectBy"] for each in entries if each.get("expectBy")]


def authored(entries: _Entries) -> list[dict[str, Any]]:
    """The start-gate Start Criteria as the record serves them, `{id, kind, expr}`, `expr` the subject waited on, with the
    `status` of one that holds a `met` state. A `past_answer` or `rejected_finding` is a record, not a criterion, so none
    is among them."""
    return [
        {"id": each["id"], "kind": each["kind"], "expr": each["subject"]}
        | ({"status": "met" if each["met"] else "unmet"} if "met" in each else {})
        for each in entries
        if each.get("gate", Gate.START) == Gate.START and each["kind"] not in _RECORDS
    ]


def written(held: _Entries, entries: _Entries | None, ask: OperatorAsk | None) -> list[dict[str, Any]]:
    """What a write stores over `held`. `entries` replace the held ones of their own kind and gate, `[]` the event
    waits; an `ask` not already held unmet adds the unmet `operator_answer` criterion that replaces the earlier one,
    an answered one being kept as a `past_answer`."""
    return json.loads(
        _starpulse_board.written(
            _sent(held), None if entries is None else _sent(entries), _sent(ask) if ask else None, time.time()
        )
    )


def _sent(document: object) -> str:
    return json.dumps(document, default=str)


def asks(entries: _Entries) -> list[OperatorAsk | str | None]:
    """The asks the `operator_answer` criteria hold, whether answered or not: an ask with any changed field is another
    one even when its question is the same."""
    return [each.get("ask") for each in entries if each["kind"] == OPERATOR_ANSWER]


def meet_answer(held: _Entries, answer: OperatorAnswer) -> None:
    """Mark the unmet `operator_answer` criterion met by `answer`: its line is the evidence, its words, choice and the
    session that recorded it (else the one a `harness:session#turn` citation names) are kept as fields."""
    for entry, met in zip(
        held, json.loads(_starpulse_board.meet_answer(_sent(held), _sent(dict(answer)))), strict=True
    ):
        entry.update(met)


def answer_of(entries: _Entries, ask: OperatorAsk | None = None) -> dict[str, Any] | None:
    """The met `operator_answer` criterion, the one that answered `ask` when it is given; None with none. A stored one
    with no `choice` chose `other`."""
    return next(
        (
            {"choice": Choice.OTHER} | each
            for each in entries
            if each["kind"] == OPERATOR_ANSWER and each.get("met") and ask in (None, each.get("ask"))
        ),
        None,
    )


def answered(entries: _Entries) -> bool:
    """Whether an `operator_answer` criterion is met by a recorded answer."""
    return any(each["kind"] == OPERATOR_ANSWER and each.get("met") for each in entries)


def unanswered(entries: _Entries) -> bool:
    """Whether an `operator_answer` criterion is still unmet: the parked question has no recorded answer."""
    return any(_unmet_answer(each) for each in entries)


def withdrawn(entries: _Entries) -> list[dict[str, Any]]:
    """`entries` without the unmet `operator_answer` criterion: its ask was withdrawn, so no answer is owed."""
    return json.loads(_starpulse_board.withdrawn(_sent(entries)))


def _unmet_answer(entry: dict[str, Any]) -> bool:
    return entry["kind"] == OPERATOR_ANSWER and not entry.get("met")


def stop_entries(conditions: Sequence[str]) -> list[dict[str, Any]]:
    """One unmet `stop` criterion per stop condition, a `check` an agent judges."""
    return json.loads(_starpulse_board.stop_entries(list(conditions)))


def stop_conditions(description: str) -> list[dict[str, Any]]:
    """The `stop` criteria of the description's Stop Conditions section."""
    return stop_entries(_starpulse_board.section_items(description, "Stop Conditions"))


def cleared_stops(entries: _Entries) -> list[dict[str, Any]]:
    """`entries` without the `stop` criteria `stop_entries` makes."""
    return json.loads(_starpulse_board.cleared_stops(_sent(entries)))


def waits(entries: _Entries) -> list[dict[str, Any]]:
    """The entries the task actor reads: the unmet `event` and `milestone` ones, which release a Waiting task."""
    return [each for each in entries if each["kind"] in WAITS and not each.get("met")]


def spent(entries: _Entries) -> list[dict[str, Any]]:
    """The `milestone` entries marked met, which no park waits on again."""
    return [each | {"met": True} for each in entries if each["kind"] == MILESTONE]


def released(entries: _Entries) -> list[dict[str, Any]]:
    """The `event` and `milestone` entries, all marked met, which closes every wait of a released task. All of them, as
    a write replaces the held ones of their kind and gate."""
    return [each | {"met": True} for each in entries if each["kind"] in WAITS]


def open_waits(entries: _Entries) -> list[tuple[str, ...]]:
    """Each wait still to clear, as the subjects any one of which clears it: the events are one wait, each milestone
    its own."""
    events = tuple(each["subject"] for each in waits(entries) if each["kind"] == EVENT and each["subject"])
    milestones = [
        (milestone_wait(each["subject"]),) for each in waits(entries) if each["kind"] == MILESTONE and each["subject"]
    ]
    return ([events] if events else []) + milestones


def subjects(entries: _Entries) -> tuple[str, ...]:
    """The subjects the Start Criteria wait on, in the order written: an event's own, a milestone's `milestone_wait`."""
    return tuple(
        each["subject"] if each["kind"] == EVENT else milestone_wait(each["subject"])
        for each in waits(entries)
        if each["subject"]
    )


def milestone_wait(milestone: str) -> str:
    """The subject a wait on `milestone` is indexed under, whatever its case."""
    return f"{_MILESTONE_WAIT}{milestone.casefold()}"


def milestone_of(subject: str) -> str:
    """The milestone key a `milestone_wait` subject names, empty for an event subject."""
    return subject.removeprefix(_MILESTONE_WAIT) if subject.startswith(_MILESTONE_WAIT) else ""


def commits(entries: _Entries) -> dict[str, str]:
    """The commit each event subject waits for: only an event whose build contains it releases the task."""
    return {each["subject"]: each["commit"] for each in entries if each["kind"] == EVENT and each.get("commit")}


def accepting_met(entries: _Entries) -> frozenset[str]:
    """The event subjects whose park accepts an event recorded before it (`acceptMet`): the rest wait for a newer one."""
    return frozenset(each["subject"] for each in entries if each["kind"] == EVENT and each.get("acceptMet") is True)
