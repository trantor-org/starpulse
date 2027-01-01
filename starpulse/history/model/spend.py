"""The spend report: per task and phase, the tokens a task burned and what they weigh against the task's cell.

A phase is a stretch of a task's Stays (`stays.of_tasks`), each holding the running totals of the Trajectory points
inside it (a subagent's steps counted to its task, a session billed to a task from its first request): `setup` is what
the board machine's Stays hold before the build machine's WORKTREE_READY, less the work a `qa`, `deliver` or
`review_fix` Stay holds (that phase's, or `implement`'s where the rules below move it there), and each session's opening
step, its first main-thread request, whenever it ran; `discovery` is the build machine's `discovery` Stays; `qa`,
`deliver` and `review_fix` are the in-progress machine's Stays of those states, less, in `deliver`, the fixes made after
an `advised` qa round and before delivery's first gate and, in `qa`, the building: the main session's steps before a
subagent launch, or from an edit until the next one, and those of a subagent that is no QA lens or judge; `implement` is
the rest of what the board machine's Stays hold, those fixes and that building with it, and all of a task with no
WORKTREE_READY. A phase with no step, no compaction and no tokens is not reported, and a Stay of unknown spend counts for
nothing.

`wte` weighs a step's tokens as the provider prices them against one uncached input token of the step's model: an
output token 5, or 3 on Grok 4.7, a cache read at the model's multiplier (`_PRICES`), and a cache write 1.25 when it is
kept five minutes, 2 when one hour. A subagent's is kept five minutes; the main thread's one hour, unless the step's
`cost` is its five-minute price at one of its model's list prices (`_PRICES`). `task_wte` sums a task's phases. A cell
(kind x size x row `profile`) of at least `MIN_N` tasks has, per phase, a `phase_norm_wte`, the median `wte` of that
phase over the cell's tasks that ran it; a row whose profile cell is under `MIN_N` falls back to the mixed kind x size
cell, and its `norm_profile` says which cell it took (its own profile, `mixed`, or null with no norm). A phase over
`FLAG_RATIO` times it is `phase_above_norm`. A task's `norm_wte` sums the norms of the phases it ran, so a qa round is
weighed against peers' qa; a task that ran neither `qa` nor `deliver` (typically one closed with no PR, all its spend
in `implement`) takes instead its cell's whole-task median, the median of the peers' summed phase `wte` (their main
profile's cell with `MIN_N` of them, else the mixed one). A task over `FLAG_RATIO` times its `norm_wte` is
`above_norm`. A phase of turns alone (`whole_turns`) is never `phase_above_norm`, nor makes its task reviewed.

A phase's `background_models` are the `models` every step of which was a background call (a side request with no
subagent: the harness's own prompt suggestion or session title), still counted in its steps, tokens and `wte`.

A row's `profile` is the `<model>-<effort>` that spent the most `wte` in the phase, each `unknown` when unrecorded.

A task's main profile, which its record, its whole-task norm and its step medians go by, is the one that spent the most
building `wte` over the board machine's Stays (`built`, on each of its rows), so reviewers never name it; a task with no
building spend takes the one whose phases sum the most `wte`.

`views/adapters/outbound/spend/reply.py` states `phases` and `task_spend` again in SQL for one task's spend read, so a
change to a rule is made in both.
"""

import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from itertools import dropwhile, pairwise
from math import inf, isclose
from statistics import median
from typing import Any

from starpulse.contracts.tasks.classification import CI_WAIT, RED_CHECKS, TIMED_PHASES
from starpulse.contracts.values.state_values import MachineState
from starpulse.history.model.cells import MIN_N, cell_of, profile_of

__all__ = [
    "CLASSES",
    "FLAG_RATIO",
    "OPENED",
    "OWN_PHASES",
    "PEER_HOURS",
    "PHASES",
    "READY",
    "REVIEWED",
    "WHOLE",
    "Norms",
    "Peers",
    "Weight",
    "norms",
    "phases",
    "spent_profile",
    "task_spend",
    "time_in_phases",
    "weight",
    "why_no_norm",
    "wte",
]

#: A peer's phase row, as the norms weigh it: (task, phase) to its (profile, wte).
Peers = Mapping[tuple[str, str], tuple[str, float]]

#: A cell's medians by (phase, or `WHOLE` for a task's phases summed, and profile, or None for every profile mixed).
Norms = Mapping[tuple[str, str | None], float]

