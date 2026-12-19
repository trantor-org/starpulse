"""A task's Start Criteria: the stored field naming the event subjects a Waiting task waits on, or an operator's answer.

Each entry is `{id, kind, subject}`, `kind` the condition type (`event`, `operator_answer`, `check`, `pushback` or `milestone`), with an
optional `gate` (`start`, the default, or `stop`), `met`, `evidence`, `ask`, `commit`, `acceptMet` and `expectBy`. An `event` entry's `subject` is the event (`starpulse.<board>.<entity>.<id>.<event>`) the
task actor waits on, so the first event of any of them releases the task; no command evaluates them. A `milestone`
entry's `subject` is a milestone key: the task actor waits on it as `milestone:<key>`, met once the milestone holds
another task and every other task in it is Done or Archived.
"""

import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # annotation only: a native board loads no pydantic model
    from starpulse.contracts.operator_ask import OperatorAnswer, OperatorAsk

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
    "stop_entries",
    "subjects",
    "waits",
    "withdrawn",
    "written",
]

EVENT = "event"
MILESTONE = "milestone"
#: The kinds whose entries gate a Waiting task.
WAITS = (EVENT, MILESTONE)
_MILESTONE_WAIT = "milestone:"
PUSHBACK = "pushback"
OPERATOR_ANSWER = "operator_answer"
#: The edit change, no record field, that drops the unmet `operator_answer` criterion of an ask its holder withdrew.
WITHDRAW_ASK = "withdrawAsk"
#: The edit change, no record field, that drops the `check` stop criteria of a description naming no stop condition.
CLEAR_STOPS = "clearStops"
_Entries = Sequence[dict[str, Any]]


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


def written(held: _Entries, entries: _Entries | None, ask: OperatorAsk | None) -> list[dict[str, Any]]:
    """What a write stores over `held`. `entries` replace the held ones of their own kind and gate, `[]` the event
    waits; an `ask` not already held unmet adds the unmet `operator_answer` criterion that replaces the earlier one."""
    replaced = set() if entries is None else {_scope(each) for each in entries} or {(EVENT, "start")}
    replaced = {scope for scope in replaced if scope[0] != PUSHBACK}
    added = [each for each in entries or [] if each["kind"] != PUSHBACK]
    added += _declared(held, entries or [])
    if ask and not any(_unmet_answer(each) and each.get("ask") == ask for each in held):
        entry = {
            "id": "operator-answer",
            "kind": OPERATOR_ANSWER,
            "gate": "start",
            "subject": ask["question"],
            "ask": ask,
            "met": False,
        }
        added = [*(each for each in added if each["kind"] != OPERATOR_ANSWER), entry]
        replaced.add(_scope(entry))
    return [*(each for each in held if _scope(each) not in replaced), *added]


def _declared(held: _Entries, entries: _Entries) -> list[dict[str, Any]]:
    """The pushbacks of `entries` not yet held, stamped now. A declaration is written once: none is changed or dropped."""
    stored = {each["id"]: each for each in held if each["kind"] == PUSHBACK}
    new = []
    for each in (each for each in entries if each["kind"] == PUSHBACK):
        if (was := stored.get(each["id"])) is None:
            new.append({**each, "gate": "stop", "at": time.time()})
        elif any(each.get(key) != was.get(key) for key in ("subject", "needsCommit")):
            raise ValueError(f"the declaration of {each['id']} cannot change once written")
    return new


def _scope(entry: dict[str, Any]) -> tuple[str, str]:
    return entry["kind"], entry.get("gate", "start")


def asks(entries: _Entries) -> list[OperatorAsk | str | None]:
    """The asks the `operator_answer` criteria hold, whether answered or not: an ask with any changed field is another
    one even when its question is the same."""
    return [each.get("ask") for each in entries if each["kind"] == OPERATOR_ANSWER]


def meet_answer(held: _Entries, answer: OperatorAnswer) -> None:
    """Mark the unmet `operator_answer` criterion met by `answer`: its line is the evidence, its words, choice and the
    session that recorded it (else the one a `harness:session#turn` citation names) are kept as fields."""
    session = dict(answer).get("writer") or answer["citation"].partition(":")[2].partition("#")[0]
    line = f"Operator answer ({answer['citation']}): {answer['words']}"
    for each in held:
        if _unmet_answer(each):
            each |= {
                "met": True,
                "evidence": line,
                "session": session,
                "words": answer["words"],
                "choice": answer["choice"],
            }


def answer_of(entries: _Entries, ask: OperatorAsk | None = None) -> dict[str, Any] | None:
    """The met `operator_answer` criterion, the one that answered `ask` when it is given; None with none."""
    return next(
        (
            each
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
    return [each for each in entries if not _unmet_answer(each)]


def _unmet_answer(entry: dict[str, Any]) -> bool:
    return entry["kind"] == OPERATOR_ANSWER and not entry.get("met")


def stop_entries(conditions: Sequence[str]) -> list[dict[str, Any]]:
    """One unmet `stop` criterion per stop condition, a `check` an agent judges."""
    return [
        {"id": f"stop-{n}", "kind": "check", "gate": "stop", "subject": text, "met": False}
        for n, text in enumerate(conditions, 1)
    ]


def cleared_stops(entries: _Entries) -> list[dict[str, Any]]:
    """`entries` without the `stop` criteria `stop_entries` makes."""
    return [each for each in entries if _scope(each) != ("check", "stop")]


def waits(entries: _Entries) -> list[dict[str, Any]]:
    """The entries the task actor reads: the `event` and `milestone` ones, which release a Waiting task."""
    return [each for each in entries if each["kind"] in WAITS]


def subjects(entries: _Entries) -> tuple[str, ...]:
    """The subjects the Start Criteria wait on, in the order written: an event's own, a milestone's `milestone_wait`."""
    return tuple(
        each["subject"] if each["kind"] == EVENT else milestone_wait(each["subject"])
        for each in entries
        if each["kind"] in WAITS and each["subject"]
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
