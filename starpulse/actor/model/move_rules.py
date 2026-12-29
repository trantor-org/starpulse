"""What a watched fact holds for a task: a field's answer, or a condition's judgement on the stored fields it reads.

A condition is the `rule_key` of a move rule's blocks. The fields StarPulse works out (`derivation.FIELDS`) are read
only as far as the blocks before them pass, and stored on the task; every other field is the task record's own.
"""

import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from functools import lru_cache
from typing import Any

from _starpulse_machines import Conditions

from starpulse.actor.model.derivation import FIELDS, REQUESTS, Agent, Held, TaskFacts
from starpulse.board.model.bindings import SESSION_FIELDS, rule_key, tokens
from starpulse.board.model.task_fields import RECORD_FIELDS

__all__ = ["holds", "met", "reads_field", "session_field", "watches_field"]

#: The fields that only test: a move they allow records the words of another field.
_WORDLESS = frozenset(("question", "dependency_finished", "reviewable", "open_turn"))
#: The fields whose held value the task actor unpacks, so it outranks the words of another field a rule tests.
_UNPACKED = frozenset(
    [
        "dispatch_in",
        "dispatch_held",
        "lost_session",
        "lost_again",
        "idle_settle",
        "failed_start",
        "failing_pulls",
        "closed_pulls",
        "unmet_sign_off",
        "board_start_failure",
    ]
)
#: The fields whose value is the list that identifies it; the rest but `unused_answer` are true.
_LISTED = frozenset(("open_dependencies", "heard_waits", "moot_question"))


@lru_cache(maxsize=1024)
def _compiled(block: str) -> tuple[Conditions, int]:
    conditions = Conditions()
    return conditions, conditions.add(block)


def _clauses(block: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    if "subject" in block:
        yield block
        return
    for blocks in block.values():
        for each in blocks or ():
            yield from _clauses(each)


def _worked_out(clause: Mapping[str, Any]) -> tuple[str, ...]:
    """The keys of `FIELDS` a clause on the task reads."""
    field = clause["field"]
    if field != "requests":
        return (field,) if field in FIELDS else ()
    if clause["op"] == "has":
        key = f"requests:{clause['value']}"
        return (key,) if key in FIELDS else ()
    return REQUESTS


def _judge(facts: TaskFacts, agent: Agent, rule: str, read: Callable[[str], Held]) -> Held:
    """What the condition `rule` keys holds for `agent`: what identifies the first of the fields it tests as present that
    records words, and those words. An `all` is judged block by block, so a field behind a failed block is never worked out. Each field
    worked out is stored on the task."""
    condition = json.loads(rule)
    worked: dict[str, Held] = {}
    for block in condition.get("all", [condition]):
        record: dict[str, Any] = {}
        for clause in _clauses(block):
            if clause["subject"] != "task":
                continue
            field = clause["field"]
            for key in _worked_out(clause):
                if key not in worked:
                    worked[key] = read(key)
            if field == "requests" or field in FIELDS:
                record[field] = _value(field, worked)
            elif field == "status":  # a policy names a state by key
                record[field] = facts.roles.keyed(agent["state"])
            else:
                record[field] = agent.get(RECORD_FIELDS.get(field, field))
        conditions, number = _compiled(json.dumps(block))
        if not conditions.holds(number, json.dumps({"task": [record]}, default=str)):
            _store(facts, agent, worked)
            return None
    _store(facts, agent, worked)
    # a field tested as absent, or beside a running turn, may hold something and is not what moves the task
    present = tokens(rule) - _WORDLESS
    moving = [key for clause in _clauses(condition) for key in _worked_out(clause) if key in present]
    session = session_field(rule)

    def behind(key: str) -> tuple[bool, bool, bool]:
        # a passed deadline holds the ask its move writes, and the rest of `_UNPACKED` what carries their move out
        return key != session, key != "past_deadline", key not in _UNPACKED

    return next((held for key in sorted(moving, key=behind) if (held := worked.get(key))), None) or (True, "")


def _value(field: str, worked: Mapping[str, Held]) -> Any:
    """The value of `field` as the task stores it, None while it holds nothing."""
    if field == "requests":
        return [key.partition(":")[2] for key, held in worked.items() if key.startswith("requests:") and held] or None
    if not (held := worked.get(field)):
        return None
    if field in _LISTED:
        return [held[0]] if isinstance(held[0], str) else list(held[0]) or True
    return (held[0] or True) if field == "unused_answer" else True


def _store(facts: TaskFacts, agent: Agent, worked: Mapping[str, Held]) -> None:
    fields = {key: _value(key, worked) for key in worked if not key.startswith("requests:")}
    if asked := {key.partition(":")[2] for key in worked if key.startswith("requests:")}:
        # a rule reads one kind of request, so the other kinds stay as an earlier rule stored them
        kept = facts.memory(agent["id"]).get("fields", {}).get("requests") or []
        held = {kind for kind in asked if worked[f"requests:{kind}"]}
        fields["requests"] = sorted(held.union(kept) - (asked - held)) or None
    facts.keep_fields(agent["id"], fields)


def holds(facts: TaskFacts, agent: Agent, fact: str, read: Callable[[str], Held] | None = None) -> Held:
    """What `fact` holds for `agent`, a key of `FIELDS` or the `rule_key` of a condition; None for one nothing answers.
    `read` answers a key of `FIELDS` in place of working it out."""
    read = read or (lambda key: FIELDS[key](facts, agent))
    if fact.startswith("{"):
        return _judge(facts, agent, fact, read)
    return read(fact) if fact in FIELDS else None


def met(facts: TaskFacts, agent: Agent, fact: str, read: Callable[[str], Held] | None = None) -> str:
    """The watched `fact` with, where it holds for `agent`, only the blocks of each `any` that hold: a rule is carried out
    as what is true of the task, never as an alternative that is not. `read` is that of `holds`."""
    reader: Callable[[str], Held] = read or (lambda key: FIELDS[key](facts, agent))
    if '"any"' not in fact or _judge(facts, agent, fact, reader) is None:
        return fact

    def holding(block: Mapping[str, Any]) -> Mapping[str, Any]:
        if "subject" in block:
            return block
        kept = dict(block)
        if block.get("any"):
            kept["any"] = [
                holding(each) for each in block["any"] if _judge(facts, agent, rule_key({"all": [each]}), reader)
            ]
        if block.get("all"):
            kept["all"] = [holding(each) for each in block["all"]]
        return kept

    return rule_key(holding(json.loads(fact)))


def reads_field(fact: str, *fields: str) -> bool:
    """Whether the watched `fact` is a condition that tests one of `fields` as present, or the name of one."""
    return not tokens(fact).isdisjoint(fields)


def session_field(fact: str) -> str:
    """The one session field the watched `fact` is carried out as, the same for every reader; empty where it tests none."""
    return min(tokens(fact) & SESSION_FIELDS, default="")


def watches_field(watches: Iterable[str], field: str) -> bool:
    """Whether a rule among a lane's `watches` reads `field`."""
    return any(reads_field(fact, field) for fact in watches)
