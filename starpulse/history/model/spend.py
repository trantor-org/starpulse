"""The spend report: per task and phase, the tokens a task burned and what they weigh against the task's cell.

A phase is a stretch of a task's Stays (`stays.of_tasks`), each holding the running totals of the Trajectory points
inside it (a subagent's steps counted to its task, a session billed to a task from its first request): `setup` is what
the board machine's Stays hold before the build machine's WORKTREE_READY, less the work a `qa`, `deliver` or
`review_fix` Stay holds (that phase's, or `implement`'s where the rules below move it there), and each session's opening
step, its first main-thread request, whenever it ran; `discovery` is the build machine's `discovery` Stays; `qa`,
`deliver` and `review_fix` are the in-progress machine's Stays of those states, less, in `deliver`, the fixes made after
an `advised` qa round and before delivery's first gate and, in `qa`, the main session's building (its steps before a
subagent launch, or from an edit until the next one); `implement` is the rest of what the board machine's
Stays hold, those fixes and that building with it, and all of a task with no WORKTREE_READY. A phase with no step and no
compaction is not reported, and a Stay of unknown spend counts for nothing.

`wte` weighs a step's tokens as the provider prices them against one uncached input token: a cache write 1.25, a
cache read 0.1, an output token 5. `task_wte` sums a task's phases. A cell (kind x size x row `profile`) of at least `MIN_N` tasks
has, per phase, a `phase_norm_wte`, the median `wte` of that phase over the cell's tasks that ran it; a row whose
profile cell is under `MIN_N` falls back to the mixed kind x size cell, and its `norm_profile` says which cell it
took (its own profile, `mixed`, or null with no norm). A phase over `FLAG_RATIO` times it is `phase_above_norm`. A task's `norm_wte` sums the norms of the phases it ran, so a qa round
is weighed against peers' qa; a task that ran neither `qa` nor `deliver` (typically one closed with no PR, all its spend
in `implement`) takes instead its cell's whole-task median, the median of the peers' summed phase `wte` (their main
profile's cell with `MIN_N` of them, else the mixed one). A task over `FLAG_RATIO` times its `norm_wte` is `above_norm`.

A phase's `background_models` are the `models` every step of which was a background call (a side request with no
subagent: the harness's own prompt suggestion or session title), still counted in its steps, tokens and `wte`.

A row's `profile` is the `<model>-<effort>` that spent the most `wte` in the phase, each `unknown` when unrecorded.
"""

from bisect import bisect_left, insort
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from itertools import dropwhile, pairwise
from math import inf, isclose
from statistics import median
from typing import Any

from starpulse.contracts.tasks.classification import TIMED_PHASES
from starpulse.history.model.cells import MIN_N, cell_of, profile_of

__all__ = [
    "CLASSES",
    "FLAG_RATIO",
    "OPENED",
    "PEER_HOURS",
    "PHASES",
    "CellPeers",
    "Weight",
    "phases",
    "spent_profile",
    "task_spend",
    "time_in_phases",
    "weight",
    "wte",
]

#: A peer's phase row, as the norms weigh it: (task, phase) to its (profile, wte).
Peers = Mapping[tuple[str, str], tuple[str, float]]

#: How far back a task's peers entered a board state, in hours, for its spend to be weighed against theirs.
PEER_HOURS = 168.0
#: How many times its cell's median a task's weighted tokens must reach to be flagged.
FLAG_RATIO = 3
#: The phases a task passes through, in order.
PHASES = ("setup", "discovery", *TIMED_PHASES)
#: The build states WORKTREE_READY enters; history recorded before `discovery` holds `worktree_ready`.
_READY = ("discovery", "worktree_ready")
#: The token classes a spend counts, each weighted in `wte`.
CLASSES = ("input", "output", "cache_read", "cache_write")
#: What a pair counts apart, as `opening_<name>`, for the opening steps among its own.
OPENED = ("steps", *CLASSES, "wte")


def wte(tokens: Mapping[str, int]) -> float:
    """The weighted token equivalent of one step's `tokens` (see the module docstring)."""
    return tokens["input"] + 1.25 * tokens["cache_write"] + 0.1 * tokens["cache_read"] + 5 * tokens["output"]


