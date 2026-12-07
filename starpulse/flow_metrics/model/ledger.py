"""The per-session ledger: a session's step rows and its `cost` and `spend` folds, advanced one export at a time.

A session's folds are pure functions of its signals, and StarPulse keeps no signal past its fold. The ledger is the
state that lets an export be folded without the signals before it: the raw signals of the stretch not yet settled (the
tail), the `carry` the settled stretch ends on, and what the settled step rows add up to, so folding the tail from them
gives what folding the whole session gives. A bound session's settled rows are given out once and not kept in the state: `done`
holds their `calls` and `cost` totals and the case they leave open. An unbound session keeps the rows themselves, for
its binding to name.

`apply` merges an export into the tail, settles a prefix of it, and returns the rows of the whole session. A prefix
settles only at a cut where nothing is in flight: every signal of the prefix ended before any of the rest began, and
every call of either part has a request that began at or before it in the same part. There is no settle window: order
is not tracked, only the state a signal's spend was in. A session that ends settles its whole tail. A signal at or
before the last cut is dropped, so an export replayed a day later changes nothing, and one whose key the tail holds is
dropped as a replay. A signal that arrives after the cut it belongs before is not folded as the whole session would
have: the ledger gives up exactness there rather than keep every signal.

A session's task is the one the board's task actor bound it to when it dispatched it (`bound`, None for a session the
board never dispatched): every step of the session bills to it from its first request, and a session with none bills to
no task whatever it claims or checks out. A settled row folded before the binding landed takes the task when it does.

The carry is the skill in force, the last shell command a call ran (the repeat check), and the bound task's first claim
and compaction times.
"""

import math
from collections.abc import Iterable
from dataclasses import asdict
from typing import Any, NamedTuple

from starpulse.contracts.signals import Signal, signal_of
from starpulse.flow_metrics.model.steps import NO_SKILL, owned_of, session_totals
from starpulse.flow_metrics.model.traces import cases_of

__all__ = ["Folded", "apply", "cost_of", "given", "spend_of", "steps_of"]

_EDITS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "StrReplace"}
_CALLS = {"tool", "skill", "decision"}


class Folded(NamedTuple):
    """`state`, what to store for the session; `rows`, the step rows this fold holds, settled then open, the first
    `settled` of them the settled ones; `carry`, the carry at the end of the open rows; `done`, the totals of the rows
    ahead of `rows`, no longer kept; `late`, the keys of the settled rows a binding has just named."""

    state: dict[str, Any]
    rows: list[dict[str, Any]]
    carry: dict[str, Any]
    settled: int
    done: dict[str, Any]
    late: frozenset[str] = frozenset()


def _carry() -> dict[str, Any]:
    return {
        "skill": NO_SKILL,
        "before": None,
        "claims": {},
        "compactions": {},
    }


def _nothing() -> dict[str, Any]:
    return {"calls": None, "cost": [], "case": None}


def _repeats(calls: Iterable[Signal], before: str | None) -> tuple[set[str], str | None]:
    """The keys of the shell results among `calls`, oldest first, whose command is the one of the call before (`before`
    for the first), and the command of the last call."""
    repeated = set()
    for call in sorted((c for c in calls if c.kind == "tool"), key=lambda c: c.time):
        if call.command and call.command == before:
            repeated.add(call.key)
        before = call.command or None
    return repeated, before