#: How far back, in hours, a cell's tasks finished before its newest to be in its norm, and how old that newest may be.
PEER_HOURS = 168.0
#: How many times its cell's median a task's weighted tokens must reach to be flagged.
FLAG_RATIO = 3
#: The phases a task passes through, in order.
PHASES = ("setup", MachineState.DISCOVERY, *TIMED_PHASES)
#: The build states WORKTREE_READY enters; history recorded before `discovery` holds `worktree_ready`.
READY = (MachineState.DISCOVERY, "worktree_ready")
#: The token classes a spend counts, each weighted in `wte`.
CLASSES = ("input", "output", "cache_read", "cache_write")
#: A model's list prices per million uncached input tokens, in dollars (two for one priced by prompt size, none where
#: none is held), and its output and cache-read price against one such token: `_ANY_PRICE` for a model not listed.
#: A cache write is priced by how long it is kept, not by model.
_HOUR_WRITE = 2.0
_FIVE_MINUTE_WRITE = 1.25
#: The first pattern that names a model wins, so a minor version stands above the pattern that also matches it.
_PRICES = (
    (re.compile(r"(?:fable|mythos)-5-1(?!\d)"), (10.0,), 5.0, 0.025),
    (re.compile(r"(?:fable|mythos)-5-2(?!\d)"), (8.0,), 5.0, 0.025),
    (re.compile(r"(?:fable|mythos)-5(?!\d)"), (10.0,), 5.0, 0.1),
    (re.compile(r"opus-5-[56](?!\d)"), (4.0,), 5.0, 0.05),
    (re.compile(r"opus-5(?!\d)"), (5.0,), 5.0, 0.1),
    (re.compile(r"opus-4-[5-8](?!\d)"), (5.0,), 5.0, 0.1),
    (re.compile(r"opus-4(?!\d)"), (15.0,), 5.0, 0.1),
    (re.compile(r"sonnet-5-[56](?!\d)"), (2.0,), 5.0, 0.05),
    (re.compile(r"sonnet-5(?!\d)"), (2.0,), 5.0, 0.1),
    (re.compile(r"sonnet-4(?!\d)"), (3.0,), 5.0, 0.1),
    (re.compile(r"haiku-5-5(?!\d)"), (0.1, 0.5), 5.0, 0.1),
    (re.compile(r"haiku-4-5(?!\d)"), (1.0,), 5.0, 0.1),
    (re.compile(r"grok-4\.7"), (), 3.0, 0.25),
    (re.compile(r"composer-2\.5"), (), 5.0, 0.4),
)
_ANY_PRICE = ((), 5.0, 0.1)
#: What a pair counts apart, as `opening_<name>`, for the opening steps among its own.
OPENED = ("steps", *CLASSES, "wte")


def wte(step: Mapping[str, Any]) -> float:
    """The weighted token equivalent of one `step` (see the module docstring)."""
    tokens = step["tokens"]
    model = step.get("model") or ""
    _, bases, output, read = next((row for row in _PRICES if row[0].search(model)), (None, *_ANY_PRICE))
    rest = tokens["input"] + read * tokens["cache_read"] + output * tokens["output"]
    five_minutes = rest + _FIVE_MINUTE_WRITE * tokens["cache_write"]
    # The telemetry names no lifetime, so only the bill tells a main-thread write that was kept five minutes.
    cost = step.get("cost")
    if step.get("origin") != "main" or (
        cost is not None and any(isclose(cost, base * five_minutes / 1e6, rel_tol=1e-6) for base in bases)
    ):
        return five_minutes
    return rest + _HOUR_WRITE * tokens["cache_write"]


_FIELDS = (*CLASSES, "steps", "compactions", "wte")
#: `_FIELDS` and the steps of them that were background calls, which a phase reports as the models only they used.
_COUNTED = (*_FIELDS, "background")
_STORED_NAME = {"cache_read": "cacheRead", "cache_write": "cacheWrite"}
#: Each of `_COUNTED` with the name a Stay's pair holds it under, looked up once: a read totals every pair of a task.
_READ = tuple((name, _STORED_NAME.get(name, name)) for name in _COUNTED)
#: The phase machine's states that are a phase of their own.
OWN_PHASES = TIMED_PHASES[1:]
#: The phases that put a task's norm in the phase medians: a task that ran neither takes its cell's whole-task median.
#: Each also names the machine whose states `time_in_phases` times as its steps.
REVIEWED = (MachineState.QA, MachineState.DELIVER)
#: The norm cells' phase key for a task's whole spend.
WHOLE = "whole"
#: The (kind, size) a finished task with no cell is stored under, which no norm is computed for.
NO_CELL = ("", 0)
#: A task's first noted record comes within this of its first stay in the working lane. A later one follows records the
#: activity no longer holds: it drops a task's entry after days with none.
_DROPPED_S = 3 * 24 * 3600.0
#: The store keeps a time to the microsecond, a lane entry's `at` as the clock read it: two this close are one move.
_STORED_S = 1e-5
#: The machine and state a task holds while its pull request's checks have no verdict.
_AWAITING = ("pull-request", "open")
#: The machine and state a task holds from a failed check of its pull request.
_RED = ("ci", "failing")


def _dropped(quiet: Iterable[tuple[float, float]], began: float) -> bool:
    """Whether the records of work that `began` then were dropped since: the silence from 0 ends at the first noted."""
    return any(start == 0 and end - began > _DROPPED_S for start, end in quiet)


def _overlap(start: float, end: float, intervals: Iterable[tuple[float, float]]) -> float:
    return sum(max(0.0, min(end, ended) - max(start, began)) for began, ended in intervals)