_FIELDS = (*CLASSES, "steps", "compactions", "wte")
#: `_FIELDS` and the steps of them that were background calls, which a phase reports as the models only they used.
_COUNTED = (*_FIELDS, "background")
_STORED_NAME = {"cache_read": "cacheRead", "cache_write": "cacheWrite"}
#: Each of `_COUNTED` with the name a Stay's pair holds it under, looked up once: a read totals every pair of a task.
_READ = tuple((name, _STORED_NAME.get(name, name)) for name in _COUNTED)
#: The phase machine's states that are a phase of their own.
_OWN_PHASES = TIMED_PHASES[1:]
#: The phases that put a task's norm in the phase medians: a task that ran neither takes its cell's whole-task median.
#: Each also names the machine whose states `time_in_phases` times as its steps.
_REVIEWED = ("qa", "deliver")
#: The norm cells' phase key for a task's whole spend.
_WHOLE = "whole"
#: A task's first noted record comes within this of its first stay in the working lane. A later one follows records the
#: activity no longer holds: it drops a task's entry after days with none.
_DROPPED_S = 3 * 24 * 3600.0
#: The store keeps a time to the microsecond, a lane entry's `at` as the clock read it: two this close are one move.
_STORED_S = 1e-5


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
    advised = [s["enteredAt"] for s in known if s["machine"] == "qa" and s["state"] == "advised"]
    steps = [s for s in known if s["machine"] == "deliver"]
    gates = [
        float(stay["enteredAt"])
        for held, stay in pairwise([{"state": "start", "enteredAt": 0.0}, *steps])
        if stay["state"] not in (held["state"], "start")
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
    """The totals, within the Stays `held`, of the steps the main session took outside a review round."""
    sums: dict[tuple[str, str | None], dict[str, float]] = defaultdict(lambda: dict.fromkeys(_COUNTED, 0))
    for stay in held:
        for pair in stay["spend"]:
            for name in OPENED:
                sums[pair["model"], pair["effort"]][name] += pair.get(f"building_{name}", 0)
    return sums


def _inside(stay: Mapping[str, Any], held: list[dict[str, Any]]) -> bool:
    return any(
        h["enteredAt"] <= stay["enteredAt"] < (inf if h["seconds"] is None else h["enteredAt"] + h["seconds"])
        for h in held
    )


def phases(held: list[dict[str, Any]], machine: str | None = None) -> dict[str, dict[str, Any]]:
    """A task's phases, each the totals of its Stays (`stays.of_tasks`, open ones too): `setup` is the board machine's
    less the build machine's from WORKTREE_READY on and less what `qa`, `deliver` or `review_fix` Stays hold from before
    it, with every opening step, which no other phase counts; `discovery` the build machine's `discovery`, `qa`,
    `deliver` and `review_fix` the phase `machine`'s (None: the board has none, so they are left out), and `implement`
    the rest of the board machine's, which hold every point, `deliver`'s `_fixes` with it. A Stay of unknown spend counts
    for nothing; a phase with no step and no compaction is left out, and no step or token count is below zero."""
    board = [stay for stay in held if stay["spend"] is not None and stay["machine"] == "board"]
    known = [_past_opening(stay) for stay in held if stay["spend"] is not None]
    past = [stay for stay in known if stay["machine"] == "board"]
    built = [stay for stay in known if stay["machine"] == "build"]
    own = {
        name: [s for s in known if machine and s["machine"] == machine and s["state"] == name] for name in _OWN_PHASES
    }
    rest = _totals(board)
    ready = list(dropwhile(lambda s: s["state"] not in _READY, built))  # the build's Stays from WORKTREE_READY on
    after, early, setup = ready or past, [], {}
    discovering = [stay for stay in built if stay["state"] == "discovery"]
    discovery = _totals(discovering)
    if ready:  # a phase's Stay from before WORKTREE_READY is that phase's, not setup's too
        phase_stays = [s for s in known if s["machine"] == machine]
        before = [s for s in phase_stays if s["enteredAt"] < ready[0]["enteredAt"]]
        early = [s for s in before if s["state"] in _OWN_PHASES]
        if before and before[-1]["state"] in _OWN_PHASES:
            # Held past WORKTREE_READY, it holds the steps from then on itself: only the later Stays' are left to take.
            after = phase_stays[len(before) :]
            _subtract(discovery, _reaching(ready, discovering, after))
    if ready or past != board:  # with neither a WORKTREE_READY nor an opening step, nothing is setup
        setup = _totals(board)
        _subtract(setup, _totals([*after, *early]))
    # A build left in `discovery` (only shell edits) holds the later phases' points too, which are those phases'.
    _subtract(discovery, _totals(s for stays in own.values() for s in stays if _inside(s, discovering)))
    sums = {"setup": setup, "discovery": discovery} | {name: _totals(stays) for name, stays in own.items()}
    _subtract(sums["deliver"], _fixes(known, own["deliver"]))
    _subtract(sums["qa"], _building(own["qa"]))
    for taken in sums.values():
        _subtract(rest, taken)
    found = {name: rest if name == "implement" else sums[name] for name in PHASES}
    rows = {}
    for name, pairs in found.items():
        total = {field: round(sum(row[field] for row in pairs.values()), 6) for field in _FIELDS}
        if total["steps"] <= 0 and total["compactions"] <= 0:
            continue
        # Over-counted inner Stays can take more than the board's hold; `wte` stays signed, so the reported rows still net.
        total |= {field: max(total[field], 0) for field in ("steps", *CLASSES)}
        spent = {pair: row for pair, row in pairs.items() if row["steps"] > 0}
        main = max(spent, key=lambda pair: spent[pair]["wte"], default=("", ""))
        unseen = defaultdict[str, float](float)  # a model's steps that were no background call
        for (model, _), row in spent.items():
            unseen[model] += row["steps"] - row["background"]
        rows[name] = {
            **total,
            "models": sorted(unseen),
            "background_models": sorted(model for model, steps in unseen.items() if steps <= 0),
            "profile": profile_of(main[0], main[1] or ""),
        }
    return rows


def worked_at_finish(path: list[dict], at: float, working: str, ends: Collection[str | None]) -> float | None:
    """The seconds a task of `lane_path` `path` held `working` up to the move at `at`, when that move is the first to take
    it from there to a lane of `ends`; None for any other move."""
    worked = 0.0
    for entered, left in pairwise(path):
        if entered["to"] != working:
            continue
        worked += left["at"] - entered["at"]
        if left["to"] in ends:
            return worked if isclose(left["at"], at, rel_tol=0, abs_tol=_STORED_S) else None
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
        if stay["machine"] == machine and stay["state"] in ("build", *_OWN_PHASES) and stay["enteredAt"] > since
    ]
    spans: list[tuple[str, float, float]] = []  # each (phase, start, end) the task spent in the lane
    reviewed = []
    for stay in worked:
        start, end = stay["enteredAt"], stay["enteredAt"] + stay["seconds"]
        name = next((mark["state"] for mark in reversed(marks) if mark["enteredAt"] < start), "build")
        for mark in marks:
            if stay["enteredAt"] <= mark["enteredAt"] < end:
                spans.append((name, start, mark["enteredAt"]))
                name, start = mark["state"], mark["enteredAt"]
                reviewed += [mark] if name == "qa" else []
        spans.append((name, start, end))
    silences = None if quiet is None else list(quiet)
    # the silence from 0 ends at the first record noted: one long after the work began follows records dropped since
    if silences and worked and any(a == 0 and b - worked[0]["enteredAt"] > _DROPPED_S for a, b in silences):
        silences = None
    seconds: dict[str, float] = defaultdict(float)
    silent: dict[str, float] = defaultdict(float)
    for name, start, end in spans:
        name = "implement" if name == "build" else name
        seconds[name] += end - start
        silent[name] += sum(max(0.0, min(end, ended) - max(start, began)) for began, ended in silences or ())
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
    built = next((mark["enteredAt"] for mark in marks if mark["state"] != "build"), since)
    found: dict[tuple[str, str], float] = defaultdict(float)
    for name, start, end in spans:
        if name not in _REVIEWED:
            continue
        floor = since if name == "qa" else built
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


