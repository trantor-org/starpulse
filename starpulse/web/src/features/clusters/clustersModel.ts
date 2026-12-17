// What the Clusters view holds beyond the server's model: where the operator has drilled to, which cells that draws and where, and the
// move and scale from the unit circle to the stage. The model's polygons are drawn as sent (only moved and scaled): a drill draws the
// layout the server sent for it, on the whole circle. This derives no grouping, count or outline.
import type { ClusterCell, ClusterPlace, ClusterSector, ClustersModel, TaskChange } from "../../api";

export type Point = readonly [number, number];
export interface Stage { w: number; h: number }
/** Where a cell is drawn in one scope: its outline and its own cell when it holds others. */
export type Shape = Pick<ClusterPlace, "polygon" | "own">;

/** One cell of the model with the sector holding it, the sector's place in the model (its hue) and whether it is a root of that sector. */
export interface Placed { cell: ClusterCell; sector: ClusterSector; hue: number; root: boolean }

/** Every cell of the model by id, a group before the cells inside it. */
export function cellsOf(model: ClustersModel): Map<string, Placed> {
  const placed = new Map<string, Placed>();
  const add = (cell: ClusterCell, sector: ClusterSector, hue: number, root: boolean) => {
    placed.set(cell.id, { cell, sector, hue, root });
    cell.children.forEach((c) => add(c, sector, hue, false));
  };
  model.sectors.forEach((s, hue) => s.roots.forEach((r) => add(r, s, hue, true)));
  return placed;
}

/** Where the operator has drilled: nothing is the whole board, then a sector, then the tasks that hold others, innermost last. */
export type Trail = readonly string[];

export interface Scope {
  /** The sector drilled into, null on the board. */
  sector: ClusterSector | null;
  /** The task drilled into, null on the board and on a sector. */
  cell: ClusterCell | null;
  /** Every cell of the model by id. */
  all: Map<string, Placed>;
  /** The cells drawn, a group before the cells inside it. */
  drawn: Placed[];
  /** The tasks holding others one level inside the scope, whose groups get a firmer edge: the roots, or the scope task's own. */
  groups: Placed[];
  /** Where each drawn cell is in this scope: the board's layout, or the layout the server sent for the sector or task drilled into. */
  shapes: Map<string, Shape>;
}

/** The scope `trail` names in `model`; a trail that names nothing the model holds (a re-read dropped it) is the board. */
export function scopeOf(model: ClustersModel, trail: Trail): Scope {
  const all = cellsOf(model);
  const sector = model.sectors.find((s) => s.id === trail[0]) ?? null;
  const cell = sector && trail.length > 1 ? all.get(trail[trail.length - 1]) : undefined;
  const holding = (cells: readonly ClusterCell[]) => cells.filter((c) => c.children.length).map((c) => all.get(c.id)!);
  const drilled = (places: readonly ClusterPlace[], groups: Placed[]) =>
    ({ all, drawn: places.map((p) => all.get(p.id)!), groups, shapes: new Map(places.map((p) => [p.id, p])) });
  if (!sector) {
    const drawn = [...all.values()];
    return { sector: null, cell: null, all, drawn, groups: model.sectors.flatMap((s) => holding(s.roots)), shapes: new Map(drawn.map((p) => [p.cell.id, p.cell])) };
  }
  if (!cell || cell.sector !== sector) return { sector, cell: null, ...drilled(sector.drill, holding(sector.roots)) };
  return { sector, cell: cell.cell, ...drilled(cell.cell.drill, holding(cell.cell.children)) };
}

/** `trail` cut to what `model` still holds: the sector, then each task that still holds others inside it, so a drill whose end is gone falls back to its nearest surviving parent. */
export function survivors(model: ClustersModel, trail: Trail): Trail {
  const sector = model.sectors.find((s) => s.id === trail[0]);
  if (!sector) return [];
  const all = cellsOf(model);
  const kept = [sector.id];
  for (const id of trail.slice(1)) {
    const found = all.get(id);
    if (found?.sector !== sector || found.cell.children.length === 0) break;
    kept.push(id);
  }
  return kept.length === trail.length ? trail : kept;
}