def _ci_waits(held: Iterable[Mapping[str, Any]], quiet: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    """The times, oldest first, the session was silent (`quiet`) while the task of `held` waited on its checks."""
    pending = [
        (stay["enteredAt"], inf if stay["seconds"] is None else stay["enteredAt"] + stay["seconds"])
        for stay in held
        if (stay["machine"], stay["state"]) == _AWAITING
    ]
    return sorted((max(a, c), min(b, d)) for a, b in quiet for c, d in pending if max(a, c) < min(b, d))


def _repairs(held: Iterable[Mapping[str, Any]], since: float) -> list[tuple[float, float]]:
    """The times, oldest first, from a failed check of the task of `held` after `since` to its next push, or to the
    re-run, pass or conflict ahead of one."""
    return [
        (stay["enteredAt"], inf if stay["seconds"] is None else stay["enteredAt"] + stay["seconds"])
        for stay in held
        if (stay["machine"], stay["state"]) == _RED and stay["enteredAt"] > since
    ]


def _apart(
    spans: list[tuple[str, float, float]], times: list[tuple[float, float]], phase: str
) -> list[tuple[str, float, float]]:
    """`spans` with each part of one inside the `times` made a span of `phase`; a `CI_WAIT` one stays whole."""
    found = []
    for name, start, end in spans:
        for began, ended in times if name != CI_WAIT else ():
            if began < end and start < ended:
                found += [(name, start, began)] if start < began else []
                found.append((phase, max(start, began), min(end, ended)))
                start = min(end, ended)
        found += [(name, start, end)] if start < end else []
    return found


def _totals(held: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str | None], dict[str, float]]:
    """The totals of the Stays `held` per model and effort pair."""
    sums: dict[tuple[str, str | None], dict[str, float]] = defaultdict(lambda: dict.fromkeys(_COUNTED, 0))
    for stay in held:
        for pair in stay["spend"]:
            into = sums[pair["model"], pair["effort"]]
            for name, stored in _READ:
                into[name] += pair.get(stored, 0)
    return sums


def _subtract(
    sums: dict[tuple[str, str | None], dict[str, float]], taken: Mapping[tuple[str, str | None], Mapping[str, float]]
) -> None:
    """Take `taken` out of `sums`, pair by pair."""
    for pair, row in taken.items():
        for name in _COUNTED:
            sums[pair][name] -= row[name]


def _fixes(
    known: list[dict[str, Any]], delivering: list[dict[str, Any]]
) -> dict[tuple[str, str | None], dict[str, float]]:
    """The totals, within `delivering` (the phase machine's `deliver` Stays), of the fixes an `advised` qa round asked
    for: from its end until the deliver machine next moves to a state after `start`, its first gate. A self-loop, which
    repeats the state, and a move back to `start` are no gate."""
    advised = [s["enteredAt"] for s in known if s["machine"] == "qa" and s["state"] == MachineState.ADVISED]
    steps = [s for s in known if s["machine"] == "deliver"]
    gates = [
        float(stay["enteredAt"])
        for held, stay in pairwise([{"state": MachineState.START, "enteredAt": 0.0}, *steps])
        if stay["state"] not in (held["state"], MachineState.START)
    ]
    taken: list[dict[str, Any]] = []
    returned: list[dict[str, Any]] = []
    for stay in delivering:
        ended = max((at for at in advised if at <= stay["enteredAt"]), default=None)
        if ended is None:
            continue
        gate = min((at for at in gates if at >= ended), default=inf)
        if stay["enteredAt"] >= gate:
            continue
        taken.append(stay)
        # The Stay ends where its machine's next one starts: `enteredAt + seconds` can round past that start.
        same = [s for s in known if s["machine"] == stay["machine"]]
        later = same[same.index(stay) + 1 :]
        if gate < (later[0]["enteredAt"] if later else inf):
            # A Stay holds no time of its steps, so what it holds from the gate on is what the deliver machine's Stays
            # hold from then, less what the phase machine's hold from its end.
            returned += [s for s in steps if s["enteredAt"] >= gate]
            taken += later
    found = _totals(taken)
    _subtract(found, _totals(returned))
    return found


def _reaching(
    ready: list[dict[str, Any]], discovering: list[dict[str, Any]], after: list[dict[str, Any]]
) -> dict[tuple[str, str | None], dict[str, float]]:
    """The totals, within `discovering` (the `discovery` Stays), of the own-phase Stay entered before `ready`, the build
    machine's Stays from WORKTREE_READY, and ended by `after`, the phase machine's next ones."""
    end = after[0]["enteredAt"] if after else inf
    if not discovering or end <= discovering[0]["enteredAt"]:
        return _totals([])
    later = ready[ready.index(discovering[0]) + 1 :]
    if end >= (later[0]["enteredAt"] if later else inf):
        return _totals(discovering[:1])
    # It ends inside `discovery`: what that holds up to `end` is it and the Stays after it, less those after `end`.
    inside = _totals([discovering[0], *later])
    _subtract(inside, _totals(after))
    return inside


