// The Clusters layout: the circular Voronoi treemap of the Clusters model, on the unit circle.
//
// Each group of cells is a power diagram of the polygon that holds it, one cell per node, each area following its task count; a cell of a
// diagram in a convex polygon is convex, so every group tiles its parent exactly. It seeds and iterates deterministically, so the same tree
// yields the same polygons.
//
// A round follows Nocaj and Brandes, "Computing Voronoi treemap layouts: faster, simpler, and resolution-independent": each site moves to its
// cell's centre and the diagram is drawn again before the weights adapt to the areas at the new sites. The weights adapt by one Newton
// step: the area of a cell grows with its own weight and shrinks with a neighbour's by the shared edge's length over twice the sites'
// distance, so the step solves that Laplacian for the area each cell misses, by conjugate gradients. Cells meet their areas in a few rounds
// where a per-cell correction needs dozens, because an error spreads across a large group in one step instead of one neighbour a round.
import type { ClusterCell, ClusterPlace, ClustersModel } from "../../api";

export type Point = [number, number];
export type Polygon = Point[];
export type Tile = (parent: Polygon, weights: readonly number[]) => Polygon[];

/** The largest share of its target area a cell may miss by, and the most rounds spent getting there. */
const TOLERANCE = 0.03,
  ROUNDS = 80;
/** The share of its target area a cell may miss by and leave its site where it is. */
const SETTLED = 0.2;
/** How far apart in weight two sites may stand, as a share of their squared distance: a site stays inside its cell. */
const REACH = 0.98;
/** The plastic number, the R2 sequence's base. */
const PLASTIC = 1.324717957244746;

/** The sides of the polygon the circle is laid out as. */
export const SIDES = 64;
const RADIUS = 1 - 1e-8;
export const CIRCLE: Polygon = Array.from({ length: SIDES }, (_, side) => [
  RADIUS * Math.cos((2 * Math.PI * side) / SIDES),
  RADIUS * Math.sin((2 * Math.PI * side) / SIDES),
]);

/** An edge a cell shares with a neighbour: its index and `length / (2 * distance)`. */
type Edge = [number, number];
/** A power diagram of sites in a convex parent: each cell, the edges it shares, and every site that cut the cell while it was drawn. */
interface Diagram {
  cells: Polygon[];
  edges: Edge[][];
  near: number[][];
}

const apart = (one: Point, other: Point) =>
  (one[0] - other[0]) * (one[0] - other[0]) + (one[1] - other[1]) * (one[1] - other[1]);

function area(cell: Polygon) {
  let twice = 0;
  for (let k = 0; k < cell.length; k++) {
    const a = cell[k],
      b = cell[(k + 1) % cell.length];
    twice += a[0] * b[1] - b[0] * a[1];
  }
  return Math.abs(twice) / 2;
}

function centre(cell: Polygon): Point {
  let twice = 0,
    x = 0,
    y = 0;
  for (let k = 0; k < cell.length; k++) {
    const a = cell[k],
      b = cell[(k + 1) % cell.length],
      cross = a[0] * b[1] - b[0] * a[1];
    twice += cross;
    x += (a[0] + b[0]) * cross;
    y += (a[1] + b[1]) * cross;
  }
  return [x / (3 * twice), y / (3 * twice)];
}

/** `count` sites spread evenly over the convex `parent`: the R2 low-discrepancy sequence, its first coordinate picking a triangle of the fan
 * from the first corner by area and both placing the site uniformly inside it. */
function spread(parent: Polygon, count: number): Point[] {
  const corner = parent[0];
  const fan = parent.slice(1, -1).map((b, k) => ({ b, c: parent[k + 2], size: area([corner, b, parent[k + 2]]) }));
  const full = fan.reduce((sum, side) => sum + side.size, 0);
  const fract = (value: number) => value - Math.floor(value);
  return Array.from({ length: count }, (_, k) => {
    const u = fract(0.5 + k / PLASTIC),
      v = fract(0.5 + k / (PLASTIC * PLASTIC));
    let left = u * full;
    const { b, c, size } =
      fan.find((side) => {
        const inside = left <= side.size;
        if (!inside) left -= side.size;
        return inside;
      }) ?? fan[fan.length - 1];
    const s = Math.sqrt(Math.min(1, Math.max(0, left / size))),
      p = 1 - s,
      q = s * (1 - v),
      r = s * v;
    return [p * corner[0] + q * b[0] + r * c[0], p * corner[1] + q * b[1] + r * c[1]];
  });
}

