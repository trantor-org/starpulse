"""The per-session ledger: a session's step rows and its `cost` fold, advanced one export at a time.

A session's folds are pure functions of its signals, and StarPulse keeps no signal past its fold. The ledger is the
state that lets an export be folded without the signals before it: the raw signals of the stretch not yet settled (the
tail), the `carry` the settled stretch ends on, and what the settled step rows add up to, so folding the tail from them
gives what folding the whole session gives. A session's settled rows are given out once and not kept in the state, bound
or not: `done` holds their `calls` and `cost` totals and the case they leave open, so nothing waits for a binding that
may never land.

`apply` merges an export into the tail, settles a prefix of it, and returns the rows of the whole session. A prefix
settles only at a cut where nothing is in flight: every signal of the prefix ended before any of the rest began, the
prefix holds a request, and the rest holds one, begun at or before each of its calls. A request's calls may run after it
answers, so the last request stays raw with them. A call that ran on past a cut holds no later one back, and counts on
a request after it. There is no settle window: order is not tracked, only the state a signal's spend was in. A session
that ends settles its whole tail. A signal at or
before the last cut is dropped, so an export replayed a day later changes nothing, and one whose key the tail holds is
dropped as a replay. A signal that arrives after the cut it belongs before is not folded as the whole session would
have: the ledger gives up exactness there rather than keep every signal.

A session's task is the one the board's task actor bound it to when it dispatched it (`bound`, None for a session the
board never dispatched): every step of the session bills to it from its first request, and a session with none bills to
no task whatever it claims or checks out. A row settled before a binding landed keeps billing to no task.

A session with no binding whose export names a task to spend on (`Signal.spend_task`) bills to that one, kept in the state
for the exports and the end that name none. It helps on the task without building it, so no step of it is marked
`building` or as its opening step, and all of it is the phase's the task is in.

The carry is the skill in force, the last shell command a call ran (the repeat check) and whether a review round runs:
from a subagent launch until the next edit. A main-thread step outside a round is marked `building`, and so is every step
of a subagent that is no reviewer: `reviewers` holds the name patterns the project declares, and with none declared any
subagent may be one, as may one the export names `custom`, its own name hidden. The spend's phases read the mark in the
`qa` Stays. The compaction signals of a session billed to a task are given out once, as `Folded.compacted`, for the task's Trajectory
points to count; an unbound session's are not kept.
"""

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict
from fnmatch import fnmatchcase
from typing import Any, NamedTuple

from starpulse.contracts.sessions.signals import Signal, signal_of
from starpulse.history.model.steps import NO_SKILL, Owned, owned_of, profile_totals, session_totals
from starpulse.history.model.traces import cases_of

__all__ = ["SPENT", "Counting", "Folded", "apply", "cost_of", "given", "steps_of"]

#: The map of the `state` bucket whose entries name each task a fold added spend to, at the time it did: a reader that
#: keeps a task's sum follows it.
SPENT = "metrics.spent"
#: What the series count when a fold moves a session: the `cost` result counted before and now, and the `calls` ones.
Counting = Callable[[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None, dict[str, Any]], None]

_EDITS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "StrReplace"}
_CALLS = {"tool", "skill", "decision"}
_OUTCOMES = {"tool", "decision"}  # a call's decision arrives before it runs, its result after; each says if it was ok


class Folded(NamedTuple):
    """`state`, what to store for the session; `rows`, the step rows this fold holds, settled then open, the first
    `settled` of them the settled ones; `carry`, the carry at the end of the open rows; `done`, the totals of the rows
    ahead of `rows`, no longer kept; `compacted`, the times of the compactions the export brought to a session billed to a task;
    `closed`, the cases this fold's settled rows ended, each reported by the one fold that ends it, and `cut_short`, the
    case a session that ended left open (it ends with the session, so a second end reports none); `tail`, the signals the
    state keeps raw, by key, for the next fold to take as `built` instead of building each again from the stored fields;
    `task`, the one the session bills to."""

    state: dict[str, Any]
    rows: list[dict[str, Any]]
    carry: dict[str, Any]
    settled: int
    done: dict[str, Any]
    compacted: tuple[float, ...]
    closed: tuple[dict[str, Any], ...]
    cut_short: dict[str, Any] | None
    tail: dict[str, Signal]
    task: str | None


def _carry() -> dict[str, Any]:
    return {
        "skill": NO_SKILL,
        "before": None,
        "reviewing": False,
    }


def _nothing() -> dict[str, Any]:
    return {"calls": None, "cost": [], "profiles": {}, "case": None}