/** What one change of the Tasks stream does to the chart: `reread` when a link or a drawn task's open state changed, `{ id, state }` when only a drawn task's lane did, else nothing.
 * A machine move carries no card, so it is neither; a card names the links it holds now, and a task is linked by the open tasks it waits on (a Done one, listed in `finishedDependencies`, draws no link), and one reopened from a closed lane is read for as any other task that opens. */
export function reactionOf(all: ReadonlyMap<string, Placed>, { id, event, card }: TaskChange, closed: readonly string[]): "reread" | { id: string; state: string } | null {
  if (event) return null;
  const drawn = all.get(id)?.cell;
  if (!card || closed.includes(card.state)) return drawn ? "reread" : null;
  if (!drawn && card.previousLane && closed.includes(card.previousLane)) return "reread"; // reopened: the tasks that waited on it draw a link to it again
  const waits = new Set(card.type === "retro" ? [] : card.dependencies.flatMap(({ kind, task }) => (kind !== "OPERATOR" && task && task.id !== id && !card.finishedDependencies.includes(task.id) ? [task.id] : [])));
  const held = new Set(drawn?.waitsOn);
  if (waits.size !== held.size || [...waits].some((w) => !held.has(w))) return "reread";
  return drawn && drawn.state !== card.state ? { id, state: card.state } : null;
}

/** `model` with the task `id` in `state`, named `lane`: a lane move recolours its star and rewrites its tooltip and nothing else. */
export function recoloured(model: ClustersModel, id: string, state: string, lane: string): ClustersModel {
  const paint = (cell: ClusterCell): ClusterCell => ({ ...cell, ...(cell.id === id ? { state, lane } : {}), children: cell.children.map(paint) });
  return { ...model, sectors: model.sectors.map((s) => ({ ...s, roots: s.roots.map(paint) })) };
}

/** The ranking the model sent for the scope: the board's, the drilled sector's or the drilled task's, in the model's order. */
export const blockersOf = (model: ClustersModel, scope: Scope): ClustersModel["blockers"] => (scope.cell ?? scope.sector ?? model).blockers;

/** The chart's circle in the stage, as the mockup places it: inside a margin of 56 px above, 34 below and 20 aside, 34 px in from the
 * nearer edge for the rim and its names, and 6 px below the middle; `at` moves a point of the unit circle onto it. */
export function circleOf(stage: Stage) {
  const w = stage.w - 40, h = stage.h - 90, cx = stage.w / 2, cy = 56 + h / 2 + 6, r = Math.max(40, Math.min(w, h) / 2 - 34);
  return { cx, cy, r, at: (p: Point): Point => [cx + p[0] * r, cy + p[1] * r] };
}

/** The middle of an outline, where a task's star and number are drawn. */
export function middle(polygon: readonly Point[]): Point {
  let a = 0, x = 0, y = 0;
  polygon.forEach(([x0, y0], i) => {
    const [x1, y1] = polygon[(i + 1) % polygon.length], cross = x0 * y1 - x1 * y0;
    a += cross;
    x += (x0 + x1) * cross;
    y += (y0 + y1) * cross;
  });
  return a === 0 ? polygon[0] : [x / (3 * a), y / (3 * a)];
}

/** A task's own cell: the piece of its group that is the task itself when it holds others, else its whole outline. */
export const ownOf = (shape: Shape): readonly Point[] => shape.own ?? shape.polygon;

/** The area an outline covers once drawn at `scale` pixels to the unit. */
export function pixels(polygon: readonly Point[], scale: number): number {
  const twice = polygon.reduce((sum, [x0, y0], i) => { const [x1, y1] = polygon[(i + 1) % polygon.length]; return sum + (x0 * y1 - x1 * y0); }, 0);
  return Math.abs(twice / 2) * scale * scale;
}

/** A sector as the page names it: the number of its largest root when that names it, else its milestone. */
export const sectorName = (s: ClusterSector) => (s.name === s.id ? numberOf(s.id) : s.name);

/** A task number as a label shows it: the id without its project prefix. */
export const numberOf = (id: string) => id.replace(/^[A-Za-z]+-/, "");