def _fold(
    signals: list[Signal],
    carry: dict[str, Any] | None,
    bound: str | None,
    bound_at: float | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The rows of `signals`, a stretch of one session, and the carry at its end, `carry` being the one its earlier
    stretch ended on (None for the session's first). Every signal belongs to `bound`, the task the session was
    dispatched on, or to none when it is None."""
    held = carry or _carry()
    owned = owned_of([(bound, s) for s in signals], held["skill"])
    kept = [o for o in owned if o.step["captured"] and o.step["origin"] != "auxiliary"]
    repeated, before = _repeats((c for o in kept for c in o.calls), held["before"])
    rows = [
        {
            "step": o.step,
            "agent_s": o.seconds + sum(c.seconds for c in o.calls if c.kind == "tool"),
            "wasted": any((c.kind in {"tool", "decision"} and not c.ok) or c.key in repeated for c in o.calls),
            "edits": any(c.kind == "tool" and c.name in _EDITS for c in o.calls),
            "named": bound is not None,
        }
        for o in owned
    ]
    claims = dict(held["claims"])
    if bound and bound_at is not None:
        claims[bound] = bound_at
    compactions = {task: list(times) for task, times in held["compactions"].items()}
    for s in signals if bound else ():
        if s.kind == "compaction":
            compactions.setdefault(bound, []).append(s.time)
    return rows, {
        "skill": owned[-1].step["skill"] if owned else held["skill"],
        "before": before,
        "claims": claims,
        "compactions": compactions,
    }


def _start(s: Signal) -> float:
    return s.time - s.seconds if s.kind == "request" or s.kind in _CALLS else s.time


def _settle_point(raw: list[Signal], settled: bool) -> int:
    """How many of `raw`, oldest first, can settle: the most of them that is a cut (see the module docstring), or 0."""
    n = len(raw)
    after = [(math.inf, math.inf, math.inf)] * (n + 1)  # the earliest start of any signal, request and call after i
    for i in range(n - 1, -1, -1):
        start, s = _start(raw[i]), raw[i]
        after[i] = (
            min(after[i + 1][0], start),
            min(after[i + 1][1], start if s.kind == "request" else math.inf),
            min(after[i + 1][2], start if s.kind in _CALLS else math.inf),
        )
    before = [(math.inf, math.inf)]  # the earliest start of any request and call before i
    for s in raw:
        before.append(
            (
                min(before[-1][0], _start(s) if s.kind == "request" else math.inf),
                min(before[-1][1], _start(s) if s.kind in _CALLS else math.inf),
            )
        )
    for p in range(n - 1, 0, -1):
        ends_first = raw[p - 1].time < after[p][0]
        rest_owned = after[p][1] <= after[p][2]
        prefix_owned = before[p][0] <= before[p][1] or (not settled and before[p][0] < math.inf)
        if ends_first and rest_owned and prefix_owned:
            return p
    return 0


def apply(
    state: dict[str, Any] | None,
    incoming: Iterable[Signal],
    ended: bool = False,
    *,
    bound: str | None,
    bound_at: float | None = None,
) -> Folded:
    """`state`, one session's stored ledger (None for its first export), advanced by `incoming`, the signals an export
    brings, and settled whole when the session `ended`, for a session `bound` to a task (None when the board never
    dispatched it) at `bound_at`, the task's claim time; see the module docstring."""
    held = state or {"rows": [], "tail": [], "cut": None, "carry": None}
    cut, tail, done = held["cut"], held["tail"], held.get("done")
    known = {s["key"]: s for s in tail}  # a signal held over is stored again as it was read, not converted back
    fresh = []
    for s in incoming:
        if (cut is None or s.time > cut) and s.key not in known:
            known[s.key] = None
            fresh.append(s)
    raw = sorted([*map(signal_of, tail), *fresh], key=lambda s: s.time)
    settled, carry = held["rows"], held["carry"]
    p = len(raw) if ended else _settle_point(raw, bool(settled or done))
    if p:
        added, carry = _fold(raw[:p], carry, bound, bound_at)
        settled, cut = [*settled, *added], raw[p - 1].time
    open_rows, end = _fold(raw[p:], carry, bound, bound_at)
    late = []
    if bound:  # a binding that landed after rows settled bills them too
        late = [row["step"]["key"] for row in settled if not row["named"]]
        settled = [{**row, "named": True, "step": {**row["step"], "task": bound}} for row in settled]
    stored = {
        "rows": [] if bound else settled,
        "tail": [known[s.key] or asdict(s) for s in raw[p:]],
        "cut": cut,
        "carry": carry,
    }
    after = _done_with(done, settled) if bound and settled else done
    if after:
        stored["done"] = after
    before = done or _nothing()
    return Folded(stored, [*settled, *open_rows], end, len(settled), before, frozenset(late))


def _done_with(done: dict[str, Any] | None, rows: list[dict[str, Any]]) -> dict[str, Any]:
    held = done or _nothing()
    cases = cases_of(rows, held["case"])
    return {
        "calls": session_totals(steps_of(rows), held["calls"]),
        "cost": cost_of(rows, held["cost"]),
        "case": cases[-1] if cases else None,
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


def spend_of(folded: Folded, harness: str, session: str) -> dict[str, Any]:
    """The `spend` fold of the session `session` of `harness`: its captured, non-auxiliary steps that belong to a
    task, each with whether it `edits`, and the task's first claim time and compaction times, as plain JSON data
    `combine_spend` reads."""
    return {
        "harness": harness,
        "session": session,
        "steps": [{**row["step"], "edits": row["edits"]} for row in folded.rows if _spent(row) and row["step"]["task"]],
        "claims": folded.carry["claims"],
        "compactions": folded.carry["compactions"],
    }


def _spent(row: dict[str, Any]) -> bool:
    return row["step"]["captured"] and row["step"]["origin"] != "auxiliary"


def given(
    state: dict[str, Any] | None, folded: Folded
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[str]]:
    """The captured, non-auxiliary steps of `folded` that the session's stored `state` (None for its first export) has
    not given out yet: those a task's Stays take, which name a task at or after the session's first naming signal, and
    those none does; then the request keys to store under `given`, of the steps past the settle cut a later export may
    meet again, and under `pending`, of those among them no Stay took, which a later export may name. A pending step,
    or a settled one in `folded.late`, is taken, once, by the export that names it."""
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
        named = bool(step["task"] and row["named"])
        if step["key"] in waiting or step["key"] in folded.late:
            if named:
                taken.append(step)
        elif (cut is None or step["at"] > cut) and step["key"] not in held:
            (taken if named else untaken).append(step)
        if now is None or step["at"] > now:
            kept.append(step["key"])
            if not named:
                pending.append(step["key"])
    return taken, untaken, kept, pending
