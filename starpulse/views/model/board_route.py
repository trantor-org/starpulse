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


def bezier(p0: Pt, c: Pt, p1: Pt, t: float) -> Pt:
    u = 1 - t
    return (u * u * p0[0] + 2 * u * t * c[0] + t * t * p1[0], u * u * p0[1] + 2 * u * t * c[1] + t * t * p1[1])


def sample(curve: Curve, n: int) -> list[Pt]:
    return [bezier(*curve, i / n) for i in range(n + 1)]


class Drawn:
    """The points of the paths drawn so far, bucketed in 10-unit cells so a point checks only the nine round it."""

    def __init__(self) -> None:
        self._cells: dict[int, list[Pt]] = {}

    @staticmethod
    def _key(x: float, y: float) -> int:
        return math.floor(x / 10) * 65536 + math.floor(y / 10)

    def add(self, points: list[Pt]) -> None:
        for x, y in points:
            self._cells.setdefault(self._key(x, y), []).append((x, y))

    def near(self, x: float, y: float) -> bool:
        cells = self._cells
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                for dx, dy in cells.get(self._key(x + i * 10, y + j * 10), ()):
                    if math.hypot(dx - x, dy - y) < 10:
                        return True
        return False


def rim(body: Body, through: Pt) -> Pt:
    """Where a path bending through `through` meets `body`'s edge: the point on it facing the bend."""
    t = math.atan2(through[1] - body.y, through[0] - body.x)
    return (body.x + math.cos(t) * body.edge, body.y + math.sin(t) * body.edge)


def _span(u0: float, uc: float, u1: float) -> tuple[float, float]:
    d = u0 - 2 * uc + u1
    t = (u0 - uc) / d if d else -1
    mid = (1 - t) ** 2 * u0 + 2 * t * (1 - t) * uc + t * t * u1 if 0 < t < 1 else u0
    return min(u0, u1, mid), max(u0, u1, mid)


def route(a: Body, b: Body, c0: Pt, bodies: list[Body], drawn: Drawn, sky: Pt) -> Curve:
    """The Board path from `a` to `b` that starts bending through `c0` and moves its bend to the cheapest spot on a 40-unit lattice
    of `sky`: clear of every other state's orbit ring and what its own two draw, with room to spare where it can, crossing the fewest paths
    already `drawn`. When the cheapest still costs `WIDEN_COST`, the bend may leave the sky while the path stays on it: a 20-unit lattice,
    then a 10- and a 3-unit one round the best spot."""
    others = [g for g in bodies if g is not a and g is not b]

    def shape(c: Pt) -> Curve:
        return (rim(a, c), c, rim(b, c))

    ends = ((a.x, a.y, (a.edge - 2) ** 2), (b.x, b.y, (b.edge - 2) ** 2))
    bodies_near = [(g.x, g.y, g.R, g.R - RING, g.edge + NEAR, (g.edge + NEAR) ** 2) for g in others]

    def over(curve: Curve, by: float = CLEAR, cap: float = math.inf) -> float:
        """What a path runs over, with `by` the room it leaves a footprint: counted only up to `cap`, past which the path is already beaten."""
        (p0x, p0y), (cx, cy), (p1x, p1y) = curve
        x0, x1 = min(p0x, cx, p1x), max(p0x, cx, p1x)
        y0, y1 = min(p0y, cy, p1y), max(p0y, cy, p1y)
        near = [
            (g, (g[2] + by) ** 2)
            for g in bodies_near
            if g[0] + g[2] + by > x0 and g[0] - g[2] - by < x1 and g[1] + g[2] + by > y0 and g[1] - g[2] - by < y1
        ]
        deep = [0.0] * len(near)
        n = 0.0
        own = False
        for w0, w1, w2 in _ALONG:
            x = w0 * p0x + w1 * cx + w2 * p1x
            y = w0 * p0y + w1 * cy + w2 * p1y
            for j, ((gx, gy, _, ring, reach, reach2), skim2) in enumerate(near):
                d = (x - gx) ** 2 + (y - gy) ** 2
                if d < reach2:
                    d = math.sqrt(d)
                    into = SKIM + CLOSE * (reach - d) / (reach - ring) + DEEP * max(0, ring - d)
                else:
                    into = SKIM if d < skim2 else 0
                if into > deep[j]:
                    n += into - deep[j]
                    deep[j] = into
            if not own:
                for ex, ey, edge2 in ends:
                    if (x - ex) ** 2 + (y - ey) ** 2 < edge2:
                        own = True
                        n += THROUGH
                        break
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
    if not over(straight, CLEAR):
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
            r = far * 200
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
                    if near <= bend < far and take(c):
                        band.append((bend, c))
            band.sort(key=lambda spot: spot[0])
            for bend, c in band:
                if bend >= cost:
                    break
                e = shape(c)
                if not fit(c) and not on_sky(e):
                    continue
                base = bend + over(e, CLEAR, cost - bend)
                if base >= cost:
                    continue
                total = base + CROSS * crossings(e, (cost - base) / CROSS)
                if total < cost:
                    cost, best = total, e
            near, far = far, far * 2

    search((10, 10), (sky[0] - 10, sky[1] - 10), fit)
    if cost >= WIDEN_COST:
        search((-sky[0], -sky[1]), (sky[0] * 2, sky[1] * 2), lambda c: not fit(c), 20)
        for step in (10, 3):
            x, y = best[1]
            search((x - 4 * step, y - 4 * step), (x + 4 * step, y + 4 * step), lambda c: True, step)
    return best
