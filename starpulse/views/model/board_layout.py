"""The Star Map Board laid out once per machine version: the page's `layoutLevel` Board branch in `render/scene.ts`, run on the server."""

import hashlib
import json
import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from starpulse.views.model import board_route
from starpulse.views.model.board_route import Body, Drawn, Footprints, route, sample
from starpulse.views.model.held_layout import HeldLayout, Level, apart

SUN_R = 34
SUN_FIT = 0.8
SUN_PAD = 4
LINE_GAP = 3
NAME_MAX = 10
TASK_BAND = SUN_R + 38
MOON_RING = 104
COUNT_ROOM = 9999
ZOOM_MAX = 16
ZOOM_MIN = 0.05
GROW_KEEP = 0.5
WRAP_GAIN = 1.05
#: Against the largest zoom before it, a zoom over `SURE_GAIN` is always taken and one up to `NEVER_GAIN` never is, since the best so far is at
#: least that largest over `WRAP_GAIN`. Exact bounds would be 1.05 and 1: the gap is room for the page's own zooms, which round about 0.1% apart.
SURE_GAIN = 1.06
NEVER_GAIN = 0.99
LARGEST_TEXT = 1.5
AXIS_Y = 675
EDGE_PAD = 10
CANVAS_SHAPES = ((3840, 1080), (2430, 1080), (1920, 1080), (1440, 1080), (1080, 1080))
#: The most the Board zooms at its ultrawide shapes: a sky about as tall as the 16:9 one, so dots, rings and circles draw no larger there. 9:4 has
#: the lower one, so the page keeps the 32:9 layout on a 32:9 screen with both side panels open (`NARROWER_GAIN` in `render/scene.ts`).
WIDE_ZOOM: Mapping[tuple[float, float], float] = {CANVAS_SHAPES[0]: 1.269, CANVAS_SHAPES[1]: 1.1944}

type State = Mapping[str, Any]
type Pair = tuple[str, str]


def _round(value: float) -> int:
    return math.floor(value + 0.5)


def _text_width(text: str, size: float) -> float:
    return len(text) * size * 0.56 + 6


def label_scale(zoom: float) -> float:
    return min(20, max(12, 0.45 * SUN_R * zoom)) / 13


def pick_rows(zooms: Sequence[float]) -> int:
    """The line count to wrap into, given the zoom each allows (one line first): a wrap must buy more than 5% to be taken."""
    best, rows = 0.0, 1
    for i, zoom in enumerate(zooms):
        if zoom > WRAP_GAIN * best:
            best, rows = zoom, i + 1
    return rows


def may_pick(zooms: Sequence[float]) -> list[int]:
    """The positions a page must hold for `pick_rows` to pick from them what it picks from all of `zooms`."""
    most, kept = 0.0, list[int]()
    for i, zoom in enumerate(zooms):
        if zoom > SURE_GAIN * most:
            kept = [i]
        elif zoom > NEVER_GAIN * most:
            kept.append(i)
        most = max(most, zoom)
    return kept


def _breaks(parts: list[str], sep: str) -> list[list[str]]:
    if len(parts) < 2 or len(parts) > 6:
        return [[sep.join(parts)]]
    cuts = []
    for mask in range(2 ** (len(parts) - 1)):
        lines = [parts[0]]
        for i, part in enumerate(parts[1:]):
            if (mask >> i) & 1:
                lines.append(part)
            else:
                lines[-1] = f"{lines[-1]}{sep}{part}"
        cuts.append(lines)
    return sorted(cuts, key=len)


def sun_texts(name: str, count: str) -> list[tuple[list[tuple[str, float, float, bool]], float]]:
    """Every way a state's name and count break into lines, fewest lines first: each line's text, size, centre offset and whether it is the
    count's, with the sun radius (at one sky unit a pixel) whose shadow holds the farthest corner."""
    texts = []
    for name_lines in _breaks(name.split(" "), " "):
        for count_lines in _breaks(count.split(" · "), " · "):
            rows = [(text, 13.0, False) for text in name_lines] + [(text, 11.0, True) for text in count_lines]
            top = -(sum(size + LINE_GAP for _, size, _ in rows) - LINE_GAP) / 2
            lines = []
            for text, size, sub in rows:
                lines.append((text, size, top + size / 2, sub))
                top += size + LINE_GAP
            reach = max(math.hypot(_text_width(text, size) / 2, abs(y) + size / 2) for text, size, y, _ in lines)
            texts.append((lines, reach / SUN_FIT + SUN_PAD))
    return sorted(texts, key=lambda text: len(text[0]))


