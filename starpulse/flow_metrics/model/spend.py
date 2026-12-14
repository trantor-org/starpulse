"""The spend report: per task and phase, the tokens a task burned and what they weigh against the task's cell.

A phase is a stretch of a task's Stays (`stays.of_tasks`), each holding the running totals of the Trajectory points
inside it (a subagent's steps counted to its task, a session billed to a task from its first request): `setup` is the
first `worktree_ready` Stay of the build machine, the orientation before the first test; `qa`, `deliver` and `review_fix`
are the in-progress machine's Stays of those states; `implement` is the rest of what the board machine's Stays hold. A
phase with no step and no compaction is not reported, and a Stay of unknown spend counts for nothing.

`wte` weighs a step's tokens as the provider prices them against one uncached input token: a cache write 1.25, a
cache read 0.1, an output token 5. `task_wte` sums a task's phases. A cell (kind x size x row `profile`) of at least `MIN_N` tasks
has, per phase, a `phase_norm_wte`, the median `wte` of that phase over the cell's tasks that ran it; a row whose
profile cell is under `MIN_N` falls back to the mixed kind x size cell, and its `norm_profile` says which cell it
took (its own profile, `mixed`, or null with no norm). A phase over `FLAG_RATIO` times it is `phase_above_norm`. A task's `norm_wte` sums the norms of the phases it ran, so a qa round
is weighed against peers' qa, and a task over `FLAG_RATIO` times it is `above_norm`. A `batch-umbrella` task is in no
norm cell, so its fixed size label never skews its size's norms; its phase norm is the sum of its members' kind x size
phase norms (the kind and size each member's record keeps), and it has none while a member's cell has no norm.

A row's `profile` is the `<model>-<effort>` that spent the most `wte` in the phase, each `unknown` when unrecorded.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from statistics import median
from typing import Any

from starpulse.flow_metrics.model.cells import MIN_N, cell_of, is_umbrella, norm_cells, profile_of

__all__ = ["CLASSES", "FLAG_RATIO", "PHASES", "Weight", "phases", "task_spend", "time_in_phases", "weight", "wte"]

#: A peer's phase row, as the norms weigh it: (task, phase) to its (profile, wte).
Peers = Mapping[tuple[str, str], tuple[str, float]]

#: How many times its cell's median a task's weighted tokens must reach to be flagged.
FLAG_RATIO = 3
#: The phases a task passes through, in order.
PHASES = ("setup", "implement", "qa", "deliver", "review_fix")
#: The token classes a spend counts, each weighted in `wte`.
CLASSES = ("input", "output", "cache_read", "cache_write")


def wte(tokens: Mapping[str, int]) -> float:
    """The weighted token equivalent of one step's `tokens` (see the module docstring)."""
    return tokens["input"] + 1.25 * tokens["cache_write"] + 0.1 * tokens["cache_read"] + 5 * tokens["output"]


_FIELDS = (*CLASSES, "steps", "compactions", "wte")
_STORED_NAME = {"cache_read": "cacheRead", "cache_write": "cacheWrite"}
#: The phase machine's states that are a phase of their own.
_OWN_PHASES = PHASES[2:]


def _totals(held: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str | None], dict[str, float]]:
    """The totals of the Stays `held` per model and effort pair."""
    sums: dict[tuple[str, str | None], dict[str, float]] = defaultdict(lambda: dict.fromkeys(_FIELDS, 0))
    for stay in held:
        for pair in stay["spend"]:
            into = sums[pair["model"], pair["effort"]]
            for name in _FIELDS:
                into[name] += pair.get(_STORED_NAME.get(name, name), 0)
    return sums