def _past_opening(stay: dict[str, Any]) -> dict[str, Any]:
    """`stay` with the opening steps taken out of its pairs; `stay` itself when it holds none, as most do."""
    if not any(pair.get("opening_steps") for pair in stay["spend"]):
        return stay
    names = [(_STORED_NAME.get(name, name), f"opening_{name}") for name in OPENED]
    spent = [pair | {own: pair.get(own, 0) - pair.get(opened, 0) for own, opened in names} for pair in stay["spend"]]
    return {**stay, "spend": spent}


def _building(held: list[dict[str, Any]]) -> dict[tuple[str, str | None], dict[str, float]]:
    """The totals, within the Stays `held`, of the steps taken building (`history.model.ledger`): the main session's
    outside a review round and every subagent's but a reviewer's."""
    sums: dict[tuple[str, str | None], dict[str, float]] = defaultdict(lambda: dict.fromkeys(_COUNTED, 0))
    for stay in held:
        for pair in stay["spend"]:
            for name in OPENED:
                sums[pair["model"], pair["effort"]][name] += pair.get(f"building_{name}", 0)
    return sums


def _built_profile(board: list[dict[str, Any]]) -> str:
    """The profile that spent the most building `wte` in the `board` Stays, '' for no building spend."""
    built = {pair: round(row["wte"], 6) for pair, row in _building(board).items() if row["wte"] > 0}
    if not built:
        return ""
    model, effort = min(built, key=lambda pair: (-built[pair], pair[0], pair[1] or ""))
    return profile_of(model, effort or "")


def _inside(stay: Mapping[str, Any], held: list[dict[str, Any]]) -> bool:
    return any(
        h["enteredAt"] <= stay["enteredAt"] < (inf if h["seconds"] is None else h["enteredAt"] + h["seconds"])
        for h in held
    )


def _turn(row: Mapping[str, float]) -> bool:
    """Whether `row` holds tokens and no step, as a Cursor turn not yet split into its calls does."""
    return row["steps"] == 0 and any(row[name] > 0 for name in CLASSES)


def _counts(row: Mapping[str, float]) -> bool:
    return row["steps"] > 0 or _turn(row)


def holds_turn(held: list[dict[str, Any]]) -> bool:
    """Whether any of a task's Stays holds a turn: such a task's figures are no sample of a norm or a step median."""
    return any(_turn(row) for stay in held if stay["spend"] is not None for row in _totals([stay]).values())


def phases(held: list[dict[str, Any]], machine: str | None = None) -> dict[str, dict[str, Any]]:
    """A task's phases, each the totals of its Stays (`stays.of_tasks`, open ones too): `setup` is the board machine's
    less the build machine's from WORKTREE_READY on and less what `qa`, `deliver` or `review_fix` Stays hold from before
    it, with every opening step, which no other phase counts; `discovery` the build machine's `discovery`, `qa`,
    `deliver` and `review_fix` the phase `machine`'s (None: the board has none, so they are left out), and `implement`
    the rest of the board machine's, which hold every point, `deliver`'s `_fixes` with it. A Stay of unknown spend counts
    for nothing; a phase with no step, no compaction and no tokens is left out, and no step or token count is below
    zero."""
    board = [stay for stay in held if stay["spend"] is not None and stay["machine"] == "board"]
    known = [_past_opening(stay) for stay in held if stay["spend"] is not None]
    past = [stay for stay in known if stay["machine"] == "board"]
    built = [stay for stay in known if stay["machine"] == "build"]
    own = {
        name: [s for s in known if machine and s["machine"] == machine and s["state"] == name] for name in OWN_PHASES
    }
    rest = _totals(board)
    ready = list(dropwhile(lambda s: s["state"] not in READY, built))  # the build's Stays from WORKTREE_READY on
    after, early, setup = ready or past, [], {}
    discovering = [stay for stay in built if stay["state"] == MachineState.DISCOVERY]
    discovery = _totals(discovering)
    if ready:  # a phase's Stay from before WORKTREE_READY is that phase's, not setup's too
        phase_stays = [s for s in known if s["machine"] == machine]
        before = [s for s in phase_stays if s["enteredAt"] < ready[0]["enteredAt"]]
        early = [s for s in before if s["state"] in OWN_PHASES]
        if before and before[-1]["state"] in OWN_PHASES:
            # Held past WORKTREE_READY, it holds the steps from then on itself: only the later Stays' are left to take.
            after = phase_stays[len(before) :]
            _subtract(discovery, _reaching(ready, discovering, after))
    if ready or past != board:  # with neither a WORKTREE_READY nor an opening step, nothing is setup
        setup = _totals(board)
        _subtract(setup, _totals([*after, *early]))
    # A build left in `discovery` (only shell edits) holds the later phases' points too, which are those phases'.
    _subtract(discovery, _totals(s for stays in own.values() for s in stays if _inside(s, discovering)))
    sums = {"setup": setup, MachineState.DISCOVERY: discovery} | {name: _totals(stays) for name, stays in own.items()}
    _subtract(sums[MachineState.DELIVER], _fixes(known, own[MachineState.DELIVER]))
    _subtract(sums[MachineState.QA], _building(own[MachineState.QA]))
    for taken in sums.values():
        _subtract(rest, taken)
    found = {name: rest if name == "implement" else sums[name] for name in PHASES}
    rows, built_by = {}, _built_profile(board)
    for name, pairs in found.items():
        total = {field: round(sum(row[field] for row in pairs.values()), 6) for field in _FIELDS}
        if total["compactions"] <= 0 and not _counts(total):
            continue
        # Over-counted inner Stays can take more than the board's hold; `wte` stays signed, so the reported rows still net.
        total |= {field: max(total[field], 0) for field in ("steps", *CLASSES)}
        spent = {pair: row for pair, row in pairs.items() if _counts(row)}
        main = max(spent, key=lambda pair: spent[pair]["wte"], default=("", ""))
        unseen = defaultdict[str, float](float)  # a model's steps that were no background call
        models = set()
        for (model, _), row in spent.items():
            models.add(model)
            if row["steps"] > 0:
                unseen[model] += row["steps"] - row["background"]
        rows[name] = {
            **total,
            "models": sorted(models),
            "background_models": sorted(model for model, steps in unseen.items() if steps <= 0),
            "profile": profile_of(main[0], main[1] or ""),
            "built": built_by,
        }
    return rows