def _repeats(calls: Iterable[Signal], before: str | None) -> tuple[set[str], str | None]:
    """The keys of the shell results among `calls`, oldest first, whose command is the one of the call before (`before`
    for the first), and the command of the last call."""
    repeated = set()
    for call in sorted((c for c in calls if c.kind == "tool"), key=lambda c: c.time):
        if call.command and call.command == before:
            repeated.add(call.key)
        before = call.command or None
    return repeated, before


def _builds(o: Owned, reviewing: bool, reviewers: tuple[str, ...]) -> bool:
    if o.step["origin"] == "main":
        return not reviewing
    if not reviewers or o.helper in {"", "custom"}:
        return False
    return not any(fnmatchcase(o.helper, pattern) for pattern in reviewers)


def _fold(
    signals: list[Signal],
    carry: dict[str, Any] | None,
    bound: str | None,
    reviewers: tuple[str, ...],
    helping: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The rows of `signals`, a stretch of one session, and the carry at its end, `carry` being the one its earlier
    stretch ended on (None for the session's first). Every signal belongs to `bound`, the task the session bills to
    (the one it was dispatched on or names to spend on), or to none when it is None."""
    held = carry or _carry()
    owned = owned_of([(bound, s) for s in signals], held["skill"])
    kept = [o for o in owned if o.step["captured"] and o.step["origin"] != "auxiliary"]
    repeated, before = _repeats((c for o in kept for c in o.calls), held["before"])
    reviewing = held.get("reviewing", False)
    rows = []
    for o in owned:
        called = {c.name for c in o.calls if c.kind in _OUTCOMES and c.ok}
        # A call may be owned by a reviewer's request (`steps.owned_of`), so a side step starts and ends a round too.
        if "Agent" in called:
            reviewing = True
        elif called & _EDITS:
            reviewing = False
        rows.append(
            {
                "step": o.step | {"building": True} if not helping and _builds(o, reviewing, reviewers) else o.step,
                "agent_s": o.seconds + sum(c.seconds for c in o.calls if c.kind == "tool"),
                "wasted": any((c.kind in _OUTCOMES and not c.ok) or c.key in repeated for c in o.calls),
            }
        )
    skill = owned[-1].step["skill"] if owned else held["skill"]
    return rows, {"skill": skill, "before": before, "reviewing": reviewing}


def _start(s: Signal) -> float:
    return s.time - s.seconds if s.kind == "request" or s.kind in _CALLS else s.time


def _settle_point(raw: list[Signal]) -> int:
    """How many of `raw`, oldest first, can settle: the most of them that is a cut (see the module docstring), or 0."""
    n = len(raw)
    first = next((i for i, s in enumerate(raw) if s.kind == "request"), n)
    after = [(math.inf, math.inf, math.inf)] * (n + 1)  # the earliest start of any signal, request and call after i
    for i in range(n - 1, -1, -1):
        start, s = _start(raw[i]), raw[i]
        after[i] = (
            min(after[i + 1][0], start),
            min(after[i + 1][1], start if s.kind == "request" else math.inf),
            min(after[i + 1][2], start if s.kind in _CALLS else math.inf),
        )
    for p in range(n - 1, first, -1):  # a prefix past `first` holds a request
        start, request, call = after[p]
        if raw[p - 1].time < start and request < math.inf and request <= call:
            return p
    return 0


def apply(
    state: dict[str, Any] | None,
    incoming: Iterable[Signal],
    ended: bool = False,
    *,
    bound: str | None,
    built: Mapping[str, Signal] | None = None,
    reviewers: tuple[str, ...] = (),
) -> Folded:
    """`state`, one session's stored ledger (None for its first export), advanced by `incoming`, the signals an export
    brings, and settled whole when the session `ended`, for a session `bound` to a task (None when the board never
    dispatched it), a subagent whose name matches one of `reviewers` being a reviewer; see the module docstring."""
    held = state or {"rows": [], "tail": [], "cut": None, "carry": None, "opening": ""}
    incoming = list(incoming)
    named = held.get("spend_task") or next((s.spend_task for s in incoming if s.spend_task), "")
    helping = bool(named) and not bound
    task = bound or named or None
    cut, tail, done = held["cut"], held["tail"], held.get("done")
    known = {s["key"]: s for s in tail}  # a signal held over is stored again as it was read, not converted back
    fresh = []
    for s in incoming:
        if (cut is None or s.time > cut) and s.key not in known:
            known[s.key] = None
            fresh.append(s)
    built = built or {}
    raw = sorted([*(built.get(s["key"]) or signal_of(s) for s in tail), *fresh], key=lambda s: s.time)
    settled, carry = held["rows"], held["carry"]
    p = len(raw) if ended else _settle_point(raw)
    if p:
        added, carry = _fold(raw[:p], carry, task, reviewers, helping)
        settled, cut = [*settled, *added], raw[p - 1].time
    open_rows, end = _fold(raw[p:], carry, task, reviewers, helping)
    stored = {
        "rows": [],
        "tail": [known[s.key] or asdict(s) for s in raw[p:]],
        "cut": cut,
        "carry": carry,
    }
    if named:
        stored["spend_task"] = named
    # "" until the session's first main-thread step is seen; a ledger stored before the key was marks no step
    if (opening := None if helping else held.get("opening")) is not None:
        seen = (r["step"]["key"] for r in [*settled, *open_rows] if _spent(r) and r["step"]["origin"] == "main")
        stored["opening"] = opening or next(seen, "")
    before = done or _nothing()
    cases = cases_of(settled, before["case"]) if settled or ended else []
    left = None if ended else cases.pop() if cases else None
    cut_short = cases.pop() if ended and cases else None
    after = _done_with(before, settled, left) if settled or ended else done
    if after:
        stored["done"] = after
    compacted = tuple(s.time for s in fresh if s.kind == "compaction") if task else ()
    kept = {s.key: s for s in raw[p:]}
    return Folded(
        stored, [*settled, *open_rows], end, len(settled), before, compacted, tuple(cases), cut_short, kept, task
    )


def _done_with(held: dict[str, Any], rows: list[dict[str, Any]], case: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "calls": session_totals(steps_of(rows), held["calls"]),
        "cost": cost_of(rows, held["cost"]),
        "profiles": profile_totals(steps_of(rows), held.get("profiles")),
        "case": case,
    }


def steps_of(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The step rows of a session as plain JSON data; no fold of them is stored."""
    return [row["step"] for row in rows]


def cost_of(rows: list[dict[str, Any]], before: Iterable[dict[str, Any]] = ()) -> list[dict[str, Any]]:
    """The `cost` fold of a session: one row per (task, skill) of its steps, as plain JSON data, with the steps, the
    subagent's, the wasted ones, the seconds and the peak context `transition_cost` sums per cell. `before` is the fold
    of the rows ahead of `rows`, which these are added to."""
    cost: dict[tuple[str | None, str], dict[str, Any]] = {(c["task"], c["skill"]): {**c} for c in before}
    for row in rows:
        step = row["step"]
        if not step["captured"] or step["origin"] == "auxiliary":
            continue
        part = cost.setdefault(
            (step["task"], step["skill"]),
            {
                "task": step["task"],
                "skill": step["skill"],
                "steps": 0,
                "side_steps": 0,
                "wasted_steps": 0,
                "agent_s": 0.0,
                "peak_context": 0,
            },
        )
        tokens = step["tokens"]
        part["steps"] += 1
        part["side_steps"] += step["origin"] == "side"
        part["wasted_steps"] += row["wasted"]
        part["agent_s"] += row["agent_s"]
        part["peak_context"] = max(part["peak_context"], tokens["input"] + tokens["cache_read"] + tokens["cache_write"])
    return list(cost.values())


def _spent(row: dict[str, Any]) -> bool:
    return row["step"]["captured"] and row["step"]["origin"] != "auxiliary"


def given(
    state: dict[str, Any] | None, folded: Folded
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[str]]:
    """The captured, non-auxiliary steps of `folded` that the session's stored `state` (None for its first export) has
    not given out yet: those a task's Stays take, which name a task at or after the session's first naming signal, and
    those none does; then the request keys to store under `given`, of the steps past the settle cut a later export may
    meet again, and under `pending`, of those among them no Stay took, which a later export may name. A pending
    step is taken, once, by the export that names it. The session's opening step says so as `opening`."""
    cut = state["cut"] if state else None
    held = set(state.get("given", ())) if state else set()
    waiting = set(state.get("pending", ())) if state else set()
    taken: list[dict[str, Any]] = []
    untaken: list[dict[str, Any]] = []
    now = folded.state["cut"]
    kept: list[str] = []
    pending: list[str] = []
    for row in folded.rows:
        if not _spent(row):
            continue
        step = row["step"]
        if step["key"] == folded.state.get("opening"):
            step = step | {"opening": True}
        named = bool(step["task"])
        if step["key"] in waiting:
            if named:
                taken.append(step)
        elif (cut is None or step["at"] > cut) and step["key"] not in held:
            (taken if named else untaken).append(step)
        if now is None or step["at"] > now:
            kept.append(step["key"])
            if not named:
                pending.append(step["key"])
    return taken, untaken, kept, pending