def phases(held: list[dict[str, Any]], machine: str | None = None) -> dict[str, dict[str, Any]]:
    """A task's phases, each the totals of its Stays (`stays.of_tasks`, open ones too): `setup` is the build machine's
    first `worktree_ready`, `qa`, `deliver` and `review_fix` the phase `machine`'s (None: the board has none, so they are left out), and `implement` the rest of the
    board machine's, which hold every point. A Stay of unknown spend counts for nothing; a phase with no step and no
    compaction is left out."""
    known = [stay for stay in held if stay["spend"] is not None]
    first = next((s for s in held if s["machine"] == "build" and s["state"] == "worktree_ready"), None)
    own = {"setup": [first] if first in known else []} | {
        name: [s for s in known if machine and s["machine"] == machine and s["state"] == name] for name in _OWN_PHASES
    }
    rest = _totals(s for s in known if s["machine"] == "board")
    sums = {name: _totals(stays) for name, stays in own.items()}
    for taken in sums.values():
        for pair, row in taken.items():
            for name in _FIELDS:
                rest[pair][name] -= row[name]
    found = {"setup": sums["setup"], "implement": rest, **{name: sums[name] for name in _OWN_PHASES}}
    rows = {}
    for name, pairs in found.items():
        total = {field: round(sum(row[field] for row in pairs.values()), 6) for field in _FIELDS}
        if total["steps"] <= 0 and total["compactions"] <= 0:
            continue
        spent = {pair: row for pair, row in pairs.items() if row["steps"] > 0}
        main = max(spent, key=lambda pair: spent[pair]["wte"], default=("", ""))
        rows[name] = {
            **total,
            "models": sorted({model for model, _ in spent}),
            "profile": profile_of(main[0], main[1] or ""),
        }
    return rows


def time_in_phases(
    held: list[dict[str, Any]], machine: str, working: str, done: str, at: float
) -> tuple[dict[str, float], str]:
    """The seconds the task of `held` (`stays.of_tasks`, open ones too) spent in the board lane `working` per phase, since
    it last reached `done` before `at`, and the model that did that work ("" for none). The phase is the one `machine`
    holds: its `build` is `implement`, as is the time before its first Stay, and its `qa`, `deliver` and `review_fix`
    each open their own, so a stay in the lane resumes the phase the task left in and the phases sum to the lane's time.
    The model weighs most in those lane stays outside `qa`, whose lenses run a cheaper one."""
    board = [stay for stay in held if stay["machine"] == "board" and stay["enteredAt"] < at]
    since = max((stay["enteredAt"] for stay in board if stay["state"] == done), default=0.0)
    worked = [
        stay for stay in board if stay["state"] == working and stay["enteredAt"] > since and stay["seconds"] is not None
    ]
    marks = [
        stay
        for stay in held
        if stay["machine"] == machine and stay["state"] in ("build", *_OWN_PHASES) and stay["enteredAt"] > since
    ]
    seconds: dict[str, float] = defaultdict(float)
    reviewed = []
    for stay in worked:
        start, end = stay["enteredAt"], stay["enteredAt"] + stay["seconds"]
        name = next((mark["state"] for mark in reversed(marks) if mark["enteredAt"] < start), "build")
        for mark in marks:
            if stay["enteredAt"] <= mark["enteredAt"] < end:
                seconds[name] += mark["enteredAt"] - start
                name, start = mark["state"], mark["enteredAt"]
                reviewed += [mark] if name == "qa" else []
        seconds[name] += end - start
    lensed, weight = _totals(reviewed), defaultdict[str, float](float)
    for pair, row in _totals(worked).items():
        if pair[0] and row["steps"] > lensed[pair]["steps"]:
            weight[pair[0]] += row["wte"] - lensed[pair]["wte"]
    model = max(weight, key=weight.__getitem__, default="")
    seconds["implement"] += seconds.pop("build", 0.0)
    return {name: spent for name, spent in seconds.items() if spent > 0}, model