/** `cell` cut to `a * x + b * y <= c`, the new edge tagged `tag` (the parent's own edges -1); null when the line misses the cell. */
function clip(
  cell: Polygon,
  tags: number[],
  a: number,
  b: number,
  c: number,
  tag: number,
): { cell: Polygon; tags: number[] } | null {
  let cut = false;
  for (const [x, y] of cell)
    if (a * x + b * y > c) {
      cut = true;
      break;
    }
  if (!cut) return null;
  const kept: Polygon = [],
    marks: number[] = [];
  for (let k = 0; k < cell.length; k++) {
    const here = cell[k],
      there = cell[(k + 1) % cell.length];
    const ours = a * here[0] + b * here[1] - c,
      theirs = a * there[0] + b * there[1] - c;
    if (ours <= 0) {
      kept.push(here);
      marks.push(tags[k]);
    }
    if (ours <= 0 !== theirs <= 0) {
      const at = ours / (ours - theirs);
      kept.push([here[0] + at * (there[0] - here[0]), here[1] + at * (there[1] - here[1])]);
      marks.push(ours <= 0 ? tag : tags[k]);
    }
  }
  return kept.length > 2 ? { cell: kept, tags: marks } : { cell: [], tags: [] };
}

/** The power diagram of `sites` in `parent`. A cell is cut first by the neighbours it had in `before`, which leaves it close to its final
 * shape, and then by any other site whose bisector reaches its farthest corner. */
function diagram(parent: Polygon, sites: Point[], power: Float64Array, before: Edge[][] | null): Diagram {
  const n = sites.length,
    drawn: Diagram = { cells: [], edges: [], near: [] };
  const seen = new Int32Array(n).fill(-1);
  const all = Array.from({ length: n }, (_, k) => k);
  for (let own = 0; own < n; own++) {
    const site = sites[own],
      [x, y] = site;
    let cell = parent,
      tags = parent.map(() => -1);
    const far = () => {
      let most = 0;
      for (const corner of cell) most = Math.max(most, apart(corner, site));
      return Math.sqrt(most);
    };
    let reach = far();
    const first = before
      ? before[own].map(([other]) => other)
      : all
          .map((other): [number, number] => [apart(site, sites[other]), other])
          .sort((a, b) => a[0] - b[0])
          .map(([, other]) => other);
    seen[own] = own;
    const met = new Map<number, number>();
    for (let k = 0; k < first.length + (before ? n : 0); k++) {
      const other = k < first.length ? first[k] : k - first.length;
      if (seen[other] === own) continue;
      seen[other] = own;
      const [sx, sy] = sites[other],
        distance = apart(site, sites[other]);
      // The bisector lies past the cell's farthest corner: `(distance + lead) / (2 * sqrt(distance)) > reach`, squared.
      const lead = distance + power[own] - power[other];
      if (lead > 0 && lead * lead > 4 * reach * reach * distance) continue;
      met.set(other, distance);
      const found = clip(
        cell,
        tags,
        2 * (sx - x),
        2 * (sy - y),
        sx * sx + sy * sy - x * x - y * y + power[own] - power[other],
        other,
      );
      if (found) {
        ({ cell, tags } = found);
        if (!cell.length) break;
        reach = far();
      }
    }
    const edges: Edge[] = [];
    for (let k = 0; k < cell.length; k++) {
      const distance = met.get(tags[k]);
      if (distance === undefined) continue;
      const a = cell[k],
        b = cell[(k + 1) % cell.length];
      edges.push([tags[k], Math.sqrt(apart(a, b)) / (2 * Math.sqrt(distance))]);
    }
    drawn.cells.push(cell);
    drawn.edges.push(edges);
    drawn.near.push([...met.keys()]);
  }
  return drawn;
}

/** Lower each weight until no site stands more than `REACH` of its squared distance above a neighbour, so a site stays inside its own cell.
 * `near` holds the neighbours of the diagram before the sites moved, so a site that came close since can still swallow a cell: `tile` raises
 * such a cell's weight to the top again. */
function cap(power: Float64Array, sites: Point[], near: number[][]) {
  for (let round = 0; round < power.length; round++) {
    let lowered = false;
    for (let own = 0; own < near.length; own++) {
      for (const other of near[own]) {
        const ceiling = power[other] + REACH * apart(sites[own], sites[other]);
        if (power[own] > ceiling) {
          power[own] = ceiling;
          lowered = true;
        }
      }
    }
    if (!lowered) break;
  }
}

const dot = (one: Float64Array, other: Float64Array) => one.reduce((sum, value, k) => sum + value * other[k], 0);

/** The weight change that gives each cell the area it is `missing`: conjugate gradients on the diagram's Laplacian, its coefficients averaged
 * over the two sides of each edge. */
function solve(edges: Edge[][], missing: Float64Array): Float64Array {
  const n = missing.length;
  const links = edges.map((mine, own) =>
    mine.map(([other, rate]): Edge => [other, (rate + (edges[other].find(([seen]) => seen === own)?.[1] ?? rate)) / 2]),
  );
  const mean = missing.reduce((sum, value) => sum + value, 0) / n;
  const residual = missing.map((value) => value - mean),
    x = new Float64Array(n),
    direction = residual.slice(),
    image = new Float64Array(n);
  let size = dot(residual, residual);
  const enough = size * 1e-8;
  for (let round = 0; round < 4 * n && size > enough; round++) {
    for (let own = 0; own < n; own++) {
      let sum = 0;
      for (const [other, rate] of links[own]) sum += rate * (direction[own] - direction[other]);
      image[own] = sum;
    }
    const curve = dot(direction, image);
    if (curve <= 0) break;
    const step = size / curve;
    for (let k = 0; k < n; k++) {
      x[k] += step * direction[k];
      residual[k] -= step * image[k];
    }
    const next = dot(residual, residual);
    for (let k = 0; k < n; k++) direction[k] = residual[k] + (next / size) * direction[k];
    size = next;
  }
  return x;
}

