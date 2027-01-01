"""Per-step records: one row per model request, with the skill in force, the calls it made and its tokens.

A step is a `request` signal, whichever thread made it (`origin` says which). Its calls are the `tool` signals it
issued, and it carries the activities they performed and one key each: a shell call's stored command (the text the
instance's redactor left, or its hash without a redactor), else the tool's name. Its task is the one the board
dispatched the session to, or none.

The export's order cannot say which request issued a call: Claude Code starts a tool while the response is still
streaming and logs the request when the stream ends, so a result can come before its own request. A call belongs to
the latest request that started (its time less its duration) at or before the call started; a call that started
before every request of the window belongs to the first. Steps of one subagent that overlap another's can take each
other's calls.

The skill in force is the one the most recent `skill` signal named, counting the loads the step itself issued: a
skill is in force from the step that loads it until the next load, the same charge `bin/skill_step_census.py`
makes from transcripts, and `none` before any load.
"""

from bisect import bisect_right
from collections import Counter
from typing import Any, NamedTuple

from starpulse.contracts.sessions.signals import Signal
from starpulse.history.model.spend import wte

__all__ = ["NO_SKILL", "Owned", "owned_of", "profile_of_most", "profile_totals", "session_increase", "session_totals"]

#: The skill of a step taken before the session loaded any.
NO_SKILL = "none"
_TOKENS = ("input", "output", "cache_read", "cache_write", "reasoning")
_PROMPT = ("input", "cache_read", "cache_write")


class Owned(NamedTuple):
    """A step row, the seconds its request took, the `tool`, `skill` and `decision` signals it owns and the name of the
    subagent that made it, empty for the main thread and a background call."""

    step: dict[str, Any]
    seconds: float
    calls: list[Signal]
    helper: str


def _step(task: str | None, s: Signal) -> dict[str, Any]:
    return {
        "harness": s.harness,
        "session": s.session,
        "key": s.key,
        "task": task,
        "at": s.time,
        "model": s.model,
        "effort": s.effort,
        "origin": s.origin,
        "background": s.origin == "side" and not s.agent_id,
        "skill": NO_SKILL,
        "activities": [],
        "keys": [],
        "tokens": {name: getattr(s, name) for name in _TOKENS},
        "cost": s.cost,
        "captured": s.captured,
        "eval": s.eval,
    }


def owned_of(pairs: list[tuple[str | None, Signal]], skill: str = NO_SKILL) -> list[Owned]:
    """Each model request of one session's attributed signals `pairs`, oldest first, with the `tool`, `skill` and
    `decision` signals it owns, in the order they were exported; `skill` is the one in force before the first."""
    steps: list[dict[str, Any]] = []
    seconds: list[float] = []
    helpers: list[str] = []
    starts: list[float] = []
    calls: list[Signal] = []
    for task, s in pairs:
        if s.kind == "request":
            steps.append(_step(task, s))
            seconds.append(s.seconds)
            helpers.append(s.agent if s.agent_id else "")
            starts.append(s.time - s.seconds)
        elif s.kind in {"tool", "skill", "decision"}:
            calls.append(s)
    if not steps:
        return []
    by_start = sorted(range(len(steps)), key=starts.__getitem__)
    sorted_starts = [starts[i] for i in by_start]
    loads: list[str | None] = [None] * len(steps)
    owned: list[list[Signal]] = [[] for _ in steps]
    for call in calls:
        owner = by_start[max(bisect_right(sorted_starts, call.time - call.seconds) - 1, 0)]
        owned[owner].append(call)
        if call.kind == "skill":
            loads[owner] = call.name
        elif call.kind == "tool":
            steps[owner]["activities"] += call.activities
            steps[owner]["keys"].append(call.command or call.name)
    current = skill
    for step, load in zip(steps, loads, strict=True):
        current = load or current
        step["skill"] = current
    return [Owned(*row) for row in zip(steps, seconds, owned, helpers, strict=True)]


def session_totals(steps: list[dict[str, Any]], before: dict[str, Any] | None = None) -> dict[str, Any]:
    """What the session series count of one session's step rows: its main-thread calls per activity, and the prompt
    tokens of its first main request that held any input (None when none did). `before` is the totals of the rows
    ahead of `steps`, which these are added to."""
    held = before or {"calls": {}, "prompt": None}
    main = [step for step in steps if step["origin"] == "main"]
    calls = Counter(held["calls"])
    calls.update(name for step in main for name in step["activities"])
    prompts = (prompt for step in main if (prompt := sum(step["tokens"][n] for n in _PROMPT)))
    return {"calls": dict(calls), "prompt": next(prompts, None) if held["prompt"] is None else held["prompt"]}


def profile_totals(steps: list[dict[str, Any]], before: dict[str, float] | None = None) -> dict[str, float]:
    """The `wte` of one session's main-thread step rows per `<model> <effort>` pair, those naming no model left out.
    `before` is the totals of the rows ahead of `steps`, which these are added to."""
    held = dict(before or {})
    for step in steps:
        if step["origin"] == "main" and step["model"]:
            pair = f"{step['model']} {step['effort']}"
            held[pair] = held.get(pair, 0.0) + wte(step)
    return held


def profile_of_most(totals: dict[str, float]) -> tuple[str, str | None] | None:
    """The `(model, effort)` that did most of the work `totals` holds, None when it holds none; an unrecorded effort
    reads as None."""
    if not totals:
        return None
    model, _, effort = max(totals, key=totals.__getitem__).partition(" ")
    return model, effort or None


def session_increase(before: dict[str, Any] | None, after: dict[str, Any]) -> tuple[dict[str, int], int | None]:
    """The calls per activity that `after`, a session's totals, adds to `before`, its totals when last counted, and its
    prompt tokens when `before` had none."""
    held = before or {"calls": {}, "prompt": None}
    calls = Counter(after["calls"]) - Counter(held["calls"])
    return dict(calls), after["prompt"] if held["prompt"] is None else None