def task_spend(
    rows: dict[tuple[str, str], dict[str, Any]], tasks: Mapping[str, Mapping[str, Any]], others: Peers
) -> list[dict[str, Any]]:
    """The spend report of `rows`, each (task, phase) to its `phases` row: each row with its task's cell,
    total, norm and flag, by task then phase; the norms are drawn over `rows` and the `others` of tasks `rows` does
    not hold."""
    total: dict[str, float] = defaultdict(float)
    for (task, _), row in rows.items():
        total[task] += row["wte"]
    weighed = {key: peer for key, peer in others.items() if key[0] not in total} | {
        key: (row["profile"], row["wte"]) for key, row in rows.items()
    }
    cells = {task: cell_of(tasks, task) or (None, None) for task in {task for task, _ in weighed}}
    peers = {task: (None, None) if is_umbrella(tasks, task) else cell for task, cell in cells.items()}
    own: dict[tuple[Any, str, str], list[float]] = defaultdict(list)
    mixed: dict[tuple[Any, str], list[float]] = defaultdict(list)
    for (task, phase), (profile, wte) in weighed.items():
        own[(peers[task], phase, profile)].append(wte)
        mixed[(peers[task], phase)].append(wte)

    def in_cell(cell: tuple[str, int] | None, phase: str, profile: str) -> tuple[float | None, str | None]:
        if cell is None:
            return None, None
        for values, used in ((own[(cell, phase, profile)], profile), (mixed[(cell, phase)], "mixed")):
            if len(values) >= MIN_N:
                return median(values), used
        return None, None

    def norm_of(task: str, phase: str) -> tuple[float | None, str | None]:
        found = [in_cell(cell, phase, rows[(task, phase)]["profile"]) for cell in norm_cells(tasks, task)]
        if not found or any(value is None for value, _ in found):
            return None, None
        used = {profile for _, profile in found}
        return sum(value for value, _ in found if value is not None), used.pop() if len(used) == 1 else "mixed"

    def why_none(task: str) -> str:
        if is_umbrella(tasks, task):
            return "a member has no norm" if norm_cells(tasks, task) else "no members record"
        return "no kind or size" if cells[task][0] is None else f"under {MIN_N} peers in kind × size"

    norm = {key: norm_of(*key) for key in rows}
    phase_norms: dict[str, list[float | None]] = defaultdict(list)
    for (task, _), (value, _) in norm.items():
        phase_norms[task].append(value)
    task_norm = {
        task: None if None in norms else sum(n for n in norms if n is not None) for task, norms in phase_norms.items()
    }
    return [
        {
            "task": task,
            "phase": phase,
            **{name: value for name, value in row.items() if name != "profile"},
            "kind": cells[task][0],
            "size": cells[task][1],
            "task_wte": total[task],
            "norm_wte": task_norm[task],
            "above_norm": task_norm[task] is not None and total[task] > FLAG_RATIO * task_norm[task],
            "phase_norm_wte": norm[(task, phase)][0],
            "norm_profile": norm[(task, phase)][1],
            "no_norm_reason": None if norm[(task, phase)][0] is not None else why_none(task),
            "phase_above_norm": norm[(task, phase)][0] is not None and row["wte"] > FLAG_RATIO * norm[(task, phase)][0],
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


def _main_profile(profiles: Iterable[tuple[str, float]]) -> str:
    spent: dict[str, float] = defaultdict(float)
    for profile, wte in profiles:
        spent[profile] += wte
    return max(spent, key=spent.__getitem__)


def weight(
    task: str,
    rows: dict[tuple[str, str], dict[str, Any]],
    tasks: Mapping[str, Mapping[str, Any]],
    others: Peers,
    peers: Mapping[str, tuple[int, float]],
) -> Weight | None:
    """The `Weight` of `task` from its phase `rows`, as `task_spend` weighs them against `others` and the board's labels
    `tasks`, and the medians of `peers`, each peer's (steps, wte) over all its phases. None for a task with no row."""
    if not rows:
        return None
    first = task_spend(rows, tasks, others)[0]
    steps = sum(row["steps"] for row in rows.values())
    mine = _main_profile((row["profile"], row["wte"]) for row in rows.values())
    own_cell = None if is_umbrella(tasks, task) else cell_of(tasks, task)
    cell = [
        peer
        for peer in peers
        if own_cell and peer != task and not is_umbrella(tasks, peer) and cell_of(tasks, peer) == own_cell
    ]
    spent: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for (who, _), row in others.items():
        spent[who].append(row)
    same = [peer for peer in cell if peer in spent and _main_profile(spent[peer]) == mine]
    chosen = same if len(same) >= MIN_N else cell
    found = [peers[peer] for peer in chosen if peers[peer][0] > 0] if len(chosen) >= MIN_N else []
    return Weight(
        wte=first["task_wte"],
        steps=steps,
        norm_wte=first["norm_wte"],
        steps_median=median(steps for steps, _ in found) if found else None,
        wte_per_step_median=median(wte / steps for steps, wte in found) if found else None,
        overcounted=any(row["overcounted"] for row in rows.values()),
    )