def worked_at_finish(
    path: list[dict],
    at: float,
    working: str,
    ends: Collection[str | None],
    held: Iterable[Mapping[str, Any]] = (),
    quiet: Iterable[tuple[float, float]] | None = None,
) -> float | None:
    """The seconds of work a task of `lane_path` `path` did in `working` up to the move at `at`, when that move is the
    first to take it from there to a lane of `ends`; None for any other move. The time it waited on its checks, from
    its `held` Stays and its session's silences `quiet`, is no work."""
    began = next((step["at"] for step in path if step["to"] == working), 0.0)
    silences = list(quiet or ())
    waits = [] if _dropped(silences, began) else _ci_waits(held, silences)
    worked = 0.0
    for entered, left in pairwise(path):
        if entered["to"] != working:
            continue
        worked += left["at"] - entered["at"] - _overlap(entered["at"], left["at"], waits)
        if left["to"] in ends:
            return worked if isclose(left["at"], at, rel_tol=0, abs_tol=_STORED_S) else None
    return None


def waited_before_start(path: list[dict], at: float, working: str, waiting: str | None) -> bool | None:
    """Whether a task of `lane_path` `path` had held `waiting` when the move at `at` first took it to `working`; None for
    any other move."""
    waited = False
    for entered in path:
        if entered["to"] == working:
            return waited if isclose(entered["at"], at, rel_tol=0, abs_tol=_STORED_S) else None
        waited = waited or entered["to"] == waiting
    return None


def delivery_progress(
    points: list[dict], at: float, machines: Collection[str], working: str, review: str, done: str
) -> tuple[str | None, set[tuple[str, str]]]:
    """Up to the lane move at `at` in a task's trajectory `points`: the delivery step the task was in, the last state a
    machine of `machines` reached since the task last entered `working` from outside `review`, and each (machine, state)
    reached since it last entered `done`."""
    lane, step, reached = None, None, set()
    for point in points:
        if point["event"] is None:  # a lane move
            if isclose(point["at"], at, rel_tol=0, abs_tol=_STORED_S):
                break
            if point["state"] == working and lane != review:
                step = None
            elif point["state"] == done:
                reached = set()
            lane = point["state"]
        elif point["machine"] in machines and point["state"]:
            step = f"{point['machine']}:{point['state']}"
            reached.add((point["machine"], point["state"]))
    return step, reached