def _values(phased: list[tuple[str, str, float]]) -> tuple[str, list[tuple[tuple[str, str | None], float]]]:
    """One task's main profile and what its (phase, profile, wte) rows add to its cell's values: each phase's and the
    whole task's, each under its profile and under None, every profile mixed."""
    main = _main_profile((profile, wte) for _, profile, wte in phased)
    whole = (_WHOLE, main, sum(wte for _, _, wte in phased))
    return main, [((phase, used), wte) for phase, profile, wte in (*phased, whole) for used in (profile, None)]


def _resorted(
    held: Mapping[tuple[str, str | None], list[float]],
    removed: list[tuple[tuple[str, str | None], float]],
    added: list[tuple[tuple[str, str | None], float]],
) -> dict[tuple[str, str | None], list[float]]:
    """`held`'s sorted values less `removed` plus `added`, copying only the lists it changes."""
    changed = {key: list(held.get(key, ())) for key in {key for key, _ in (*removed, *added)}}
    for key, wte in removed:
        del changed[key][bisect_left(changed[key], wte)]
    for key, wte in added:
        insort(changed[key], wte)
    return {**held, **changed}


class CellPeers(dict[tuple[str, str], tuple[str, float]]):
    """The `Peers` of one (kind, size) cell, grouped once, so no report over them groups a peer again."""

    def __init__(self, cell: tuple[str, int], peers: Peers) -> None:
        super().__init__(peers)
        self.cell = cell
        spent: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
        for (task, phase), (profile, wte) in peers.items():
            spent[task].append((phase, profile, wte))
        self.added = {task: _values(phased)[1] for task, phased in spent.items()}  # what each peer put in `sorted`
        found: dict[tuple[str, str | None], list[float]] = defaultdict(list)
        for entries in self.added.values():
            for key, wte in entries:
                found[key].append(wte)
        self.sorted = {key: sorted(held) for key, held in found.items()}

    def changed(self, dropped: Collection[str], joined: Peers) -> CellPeers:
        """These peers less the `dropped` tasks, with the rows `joined` of tasks then not held, grouping no other again."""
        part = CellPeers(self.cell, joined)
        rest = CellPeers(self.cell, {})
        rest.update(self)
        rest.added = dict(self.added)
        for task in dropped:
            for phase in PHASES:
                rest.pop((task, phase), None)
            rest.added.pop(task, None)
        rest.update(part)
        rest.added |= part.added
        rest.sorted = _resorted(
            self.sorted,
            [entry for task in dropped for entry in self.added.get(task, ())],
            [entry for entries in part.added.values() for entry in entries],
        )
        return rest


