"""Where a Board path bends: the route search, run once per machine version."""

import math
from dataclasses import dataclass

CLEAR = 20
CROSS = 0.05
SKIM = 1
#: What running along a state's orbit ring adds to a skim, falling to nothing `NEAR` outside its drawing.
CLOSE = 4
#: What each unit inside a state's orbit ring costs, so grazing two states is cheaper than cutting deep into one.
DEEP = 5
#: How far inside a footprint a path may come: the orbit ring is 6 in, and a ring falls up to 2 between two steps of a path.
RING = 4
THROUGH = 50
NEAR = 10
#: The cost past which a path is worth bending from off the sky: it cuts into a ring, or runs close by two states.
WIDEN_COST = 10
_LATTICE = 40

type Pt = tuple[float, float]
type Curve = tuple[Pt, Pt, Pt]


@dataclass(frozen=True, slots=True)
class Body:
    """A state as a path sees it: its centre, the footprint radius, the radius its drawing reaches and whether it ends the machine."""

    id: str
    x: float
    y: float
    R: float
    edge: float
    final: bool = False


def _weights(n: int) -> list[tuple[float, float, float]]:
    """The weights of a bend's three points at each of `n + 1` steps along a path."""
    steps = [(i / n, 1 - i / n) for i in range(n + 1)]
    return [(u * u, 2 * u * t, t * t) for t, u in steps]


_ALONG = _weights(48)
_CROSSED = _weights(30)
#: A few steps along a path: the whole path costs at least what these run over, which is enough to beat most paths.
_GLANCE = _ALONG[4::8]


def bezier(p0: Pt, c: Pt, p1: Pt, t: float) -> Pt:
    u = 1 - t
    return (u * u * p0[0] + 2 * u * t * c[0] + t * t * p1[0], u * u * p0[1] + 2 * u * t * c[1] + t * t * p1[1])


def sample(curve: Curve, n: int) -> list[Pt]:
    return [bezier(*curve, i / n) for i in range(n + 1)]