def time_in_phases(
    held: list[dict[str, Any]],
    machine: str,
    working: str,
    done: str,
    at: float,
    quiet: Iterable[tuple[float, float]] | None = None,
    reviews: Iterable[tuple[float, str]] = (),
) -> tuple[dict[str, float], dict[str, float] | None, dict[tuple[str, str], float], dict[str, float], str]:
    """The seconds the task of `held` (`stays.of_tasks`, open ones too) spent in the board lane `working` per phase, since
    it last reached `done` before `at`, how many of each phase's fell in a silence of `quiet` (None with no `quiet`),
    and the model that did that work ("" for none). The phase is the one `machine`
    holds: its `build` is `implement`, as is the time before its first Stay, and its `qa`, `deliver` and `review_fix`
    each open their own, so a stay in the lane resumes the phase the task left in and the phases sum to the lane's time.
    The silent time the task's pull request had no verdict on its checks is the phase `CI_WAIT` instead, and no step's;
    the rest of the time from a failed check to the next push is the phase `RED_CHECKS`, and no step's either.
    The model weighs most in those lane stays outside `qa`, whose lenses run a cheaper one.

    With them, the seconds per (phase, step) of `qa` and `deliver`: each is also a machine and a step one of its states,
    the state's Stays clipped to the time the task spent in the lane in that phase. A `deliver` Stay opened during
    `build` is booked to no step (a mid-build lint leaves one); a `qa` one is, as a round opens a moment before its phase.

    Then the seconds per qa lens, from `reviews`, the qa machine's events as (time, event) (`_lens_seconds`)."""
    # the margin keeps out the Done being measured, which the store may round down: it is not the finish before it
    board = [stay for stay in held if stay["machine"] == "board" and stay["enteredAt"] < at - _STORED_S]
    since = max((stay["enteredAt"] for stay in board if stay["state"] == done), default=0.0)
    worked = [
        stay for stay in board if stay["state"] == working and stay["enteredAt"] > since and stay["seconds"] is not None
    ]
    marks = [
        stay
        for stay in held
        if stay["machine"] == machine
        and stay["state"] in (MachineState.BUILD, *OWN_PHASES)
        and stay["enteredAt"] > since
    ]
    spans: list[tuple[str, float, float]] = []  # each (phase, start, end) the task spent in the lane
    reviewed = []
    for stay in worked:
        start, end = stay["enteredAt"], stay["enteredAt"] + stay["seconds"]
        name = next((mark["state"] for mark in reversed(marks) if mark["enteredAt"] < start), MachineState.BUILD)
        for mark in marks:
            if stay["enteredAt"] <= mark["enteredAt"] < end:
                spans.append((name, start, mark["enteredAt"]))
                name, start = mark["state"], mark["enteredAt"]
                reviewed += [mark] if name == MachineState.QA else []
        spans.append((name, start, end))
    silences = None if quiet is None else list(quiet)
    if silences and worked and _dropped(silences, worked[0]["enteredAt"]):
        silences = None
    spans = _apart(spans, _ci_waits(held, silences or ()), CI_WAIT)
    spans = _apart(spans, _repairs(held, since), RED_CHECKS)
    seconds: dict[str, float] = defaultdict(float)
    silent: dict[str, float] = defaultdict(float)
    for name, start, end in spans:
        name = "implement" if name == MachineState.BUILD else name
        seconds[name] += end - start
        silent[name] += _overlap(start, end, silences or ())
    lensed, weight = _totals(reviewed), defaultdict[str, float](float)
    for pair, row in _totals(worked).items():
        if pair[0] and row["steps"] > lensed[pair]["steps"]:
            weight[pair[0]] += row["wte"] - lensed[pair]["wte"]
    model = max(weight, key=weight.__getitem__, default="")
    spent = {name: value for name, value in seconds.items() if value > 0}
    stepped = _step_seconds(held, spans, marks, since)
    lenses = _lens_seconds(event for event in reviews if since < event[0] <= at)
    return spent, None if silences is None else {name: silent[name] for name in spent}, stepped, lenses, model


def _step_seconds(
    held: list[dict[str, Any]], spans: list[tuple[str, float, float]], marks: list[dict[str, Any]], since: float
) -> dict[tuple[str, str], float]:
    """`time_in_phases`' seconds per (phase, step), over its `spans`."""
    built = next((mark["enteredAt"] for mark in marks if mark["state"] != MachineState.BUILD), since)
    found: dict[tuple[str, str], float] = defaultdict(float)
    for name, start, end in spans:
        if name not in REVIEWED:
            continue
        floor = since if name == MachineState.QA else built
        for stay in held:
            if stay["machine"] == name and stay["enteredAt"] >= floor:
                left = end if stay["seconds"] is None else min(end, stay["enteredAt"] + stay["seconds"])
                if (spent := left - max(start, stay["enteredAt"])) > 0:
                    found[name, stay["state"]] += spent
    return dict(found)


def _lens_seconds(reviews: Iterable[tuple[float, str]]) -> dict[str, float]:
    """The seconds each lens of a qa round ran, from its `<LENS>_STARTED` to its own `<LENS>_ENDED`. The lenses run in
    parallel, so they can sum to more than the phase; a lens with no end recorded has no time."""
    started: dict[str, float] = {}
    found: dict[str, float] = defaultdict(float)
    for at, event in reviews:
        lens, _, edge = event.rpartition("_")
        if edge == "STARTED":
            started[lens] = at
        elif edge == "ENDED" and lens in started:
            found[lens.lower()] += at - started.pop(lens)
    return dict(found)


def _values(phased: list[tuple[str, str, float]], built: str) -> list[tuple[tuple[str, str | None], float]]:
    """What one task's (phase, profile, wte) rows add to its cell's values: each phase's and the
    whole task's, each under its profile and under None, every profile mixed."""
    main = _main_profile(((profile, wte) for _, profile, wte in phased), built)
    whole = (WHOLE, main, sum(wte for _, _, wte in phased))
    return [((phase, used), wte) for phase, profile, wte in (*phased, whole) for used in (profile, None)]


def norms(peers: Peers, built: Mapping[str, str]) -> Norms:
    """The medians of one cell's `peers`, one value a task for each phase and for its phases summed, under each profile
    and under all of them together; a group of fewer than `MIN_N` has none. `built` holds each peer's building profile."""
    spent: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
    for (task, phase), (profile, wte) in peers.items():
        spent[task].append((phase, profile, wte))
    found: dict[tuple[str, str | None], list[float]] = defaultdict(list)
    for task, phased in spent.items():
        for key, wte in _values(phased, built.get(task, "")):
            found[key].append(wte)
    return {key: median(values) for key, values in found.items() if len(values) >= MIN_N}