def _by_cell(peers: Peers, tasks: Mapping[str, Mapping[str, Any]], read: set) -> dict[tuple[str, int], CellPeers]:
    """`peers` not yet grouped, as the `CellPeers` of each cell in `read`."""
    found: dict[tuple[str, int], dict[tuple[str, str], tuple[str, float]]] = defaultdict(dict)
    for key, value in peers.items():
        if (cell := cell_of(tasks, key[0])) and cell in read:
            found[cell][key] = value
    return {cell: CellPeers(cell, held) for cell, held in found.items()}


def _cell_values(
    peers: CellPeers | None, asked: Mapping[str, list], cell: tuple[str, int], cells: Mapping[str, Any]
) -> Mapping[tuple[str, str | None], list[float]]:
    """The values `cell`'s medians are taken from: its `peers`', with each `asked` task counted once, by the rows it
    was asked with, in its own cell."""
    removed = [entry for task in asked for entry in (peers.added.get(task, ()) if peers else ())]
    added = [entry for task, entries in asked.items() if cells[task] == cell for entry in entries]
    return _resorted(peers.sorted if peers else {}, removed, added)


def task_spend(
    rows: dict[tuple[str, str], dict[str, Any]], tasks: Mapping[str, Mapping[str, Any]], others: Peers
) -> list[dict[str, Any]]:
    """The spend report of `rows`, each (task, phase) to its `phases` row: each row with its task's cell,
    total, norm and flag, by task then phase; the norms are drawn over `rows` and the `others` of tasks `rows` does
    not hold."""
    spent: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
    total: dict[str, float] = defaultdict(float)
    for (task, phase), row in rows.items():
        spent[task].append((phase, row["profile"], row["wte"]))
        total[task] += row["wte"]
    cells = {task: cell_of(tasks, task) for task in total}
    read = {cell for cell in cells.values() if cell}  # only these cells' norms are read, so no other peer is grouped
    grouped = {others.cell: others} if isinstance(others, CellPeers) else _by_cell(others, tasks, read)
    mine = {task: _values(phased) for task, phased in spent.items()}
    entries = {task: added for task, (_, added) in mine.items()}
    norms = {cell: _cell_values(grouped.get(cell), entries, cell, cells) for cell in read}

    def in_cell(cell: tuple[str, int] | None, phase: str, profile: str) -> tuple[float | None, str | None]:
        if cell is None:
            return None, None
        for key, used in ((profile, profile), (None, "mixed")):
            values = norms[cell].get((phase, key), ())
            if len(values) >= MIN_N:
                return median(values), used
        return None, None

    def why_none(task: str) -> str:
        return "no kind or size" if cells[task] is None else f"under {MIN_N} peers in kind × size"

    norm = {(task, phase): in_cell(cells[task], phase, row["profile"]) for (task, phase), row in rows.items()}
    phase_norms: dict[str, list[float | None]] = defaultdict(list)
    for (task, _), (value, _) in norm.items():
        phase_norms[task].append(value)
    reached = {task for task, phase in rows if phase in _REVIEWED}

    def norm_of_task(task: str, norms: list[float | None]) -> float | None:
        if task not in reached:
            return in_cell(cells[task], _WHOLE, mine[task][0])[0]
        return None if None in norms else sum(n for n in norms if n is not None)

    task_norm = {task: norm_of_task(task, norms) for task, norms in phase_norms.items()}
    return [
        {
            "task": task,
            "phase": phase,
            **{name: value for name, value in row.items() if name != "profile"},
            "kind": (cells[task] or (None, None))[0],
            "size": (cells[task] or (None, None))[1],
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
    own_cell = cell_of(tasks, task)
    cell = [peer for peer in peers if own_cell and peer != task and cell_of(tasks, peer) == own_cell]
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