/** The convex `parent` cut into one convex cell per weight, each of an area near its share of the parent's. */
export const tile: Tile = (parent, weights) => {
  const n = weights.length;
  // A cell that vanished in its own group (a round cap reached with a cell still empty) holds nothing to cut.
  if (parent.length < 3) return weights.map(() => []);
  if (n < 2) return weights.map(() => parent);
  const full = area(parent),
    total = weights.reduce((sum, weight) => sum + weight, 0);
  const targets = weights.map((weight) => (full * weight) / total);
  const sites = spread(parent, n),
    power = new Float64Array(n);
  let drawn = diagram(parent, sites, power, null),
    last = Infinity;
  for (let round = 0; round < ROUNDS; round++) {
    const worst = drawn.cells.reduce(
      (most, cell, k) => Math.max(most, Math.abs(area(cell) - targets[k]) / targets[k]),
      0,
    );
    if (worst <= TOLERANCE) break;
    // Close to the areas, the weights alone finish in a step or two; the sites move again only if they stall.
    if (worst > SETTLED || worst > 0.5 * last) {
      drawn.cells.forEach((cell, k) => {
        if (area(cell) > 0) sites[k] = centre(cell);
      });
      cap(power, sites, drawn.near);
      drawn = diagram(parent, sites, power, drawn.edges);
    }
    last = worst;
    const step = solve(
      drawn.edges,
      Float64Array.from(drawn.cells, (cell, k) => targets[k] - area(cell)),
    );
    const top = power.reduce((most, value) => Math.max(most, value), -Infinity);
    drawn.cells.forEach((cell, k) => {
      power[k] = cell.length ? power[k] + step[k] : top;
    });
    cap(power, sites, drawn.near);
    drawn = diagram(parent, sites, power, drawn.edges);
  }
  return drawn.cells;
};

/** A `tile` that keeps what it cut since the last `turn`, so a layout drawn again cuts only the groups whose parent or counts changed. */
export function keptTiles(): { tile: Tile; turn(): void } {
  let before = new Map<string, Polygon[]>(),
    now = new Map<string, Polygon[]>();
  return {
    tile: (parent, weights) => {
      const key = `${weights.join()}|${parent.join()}`;
      const cut = now.get(key) ?? before.get(key) ?? tile(parent, weights);
      now.set(key, cut);
      return cut;
    },
    turn: () => {
      before = now;
      now = new Map();
    },
  };
}

/** `cell` and every cell under it laid out in `polygon`, a group before the cells inside it. */
function laid(cell: ClusterCell, polygon: Polygon, cut: Tile): ClusterPlace[] {
  if (!cell.children.length) return [{ id: cell.id, polygon, own: null }];
  const [own, ...held] = cut(polygon, [1, ...cell.children.map((c) => c.count)]);
  return [{ id: cell.id, polygon, own }, ...cell.children.flatMap((child, k) => laid(child, held[k], cut))];
}

function group(cells: readonly ClusterCell[], parent: Polygon, cut: Tile): ClusterPlace[] {
  const pieces = cut(
    parent,
    cells.map((c) => c.count),
  );
  return cells.flatMap((cell, k) => laid(cell, pieces[k], cut));
}

const walk = (cells: readonly ClusterCell[]): ClusterCell[] => cells.flatMap((c) => [c, ...walk(c.children)]);

/** `of.drill` worked out when it is first read: the operator drills into few of a board's groups. */
function drillLater(of: { drill: ClusterPlace[] }, lay: () => ClusterPlace[]) {
  let places: ClusterPlace[] | undefined;
  Object.defineProperty(of, "drill", { get: () => (places ??= lay()), enumerable: true, configurable: true });
}

/** Give every sector and cell of `model` its `polygon`, and every cell its `own`: the sectors tile the circle and a sector's roots tile the
 * sector, each by its task `count`. A task holding others tiles its cell with its `own` cell, one task, and the cells of the tasks it holds;
 * a task holding none has no `own`, its `polygon` being its cell. Each sector, and each task holding others, also gets its `drill`: the same
 * tree under it laid out again on the whole circle, one place per task, for the chart to draw when the operator drills into it (empty for a
 * task holding none). */
export function outline(model: ClustersModel, cut: Tile = tile): void {
  const pieces = cut(
    CIRCLE,
    model.sectors.map((s) => s.count),
  );
  model.sectors.forEach((sector, i) => {
    sector.polygon = pieces[i];
    drillLater(sector, () => group(sector.roots, CIRCLE, cut));
    const places = group(sector.roots, pieces[i], cut);
    walk(sector.roots).forEach((cell, k) => {
      cell.polygon = places[k].polygon;
      cell.own = places[k].own;
      if (cell.children.length) drillLater(cell, () => laid(cell, CIRCLE, cut));
    });
  });
}