class Drawn:
    """The points of the paths drawn so far, each held in the nine 10-unit cells round it so a point checks only its own."""

    def __init__(self) -> None:
        self._cells: dict[float, list[Pt]] = {}

    def add(self, points: list[Pt]) -> None:
        for x, y in points:
            for i in (-1, 0, 1):
                for j in (-1, 0, 1):
                    self._cells.setdefault((x // 10 + i) * 65536 + y // 10 + j, []).append((x, y))

    def near(self, x: float, y: float) -> bool:
        return any(math.hypot(dx - x, dy - y) < 10 for dx, dy in self._cells.get(x // 10 * 65536 + y // 10, ()))


class Footprints:
    """The states of one level, each held in every cell a path near it may pass, so a point on a path checks only the few round it."""

    def __init__(self, bodies: list[Body]) -> None:
        # a cell grows with the states, so a level of large suns holds no more of them
        self.cell = cell = max([1.0, *(g.R / 6 for g in bodies)])
        self.cells: dict[float, list[tuple[Body, float, float, float, float, float, float, float]]] = {}
        for g in bodies:
            reach, skim = g.edge + NEAR, g.R + CLEAR
            held = (g, g.x, g.y, g.R - RING, reach, reach**2, skim**2, (g.edge - 2) ** 2)
            far = max(reach, skim)
            for i in range(math.floor((g.x - far) / cell), math.floor((g.x + far) / cell) + 1):
                for j in range(math.floor((g.y - far) / cell), math.floor((g.y + far) / cell) + 1):
                    self.cells.setdefault(i * 65536 + j, []).append(held)


def rim(body: Body, through: Pt) -> Pt:
    """Where a path bending through `through` meets `body`'s edge: the point on it facing the bend."""
    t = math.atan2(through[1] - body.y, through[0] - body.x)
    return (body.x + math.cos(t) * body.edge, body.y + math.sin(t) * body.edge)


def _span(u0: float, uc: float, u1: float) -> tuple[float, float]:
    d = u0 - 2 * uc + u1
    t = (u0 - uc) / d if d else -1
    mid = (1 - t) ** 2 * u0 + 2 * t * (1 - t) * uc + t * t * u1 if 0 < t < 1 else u0
    return min(u0, u1, mid), max(u0, u1, mid)


def route(a: Body, b: Body, c0: Pt, states: Footprints, drawn: Drawn, sky: Pt) -> Curve:
    """The Board path from `a` to `b` that starts bending through `c0` and moves its bend to the cheapest spot on a 40-unit lattice
    of `sky`: clear of every other state's orbit ring and what its own two draw, with room to spare where it can, crossing the fewest paths
    already `drawn`. When the cheapest still costs `WIDEN_COST`, the bend may leave the sky while the path stays on it: a 20-unit lattice,
    then a 10- and a 3-unit one round the best spot."""
    cells, cell = states.cells, states.cell

    def shape(c: Pt) -> Curve:
        return (rim(a, c), c, rim(b, c))

    def over(curve: Curve, cap: float = math.inf, along: list[tuple[float, float, float]] = _ALONG) -> float:
        """What a path runs over at its steps `along`: counted only up to `cap`, past which the path is already beaten."""
        (p0x, p0y), (cx, cy), (p1x, p1y) = curve
        deep: dict[str, float] = {}
        n = 0.0
        own = False
        for w0, w1, w2 in along:
            x = w0 * p0x + w1 * cx + w2 * p1x
            y = w0 * p0y + w1 * cy + w2 * p1y
            held = cells.get(x // cell * 65536 + y // cell)
            if not held:
                continue
            through = False
            for g, gx, gy, ring, reach, reach2, skim2, edge2 in held:
                d = (x - gx) ** 2 + (y - gy) ** 2
                if g is a or g is b:
                    through = through or d < edge2
                    continue
                if d < reach2:
                    d = math.sqrt(d)
                    into = SKIM + CLOSE * (reach - d) / (reach - ring) + DEEP * max(0, ring - d)
                elif d < skim2:
                    into = SKIM
                else:
                    continue
                was = deep.get(g.id, 0.0)
                if into > was:
                    n += into - was
                    deep[g.id] = into
            if through and not own:
                own = True
                n += THROUGH
            if n >= cap:
                return n
        return n

    def crossings(curve: Curve, cap: float) -> int:
        """The paths drawn that `curve` crosses, counted only while they can still bring it under `cap`."""
        (p0x, p0y), (cx, cy), (p1x, p1y) = curve
        n = 0
        for w0, w1, w2 in _CROSSED:
            if n >= cap:
                break
            if drawn.near(w0 * p0x + w1 * cx + w2 * p1x, w0 * p0y + w1 * cy + w2 * p1y):
                n += 1
        return n

    def fit(c: Pt) -> bool:
        return c[0] >= 10 and c[1] >= 10 and c[0] <= sky[0] - 10 and c[1] <= sky[1] - 10

    def on_sky(curve: Curve) -> bool:
        # to the very edge: a margin leaves no room over the top on a wide canvas, and the long paths then all run together below
        p0, c, p1 = curve
        x0, x1 = _span(p0[0], c[0], p1[0])
        y0, y1 = _span(p0[1], c[1], p1[1])
        return (
            x0 >= min(0, p0[0], p1[0])
            and x1 <= max(sky[0], p0[0], p1[0])
            and y0 >= min(0, p0[1], p1[1])
            and y1 <= max(sky[1], p0[1], p1[1])
        )

    straight = shape(c0)
    if not over(straight):
        return straight
    best = straight
    cost = over(straight) + CROSS * crossings(straight, math.inf)

    def search(lo: Pt, hi: Pt, take, step: float = _LATTICE) -> None:
        nonlocal best, cost
        cols = (math.ceil((lo[0] - 10) / step), math.floor((hi[0] - 10) / step))
        rows = (math.ceil((lo[1] - 10) / step), math.floor((hi[1] - 10) / step))
        reach = math.hypot(max(c0[0] - lo[0], hi[0] - c0[0]), max(c0[1] - lo[1], hi[1] - c0[1])) / 200
        near, far = 0.0, 0.5
        while near < cost and near <= reach:
            r = min(far, cost) * 200
            kx = (
                max(cols[0], math.ceil((c0[0] - r - 10) / step) - 1),
                min(cols[1], math.floor((c0[0] + r - 10) / step) + 1),
            )
            ky = (
                max(rows[0], math.ceil((c0[1] - r - 10) / step) - 1),
                min(rows[1], math.floor((c0[1] + r - 10) / step) + 1),
            )
            band: list[tuple[float, Pt]] = []
            for i in range(kx[0], kx[1] + 1):
                for j in range(ky[0], ky[1] + 1):
                    c = (10.0 + step * i, 10.0 + step * j)
                    bend = math.hypot(c[0] - c0[0], c[1] - c0[1]) / 200
                    if near <= bend < far and bend < cost and take(c):
                        band.append((bend, c))
            band.sort(key=lambda spot: spot[0])
            for bend, c in band:
                if bend >= cost:
                    break
                e = shape(c)
                if not fit(c) and not on_sky(e):
                    continue
                # the same sum over fewer steps may round a hair higher
                if over(e, cost - bend + 1e-6, _GLANCE) >= cost - bend + 1e-6:
                    continue
                base = bend + over(e, cost - bend)
                if base >= cost:
                    continue
                total = base + CROSS * crossings(e, (cost - base) / CROSS)
                if total < cost:
                    cost, best = total, e
            near, far = far, far * 2

    search((10, 10), (sky[0] - 10, sky[1] - 10), fit)
    if cost >= WIDEN_COST:
        # halfway along, a path stands at half its bend and a quarter of each end, so a bend past these takes it off the sky
        most = a.edge + b.edge
        axes = ((a.x, b.x, sky[0]), (a.y, b.y, sky[1]))
        lo = [max(-size, 2 * min(0, p - a.edge, q - b.edge) - (p + q + most) / 2 - 1) for p, q, size in axes]
        hi = [min(size * 2, 2 * max(size, p + a.edge, q + b.edge) - (p + q - most) / 2 + 1) for p, q, size in axes]
        search((lo[0], lo[1]), (hi[0], hi[1]), lambda c: not fit(c), 20)
        for step in (10, 3):
            x, y = best[1]
            search((x - 4 * step, y - 4 * step), (x + 4 * step, y + 4 * step), lambda c: True, step)
    return best