def why_no_norm(cell: tuple[str, int] | None) -> str:
    """Why a phase of a task in `cell` has no norm."""
    return "no kind or size" if cell is None else f"under {MIN_N} peers in kind × size"


def phase_norm(held: Norms, phase: str, profile: str) -> tuple[float | None, str | None]:
    """The median of `phase` among `held`, a cell's, and whose it is: `profile`'s own, else every profile's together."""
    for key, used in ((profile, profile), (None, "mixed")):
        if (value := held.get((phase, key))) is not None:
            return value, used
    return None, None


def _task_norm(held: Norms, main: str, reviewed: bool, phase_norms: list[float | None]) -> float | None:
    """A task's norm: once `reviewed`, its phases' summed, none unless each has one; before, the whole median of `held`
    for its `main` profile."""
    if not reviewed:
        return phase_norm(held, WHOLE, main)[0]
    return None if None in phase_norms else sum(n for n in phase_norms if n is not None)


def whole_turns(steps: float, wte: float) -> bool:
    """Whether a phase holds turns alone, each landed whole in it: no norm of that phase measures what it holds."""
    return steps == 0 and wte > 0


def stored_totals(
    phased: Mapping[str, tuple[str, float, int]], held: Norms, built: str = ""
) -> tuple[str, int, float, float | None]:
    """The main profile, steps, `wte` and norm of one task, `phased` its stored phases as (profile, `wte`, steps) and
    `held` its cell's medians, by the rules of `task_spend`; `built` is its building profile."""
    ordered = [(phase, *phased[phase]) for phase in PHASES if phase in phased]
    main = _main_profile(((profile, wte) for _, profile, wte, _ in ordered), built)
    total = 0.0
    for _, _, wte, _ in ordered:
        total += wte
    values = [phase_norm(held, phase, profile)[0] for phase, profile, _, _ in ordered]
    reviewed = any(phase in REVIEWED and not whole_turns(steps, wte) for phase, _, wte, steps in ordered)
    norm = _task_norm(held, main, reviewed, values)
    return main, sum(steps for *_, steps in ordered), total, norm


def task_spend(
    rows: dict[tuple[str, str], dict[str, Any]],
    tasks: Mapping[str, Mapping[str, Any]],
    norms: Mapping[tuple[str, int], Norms],
) -> list[dict[str, Any]]:
    """The spend report of `rows`, each (task, phase) to its `phases` row: each row with its task's cell, total, norm and
    flag, by task then phase. `norms` holds each cell's medians."""
    spent: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
    total: dict[str, float] = defaultdict(float)
    for (task, phase), row in rows.items():
        spent[task].append((phase, row["profile"], row["wte"]))
        total[task] += row["wte"]
    cells = {task: cell_of(tasks, task) for task in total}
    built = {task: row.get("built", "") for (task, _), row in rows.items()}
    main = {
        task: _main_profile(((profile, wte) for _, profile, wte in phased), built[task])
        for task, phased in spent.items()
    }

    held = {task: norms.get(cell, {}) if cell else {} for task, cell in cells.items()}
    norm = {(task, phase): phase_norm(held[task], phase, row["profile"]) for (task, phase), row in rows.items()}
    phase_norms: dict[str, list[float | None]] = defaultdict(list)
    for (task, _), (value, _) in norm.items():
        phase_norms[task].append(value)
    reached = {
        task for (task, phase), row in rows.items() if phase in REVIEWED and not whole_turns(row["steps"], row["wte"])
    }
    task_norm = {
        task: _task_norm(held[task], main[task], task in reached, values) for task, values in phase_norms.items()
    }
    return [
        {
            "task": task,
            "phase": phase,
            **{name: value for name, value in row.items() if name not in ("profile", "built")},
            "kind": (cells[task] or (None, None))[0],
            "size": (cells[task] or (None, None))[1],
            "task_wte": total[task],
            "norm_wte": task_norm[task],
            "above_norm": task_norm[task] is not None and total[task] > FLAG_RATIO * task_norm[task],
            "phase_norm_wte": norm[(task, phase)][0],
            "norm_profile": norm[(task, phase)][1],
            "no_norm_reason": None if norm[(task, phase)][0] is not None else why_no_norm(cells[task]),
            "phase_above_norm": norm[(task, phase)][0] is not None
            and not whole_turns(row["steps"], row["wte"])
            and row["wte"] > FLAG_RATIO * norm[(task, phase)][0],
        }
        for (task, phase), row in sorted(rows.items(), key=lambda kv: (kv[0][0], PHASES.index(kv[0][1])))
    ]