def _count_text(state: State, lifecycles: int) -> str:
    daily = bool(state.get("initial") or state.get("final"))
    count = f"{COUNT_ROOM} · {COUNT_ROOM - 1} today" if daily else f"{COUNT_ROOM}"
    return f"{count} · {lifecycles} lifecycle{'' if lifecycles == 1 else 's'}" if lifecycles else count


def _places(states: list[State], transitions: list[State], main_line: Sequence[str]) -> dict[str, tuple[float, float]]:
    """Where each state sits in the units of the approved mockup: the main line takes every other slot along the axis, any other open
    state the slot before the latest main-line state it connects to, a final state the slot past it."""
    ids = [s["id"] for s in states]
    known = [i for i in main_line if i in ids]
    axis = known or ids
    col = {state: 2 * i for i, state in enumerate(axis)}
    last = 2 * len(axis) - 1
    slots: dict[int, list[str]] = {}
    for state in states:
        if state["id"] in col:
            continue
        near = [
            n
            for t in transitions
            for n in (
                [t["target"]] if t["source"] == state["id"] else [t["source"]] if t["target"] == state["id"] else []
            )
            if n in col
        ]
        key = last if state.get("final") or not near else max(col[n] for n in near) - 1
        slots.setdefault(key, []).append(state["id"])
    used = sorted({*col.values(), *slots})
    placed = {state: (300.0 + used.index(col[state]) * 337, float(AXIS_Y)) for state in axis}
    for key, members in slots.items():
        for j, state in enumerate(members):
            placed[state] = (
                300.0 + used.index(key) * 337,
                AXIS_Y + (1 if j % 2 else -1) * (415 if key == last else 255) * (1 + (j // 2) * 0.6),
            )
    return placed


@dataclass(frozen=True, slots=True)
class _Slot:
    i: float
    at: int
    n: int
    of: int


@dataclass(frozen=True, slots=True)
class _Grid:
    cols: list[list[str]]
    slot: dict[str, _Slot]


@dataclass(frozen=True, slots=True)
class _Fit:
    ok: bool
    sunr: dict[str, float]
    lines: dict[str, list[tuple[str, float, float, bool]]]
    at: dict[str, tuple[float, float]]
    sw: float
    sh: float
    scale: float


class BoardLayout:
    """A Board machine's states, tiers and lifecycles, ready to lay out at any zoom and to route its paths."""

    def __init__(
        self,
        states: list[State],
        transitions: list[State],
        main_line: Sequence[str],
        tiers: Sequence[Sequence[str]],
        subs: Mapping[str, Sequence[str]],
        moons: bool = True,
        most: Mapping[tuple[float, float], float] = {},
    ) -> None:
        """`moons` keeps room round each state in `subs` for what circles or branches off its sun; `most` caps the zoom at the canvas
        shapes it names, where the tiers spread to both edges of the sky the cap leaves."""
        self.states, self.transitions = states, transitions
        self.spec = [
            states,
            transitions,
            list(main_line),
            [list(t) for t in tiers],
            {k: list(v) for k, v in subs.items()},
        ]
        self.most = most
        self.ids = {s["id"] for s in states}
        self.index = {s["id"]: i for i, s in enumerate(states)}
        self.moons = {s["id"]: moons and bool(subs.get(s["id"])) for s in states}
        self.texts = {
            s["id"]: sun_texts(s.get("name") or s["id"], _count_text(s, len(subs.get(s["id"], ())))) for s in states
        }
        self.tiers = [list(t) for t in tiers] or None
        places = _places(states, transitions, main_line)
        across = sorted({places[i][0] for i in self.ids})
        self.declared = self.tiers or [
            sorted((i for i in (s["id"] for s in states) if places[i][0] == x), key=lambda i: places[i][1])
            for x in across
        ]
        self.tier_of: dict[str, int] = {}
        for i, tier in enumerate(self.tiers or ()):
            for state in tier:
                if state in self.ids:
                    self.tier_of.setdefault(state, i)
        self.pull: dict[str, int] = {}
        self.loose: list[str] = []
        for state in (s["id"] for s in states if self.tiers and s["id"] not in self.tier_of):
            joined = [
                joined
                for t in transitions
                for joined in (
                    self.tier_of.get(t["target"]) if t["source"] == state else None,
                    self.tier_of.get(t["source"]) if t["target"] == state else None,
                )
                if joined is not None
            ]
            if joined:
                self.pull[state] = _round(sum(joined) / len(joined))
            else:
                self.loose.append(state)
        self.run_side: dict[str, int] = {}
        run = 0
        for i, tier in enumerate(self.declared):
            run = run + 1 if self._lone(i) and (self._lone(i - 1) or self._lone(i + 1)) else 0
            if run:
                self.run_side[tier[0]] = (run - 1) % 2

    def _lone(self, i: float) -> bool:
        return 0 <= i < len(self.declared) and len(self.declared[int(i)]) == 1

    def grid(self, stack: bool) -> _Grid:
        into: dict[int, list[str]] = {}
        after: dict[int, list[str]] = {}
        last = (len(self.declared) or 1) - 1
        for state, k in self.pull.items():
            (into if stack else after).setdefault(k, []).append(state)
        if self.loose:
            after.setdefault(last, []).extend(self.loose)
        slot: dict[str, _Slot] = {}
        cols: list[list[str]] = []
        for i, tier in enumerate(self.declared):
            guests = into.get(i, [])
            cols.append([s for s in [*tier, *guests] if s in self.ids])
            of = len(tier) + len(guests)
            for at, state in enumerate(tier):
                if state in self.ids and state not in slot:
                    slot[state] = _Slot(i, at, len(tier), of)
            for j, state in enumerate(guests):
                slot[state] = _Slot(i, len(tier) + j, len(tier), of)
            for state in after.get(i, []):
                cols.append([state])
                slot[state] = _Slot(i + 0.5, 0, 1, 1)
        return _Grid([c for c in cols if c], slot)

    def _side(self, grid: _Grid, state: str) -> int:
        i = grid.slot[state].i
        beside = [i - 1, i + 1] if i == int(i) else [math.floor(i), math.ceil(i)]
        if not self.tiers:
            return self.run_side.get(state, -1)
        return sum(ord(ch) for ch in state) % 2 if any(self._lone(b) for b in beside) else -1

    def _place(
        self,
        grid: _Grid,
        extent: list[tuple[float, float, float, float]],
        rows: int,
        sw: float,
        sh: float,
        gap: float,
        edges: bool,
    ):
        """A tier's states stacked in the slots it names them in, and each tier as far left as its states clear every state placed before it.
        The width left over goes between the tiers, and beside the first and last too unless `edges` puts those at the sky's edges."""
        cols, slot = grid.cols, grid.slot
        per = math.ceil(len(cols) / rows)
        xs = [0.0] * len(self.states)
        ys = [0.0] * len(self.states)
        lines = [cols[j * per : (j + 1) * per] for j in range(rows)]
        lines = [line for line in lines if line]

        def e(state: str) -> tuple[float, float, float, float]:
            return extent[self.index[state]]

        def high(state: str) -> float:
            return e(state)[2] + e(state)[3] + gap

        def slots_of(tier: list[str]):
            n = slot[tier[0]].n
            total = max(slot[s].of for s in tier)
            one = n == 1 and total == 1
            host = [s for s in tier if slot[s].at < n]
            side = self._side(grid, host[0]) if n == 1 and host else -1
            own: dict[int, str] = {}
            for s in host:
                own[slot[s].at if n > 1 else max(side, 0)] = s
            nxt = 0
            for s in (q for q in tier if slot[q].at >= n):
                while nxt in own:
                    nxt += 1
                own[nxt] = s
            tall = tier[0]
            for s in tier[1:]:
                if high(s) > high(tall):
                    tall = s
            return own, [tier[0]] if one and side < 0 else [own.get(i, tall) for i in range(max(2, total))], one

        def tier_height(tier: list[str]) -> float:
            _, slots, one = slots_of(tier)
            return sum(high(s) for s in ([tier[0]] if one else slots))

        line_h = [max(tier_height(t) for t in line) for line in lines]
        spare = (sh - sum(line_h)) / len(lines)

        def top(s: str) -> float:
            return ys[self.index[s]] - e(s)[2] - gap / 2

        def bottom(s: str) -> float:
            return ys[self.index[s]] + e(s)[3] + gap / 2

        ok = spare >= 0
        y0 = 0.0
        for j, line in enumerate(lines):
            band = line_h[j] + spare
            for tier in line:
                own, slots, _ = slots_of(tier)
                free = (band - sum(high(s) for s in slots)) / (len(slots) + 1)
                y = y0 + free
                for n, s in enumerate(slots):
                    if own.get(n) == s:
                        ys[self.index[s]] = y + gap / 2 + e(s)[2]
                    y += high(s) + free
            cx: list[float] = []
            done: list[str] = []
            for c, tier in enumerate(line):
                x = max(e(s)[0] + gap / 2 for s in tier)
                for s in tier:
                    for a in done:
                        if top(a) < bottom(s) and top(s) < bottom(a):
                            x = max(x, cx[next(i for i, v in enumerate(line) if a in v)] + e(a)[1] + gap + e(s)[0])
                        elif c > 0 and a in line[c - 1]:
                            x = max(x, cx[c - 1] + max(e(a)[3], e(s)[3]))
                cx.append(x)
                done.extend(tier)
            width = cx[-1] + max(e(s)[1] + gap / 2 for s in line[-1])
            margin = 0 if edges and len(line) > 1 else 0.5
            spread = (sw - width) / (len(line) - 1 + 2 * margin)
            ok = ok and width <= sw
            for c, tier in enumerate(line):
                for s in tier:
                    xs[self.index[s]] = cx[c] + spread * (c + margin)
            y0 += band
        return xs, ys, ok

    def fit(self, grid: _Grid, zoom: float, rows: int, canvas: tuple[float, float], grow: bool) -> _Fit:
        """The Board in `rows` lines at `zoom`: the sky is the canvas over `zoom`, and it holds when no two cells meet and every line fits."""
        scale = label_scale(zoom)
        unit = scale * LARGEST_TEXT / zoom
        sw, sh, gap = 0.94 * canvas[0] / zoom, 0.94 * canvas[1] / zoom, 16 / zoom
        sunr, lines, extent, footprint = {}, {}, [], {}
        for state in self.states:
            sid = state["id"]
            texts = self.texts[sid]
            sunr[sid] = max(SUN_R, unit * min(r for _, r in texts)) if grow else SUN_R
            lines[sid] = next((ls for ls, r in texts if r * unit <= sunr[sid] + 1e-6), [])
            if self.moons[sid]:
                side = MOON_RING + (sunr[sid] - SUN_R) + 12 + _text_width("x" * NAME_MAX, 9.5) * unit
                footprint[sid] = (MOON_RING + (sunr[sid] - SUN_R) + 22, side)
            else:
                footprint[sid] = (TASK_BAND + (sunr[sid] - SUN_R) + 6, TASK_BAND + (sunr[sid] - SUN_R) + 6)
            half = max([0, *(_text_width(text, size * unit) for text, size, _, _ in lines[sid])]) / 2
            extent.append(
                (max(half, footprint[sid][1]), max(half, footprint[sid][1]), footprint[sid][0], footprint[sid][0])
            )
        xs, ys, ok = self._place(grid, extent, rows, sw, sh, gap, canvas in self.most)
        at = {s["id"]: (xs[i], ys[i]) for i, s in enumerate(self.states)}
        for i, (left, right, up, down) in enumerate(extent):
            x, y = xs[i], ys[i]
            ok = ok and x - left >= 0 and x + right <= sw and y - up >= 0 and y + down <= sh
        boxes = [
            (xs[i] - e[0] - gap / 2, ys[i] - e[2] - gap / 2, xs[i] + e[1] + gap / 2, ys[i] + e[3] + gap / 2)
            for i, e in enumerate(extent)
        ]
        ok = ok and not any(
            a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
            for i, a in enumerate(boxes)
            for b in boxes[i + 1 :]
        )
        return _Fit(ok, sunr, lines, at, sw, sh, unit)

    def zoom(self, grid: _Grid, rows: int, canvas: tuple[float, float], grow: bool) -> float:
        lo, hi = ZOOM_MIN, self.most.get(canvas, ZOOM_MAX)
        for _ in range(30):
            mid = (lo + hi) / 2
            if self.fit(grid, mid, rows, canvas, grow).ok:
                lo = mid
            else:
                hi = mid
        return lo

    def choose(self, grids: list[_Grid], canvas: tuple[float, float], grow: bool) -> tuple[int, int, float]:
        """The grid, line count and zoom that hold the Board largest: a later grid wins only by a clear margin."""
        best: tuple[int, int, float] | None = None
        for at, grid in enumerate(grids):
            zooms = [self.zoom(grid, i + 1, canvas, grow) for i in range(len(grid.cols))]
            rows = pick_rows(zooms)
            if best is None or zooms[rows - 1] > best[2] + 1e-9:
                best = (at, rows, zooms[rows - 1])
        assert best
        return best

    def levels(self, canvas: tuple[float, float], pickable: bool = False) -> list[dict[str, Any]]:
        """The Board laid out for each line count that holds, as `board.layout` carries it. With `pickable`, only for those `may_pick` keeps."""
        grids = [self.grid(True), self.grid(False)] if self.pull else [self.grid(False)]
        grown, fixed = self.choose(grids, canvas, True), self.choose(grids, canvas, False)
        # fixed suns are kept only while every one still holds its name
        named = all(self.fit(grids[fixed[0]], fixed[2], fixed[1], canvas, False).lines.values())
        grow = (grown[2] >= GROW_KEEP * fixed[2] or not named) and grown[2] > ZOOM_MIN
        grid = grids[(grown if grow else fixed)[0]]
        held = []
        for rows in range(1, len(grid.cols) + 1):
            zoom = self.zoom(grid, rows, canvas, grow)
            laid = self.fit(grid, zoom, rows, canvas, grow)
            if laid.ok:
                held.append((rows, zoom, laid))
        if pickable:
            held = [held[i] for i in may_pick([zoom for _, zoom, _ in held])]
        return [self._level(rows, zoom, laid, canvas) for rows, zoom, laid in held]

    def _level(self, rows: int, zoom: float, laid: _Fit, canvas: tuple[float, float]) -> dict[str, Any]:
        width = laid.sw
        height = _round(width / (canvas[0] / canvas[1]))
        bodies = []
        states = []
        for state in self.states:
            sid = state["id"]
            x, y = laid.at[sid]
            band = TASK_BAND + (laid.sunr[sid] - SUN_R)
            bodies.append(Body(sid, x, y, band + 6, band + EDGE_PAD, bool(state.get("final"))))
            lines = [
                {"text": text, "size": size * laid.scale, "y": dy * laid.scale, "sub": sub}
                for text, size, dy, sub in laid.lines[sid]
            ]
            states.append({"id": sid, "x": x, "y": y, "r": laid.sunr[sid], "R": band + 6, "lines": lines})
        return {
            "lines": rows,
            "shape": canvas[0] / canvas[1],
            "width": width,
            "height": height,
            "zoom": zoom,
            "states": states,
            "paths": self._paths(bodies, (width, height)),
        }

    def _paths(self, bodies: list[Body], sky: tuple[float, float]) -> list[dict[str, Any]]:
        """One path per ordered pair of states: a pair joined both ways bows to one side and shares one line, a final state reached from
        several gathers its one-way paths into a stream, and any path that would cross a state or a name bends away until it clears."""
        by = {b.id: b for b in bodies}
        pairs: dict[Pair, None] = {}
        for t in self.transitions:
            pairs.setdefault((t["source"], t["target"]), None)
        joined = {(t["source"], t["target"]) for t in self.transitions}
        states, drawn = Footprints(bodies), Drawn()
        there: dict[Pair, tuple] = {}
        paths = []
        for source, target in pairs:
            a, b = by.get(source), by.get(target)
            if not a or not b or a is b:
                continue
            dx, dy = b.x - a.x, b.y - a.y
            length = math.hypot(dx, dy)
            both = (target, source) in joined
            side = (1 if source < target else -1) * 0.11 if both else 0
            gathers = b.final and not both and len({s for s, t in joined if t == b.id and s != b.id}) > 1
            c0 = (
                (a.x + dx * 0.15, b.y)
                if gathers
                else ((a.x + b.x) / 2 - dy / length * length * side, (a.y + b.y) / 2 + dx / length * length * side)
            )
            back = there.get((target, source))
            curve = (back[2], back[1], back[0]) if back else route(a, b, c0, states, drawn, sky)
            there[(source, target)] = curve
            if not back:
                drawn.add(sample(curve, 30))
            paths.append({"source": source, "target": target, "bends": [{"x": x, "y": y} for x, y in curve]})
        return paths


def _board_of(machines: Mapping[str, Mapping[str, Any]], lanes: Collection[str] | None) -> BoardLayout:
    board = machines["board"]
    submachines = board.get("submachines") or ()
    subs: dict[str, list[str]] = {}
    for link in submachines:
        subs.setdefault(link["state"], []).append(link["machine"])
    if submachines:
        children = {
            link["machine"]
            for name, flow in machines.items()
            if name != "board"
            for link in flow.get("submachines") or ()
            if link.get("parent") != "board"
        }
        inner = {link["machine"] for link in submachines} | children
        subs[submachines[0]["state"]].extend(n for n in machines if n not in ("board", "runs") and n not in inner)
    states = [s for s in board["states"] if not lanes or s["id"] in lanes or s.get("initial") or s.get("final")]
    tiers = board.get("tiers") or ()
    main_line = board.get("mainLine") or ()
    return BoardLayout(states, board["transitions"], main_line, tiers, subs, moons=False, most=WIDE_ZOOM)


#: The code a layout comes from, as part of its version: a release that lays out otherwise reads no older layout.
CODE = hashlib.sha256(b"".join(Path(file).read_bytes() for file in (__file__, board_route.__file__))).hexdigest()
HELD = HeldLayout()


def board_level(machines: Mapping[str, Mapping[str, Any]], lanes: Collection[str] | None = None) -> Level:
    """The Board's level for the machines the page draws and the board's open lanes."""
    spec = json.dumps([CODE, _board_of(machines, lanes).spec], sort_keys=True, default=str)
    return Level("board", hashlib.sha256(spec.encode()).hexdigest(), partial(apart, _levels, machines, lanes), HELD)


def board_layout(
    machines: Mapping[str, Mapping[str, Any]], lanes: Collection[str] | None = None
) -> list[dict[str, Any]]:
    """The Board laid out for each line count at each canvas shape (32:9, 9:4, 16:9, 4:3, 1:1), from the machines the page draws and the board's open lanes.
    A start holds the one saved when a machine last changed (`commands.geometry`); one held for no such version is worked out here."""
    return board_level(machines, lanes).layout()


def shapes_drawn(shapes: Collection[float], canvas: float) -> set[float]:
    """Which of the layout `shapes` a page whose canvas is `canvas` wide for its height may draw, as `render/scene.ts`
    picks: the nearest, and where that is wider than the canvas the next narrower one past 16:9, which may draw larger."""
    ranked = sorted(set(shapes), reverse=True)
    if not ranked:
        return set()
    nearest = min(ranked, key=lambda shape: abs(math.log(shape / canvas)))
    narrower = ranked[ranked.index(nearest) + 1 :][:1]
    return {nearest, *(shape for shape in narrower if nearest > canvas and shape > 16 / 9)}


def _levels(machines: Mapping[str, Mapping[str, Any]], lanes: Collection[str] | None) -> list[dict[str, Any]]:
    board = _board_of(machines, lanes)
    return [level for canvas in CANVAS_SHAPES for level in board.levels(canvas)]


__all__ = [
    "BoardLayout",
    "board_layout",
    "board_level",
    "label_scale",
    "may_pick",
    "pick_rows",
    "shapes_drawn",
    "sun_texts",
]
