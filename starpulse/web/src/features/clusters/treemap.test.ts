// The Clusters layout: each group of cells tiles its parent cell on the unit circle, each area follows its task count.
import { describe, expect, it } from "vitest";
import { CIRCLE, keptTiles, outline, tile, type Polygon } from "./treemap";
import type { ClusterCell, ClusterPlace, ClusterSector, ClustersModel } from "../../api";

type Tree = Tree[];
const cell = (id: string, kids: Tree): ClusterCell => {
  const children = kids.map((below, n) => cell(`${id}.${n}`, below));
  return {
    id,
    count: 1 + children.reduce((sum, c) => sum + c.count, 0),
    children,
    polygon: [],
    own: null,
    drill: [],
  } as unknown as ClusterCell;
};
const model = (...sectors: Tree[]) =>
  ({
    sectors: sectors.map((roots, n) => {
      const cells = roots.map((below, k) => cell(`S${n}.${k}`, below));
      return {
        id: `S${n}`,
        count: cells.reduce((sum, c) => sum + c.count, 0),
        roots: cells,
        polygon: [],
        drill: [],
      } as unknown as ClusterSector;
    }),
  }) as ClustersModel;

/** Four deep: sectors, roots, their waiters and two more levels, in uneven shares. */
const DEEP: Tree[] = [
  [
    [
      [[[], []], [[]], []],
      [[], [], []],
    ],
    [[]],
  ],
  [
    [[], []],
    [[], [[], [[]]]],
  ],
  [[[]]],
  [[]],
];

const area = (p: Polygon) =>
  Math.abs(
    p.reduce((sum, a, i) => {
      const b = p[(i + 1) % p.length];
      return sum + a[0] * b[1] - b[0] * a[1];
    }, 0),
  ) / 2;
type Group = [Polygon, [Polygon, number][]];
const walk = (cells: readonly ClusterCell[]): ClusterCell[] => cells.flatMap((c) => [c, ...walk(c.children)]);

/** Each parent polygon with the pieces that tile it and their task counts, from the circle down. */
function groups(sectors: readonly ClusterSector[]): Group[] {
  const found: Group[] = [[CIRCLE, sectors.map((s): [Polygon, number] => [s.polygon, s.count])]];
  for (const s of sectors) found.push([s.polygon, s.roots.map((c): [Polygon, number] => [c.polygon, c.count])]);
  for (const c of sectors.flatMap((s) => walk(s.roots))) {
    if (c.children.length)
      found.push([c.polygon, [[c.own!, 1], ...c.children.map((h): [Polygon, number] => [h.polygon, h.count])]]);
    else expect(c.own).toBeNull();
  }
  return found;
}

const inside = ([x, y]: [number, number], p: Polygon) =>
  p.every((a, i) => {
    const b = p[(i + 1) % p.length];
    return (b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0]) >= -1e-7;
  });

/** The groups tile their parents inside the unit circle, each piece within 10% of its share by task count. */
function expectTiles(sectors: readonly ClusterSector[]) {
  for (const [parent, pieces] of groups(sectors)) {
    const total = pieces.reduce((sum, [, count]) => sum + count, 0);
    expect(Math.abs(pieces.reduce((sum, [p]) => sum + area(p), 0) - area(parent))).toBeLessThan(1e-6);
    for (const [polygon, count] of pieces) {
      expect(polygon.every((point) => inside(point, parent) && Math.hypot(...point) <= 1)).toBe(true);
      expect(Math.abs(area(polygon) / area(parent) - count / total)).toBeLessThanOrEqual((0.1 * count) / total);
    }
  }
}

/** `roots` and every cell under them as one sector filling the circle, each cell where `places` puts it. */
function redrawn(roots: readonly ClusterCell[], places: readonly ClusterPlace[]): ClusterSector {
  expect(places.map((p) => p.id)).toEqual(walk(roots).map((c) => c.id));
  const at = new Map(places.map((p) => [p.id, p]));
  const move = (was: ClusterCell): ClusterCell =>
    ({ ...at.get(was.id)!, count: was.count, children: was.children.map(move) }) as ClusterCell;
  const moved = roots.map(move);
  return {
    polygon: CIRCLE,
    count: moved.reduce((sum, c) => sum + c.count, 0),
    roots: moved,
  } as unknown as ClusterSector;
}

describe("the Clusters layout", () => {
  it("tiles the circle by sector, and each group by its own cell and the cells it holds, each area following its count", () => {
    const board = model(...DEEP);
    outline(board);

    expect(groups(board.sectors).length).toBeGreaterThan(10);
    expectTiles(board.sectors);
  });

  it("lays each sector and each task holding others out again on the whole circle to drill into", () => {
    const board = model(...DEEP);
    outline(board);
    const tasks = board.sectors.flatMap((s) => walk(s.roots));
    const drills: [readonly ClusterCell[], ClusterPlace[]][] = [
      ...board.sectors.map((s): [ClusterCell[], ClusterPlace[]] => [s.roots, s.drill]),
      ...tasks.filter((c) => c.children.length).map((c): [ClusterCell[], ClusterPlace[]] => [[c], c.drill]),
    ];

    expect(drills.length).toBeGreaterThan(8);
    expect(tasks.filter((c) => !c.children.length).every((c) => c.drill.length === 0)).toBe(true);
    for (const [roots, places] of drills) expectTiles([redrawn(roots, places)]);
  });

  it("draws the same tree with the same polygons, and a lone sector takes the whole circle", () => {
    const first = model(...DEEP),
      second = model(...DEEP),
      alone = model([[[], []]]);
    outline(first);
    outline(second);
    outline(alone);

    expect(second).toEqual(first);
    expect(alone.sectors[0].polygon).toEqual(CIRCLE);
  });

  it("gives a group inside a cell that vanished empty cells", () => {
    expect(tile([], [1, 2, 3])).toEqual([[], [], []]);
  });

  it("cuts a group again only when its parent or its counts changed", () => {
    const kept = keptTiles();
    const first = kept.tile(CIRCLE, [3, 1]);
    kept.turn();

    expect(kept.tile(CIRCLE, [3, 1])).toBe(first);
    expect(kept.tile(CIRCLE, [3, 2])).not.toBe(first);
  });
});