@dataclass(frozen=True)
class Weight:
    """What a task's spend weighs against its cell: its `wte` and `steps`, its `norm_wte` (None with no norm), and the
    medians of its cell's peers of the same profile (`MIN_N` of them, else the cell's): their steps and their `wte` per
    step, None for a task in no cell and one whose cell is too thin. `overcounted`: a row of it reads high."""

    wte: float
    steps: int
    norm_wte: float | None
    steps_median: float | None
    wte_per_step_median: float | None
    overcounted: bool
    profile: str | None = None
    """`spent_profile` of its spend, when the weighing was told it."""

    @property
    def norm_ratio(self) -> float | None:
        """Its `wte` over its norm."""
        return self.wte / self.norm_wte if self.norm_wte else None

    @property
    def steps_ratio(self) -> float | None:
        """Its `steps` over the cell's median."""
        return self.steps_median and self.steps / self.steps_median

    @property
    def wte_per_step_ratio(self) -> float | None:
        """Its `wte` per step over the cell's median."""
        return self.wte_per_step_median and self.steps and self.wte / self.steps / self.wte_per_step_median


def spent_profile(pairs: Iterable[Mapping[str, Any]]) -> str | None:
    """The `<model>-<effort>` that did most of the `wte` of a Stay's spend `pairs`, the model without its `claude-` and
    no effort left off; None for no pair."""
    weighed: defaultdict[tuple[str, str | None], float] = defaultdict(float)
    for pair in pairs:
        weighed[pair["model"], pair["effort"]] += pair["wte"]
    if not weighed:
        return None
    model, effort = max(weighed, key=weighed.__getitem__)
    return model.removeprefix("claude-") + (f"-{effort}" if effort else "")


def _main_profile(profiles: Iterable[tuple[str, float]], built: str = "") -> str:
    """`built`, else the profile of `profiles` that sums the most `wte`."""
    if built:
        return built
    spent: dict[str, float] = defaultdict(float)
    for profile, wte in profiles:
        spent[profile] += wte
    return max(spent, key=spent.__getitem__)


def peer_totals(peers: Mapping[str, list[tuple[str, int, float]]]) -> dict[str, tuple[str, int, float]]:
    """Each of `peers`, a task in a cell's norm as the (profile, steps, wte) of each profile, as its main profile, steps and
    `wte`."""
    return {
        task: (
            _main_profile((profile, wte) for profile, _, wte in held),
            sum(steps for _, steps, _ in held),
            sum(wte for _, _, wte in held),
        )
        for task, held in peers.items()
    }


def _step_medians(chosen: list[tuple[str, int, float]]) -> tuple[float | None, float | None]:
    """The median steps and `wte` per step of `chosen` (`peer_totals` values), None for fewer than `MIN_N`."""
    found = [(steps, wte) for _, steps, wte in chosen if steps > 0] if len(chosen) >= MIN_N else []
    if not found:
        return None, None
    return median(steps for steps, _ in found), median(wte / steps for steps, wte in found)


def peer_medians(
    task: str, profile: str, totals: Mapping[str, tuple[str, int, float]]
) -> tuple[float | None, float | None]:
    """The median steps and `wte` per step of the other tasks of `task`'s cell (`peer_totals`) of the main `profile`
    (`MIN_N` of them, else the cell's), None for a cell too thin."""
    cell = [held for peer, held in totals.items() if peer != task]
    same = [held for held in cell if held[0] == profile]
    return _step_medians(same if len(same) >= MIN_N else cell)


def cell_medians(totals: Mapping[str, tuple[str, int, float]]) -> dict[str, tuple[float | None, float | None]]:
    """`peer_medians` of a task that is not among `totals`, by each main profile with `MIN_N` of them and '' for any
    other."""
    held: defaultdict[str, list[tuple[str, int, float]]] = defaultdict(list)
    for peer in totals.values():
        held[peer[0]].append(peer)
    by_profile = {profile: _step_medians(same) for profile, same in held.items() if len(same) >= MIN_N}
    return {"": _step_medians(list(totals.values()))} | by_profile


def weight(
    task: str,
    rows: dict[tuple[str, str], dict[str, Any]],
    tasks: Mapping[str, Mapping[str, Any]],
    norms: Mapping[tuple[str, int], Norms],
    peers: Mapping[str, list[tuple[str, int, float]]],
) -> Weight | None:
    """The `Weight` of `task` from its phase `rows`, as `task_spend` weighs them against `norms` and the board's labels
    `tasks`, and the medians of `peers`, each task in its cell's norm as the (profile, steps, wte) of each profile. None
    for a task with no row."""
    if not rows:
        return None
    first = task_spend(rows, tasks, norms)[0]
    built = next(iter(rows.values())).get("built", "")
    mine = _main_profile(((row["profile"], row["wte"]) for row in rows.values()), built)
    steps_median, wte_per_step_median = peer_medians(task, mine, peer_totals(peers))
    return Weight(
        wte=first["task_wte"],
        steps=sum(row["steps"] for row in rows.values()),
        norm_wte=first["norm_wte"],
        steps_median=steps_median,
        wte_per_step_median=wte_per_step_median,
        overcounted=any(row["overcounted"] for row in rows.values()),
    )


def record_profile(main: str | None) -> str | None:
    """The `profile_of` name `main` as a task's record names it: the model without its `claude-` and no effort left off;
    None for no model."""
    named = (main or "").removeprefix("claude-").removesuffix("-unknown")
    return None if named in ("", "unknown") else named
