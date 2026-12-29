// Where each sector's name is written: on the rim, whole, or for a sector that does not reach it along an inside edge of its own outline,
// clear of its cells' numbers. An inner name shrinks to fit its edge; a name with no room is left out.
import { middle, type Point } from "./clustersModel";
import { SIDES } from "./treemap";

/** Inter 300's advance per character, in ems: a digit's (the widest, "4") for any other character but these. */
const EM: Record<string, number> = { M: 0.9, "-": 0.46, " ": 0.29, "·": 0.29 };
const CAPITALS = 0.73;
/** The label size of the chart's texts at 100%, and the tracking of a cell's number (px) and of a sector's name (ems), as style.css sets them. */
const SIZE = 12.5,
  NUMBER_TRACKING = 0.6,
  NAME_TRACKING = 0.24;
/** The smallest an inner name is written, and the step it shrinks by, in pixels. */
const LEAST = 8,
  STEP = 0.5;
/** The clear space between a name and the edge it runs along. */
const GAP = 4;

const ems = (text: string) => [...text.toUpperCase()].reduce((sum, c) => sum + (EM[c] ?? 0.63), 0);

/** What a sector's name measures, in pixels. */
const nameWidth = (name: string, scale: number) => (ems(name) + name.length * NAME_TRACKING) * SIZE * scale;

/** The arc of radius `radius` each rim name is written on, by its middle `angle` and its `span`, in radians: long enough for the whole name,
 * since a browser draws no letter past the end of its path. A name that would touch one before it, a larger sector's, is left out. */
export function rimNames<T extends { name: string; angle: number }>(
  names: readonly T[],
  radius: number,
  scale: number,
) {
  const kept: (T & { span: number })[] = [];
  for (const one of names) {
    const span = (nameWidth(one.name, scale) + 2 * GAP) / radius;
    const touches = kept.some((k) => {
      const between = Math.abs(one.angle - k.angle) % (2 * Math.PI);
      return Math.min(between, 2 * Math.PI - between) < (span + k.span) / 2;
    });
    if (!touches) kept.push({ ...one, span });
  }
  return kept;
}

/** A point on the rim is at least this far out: the middle of a side of the circle's polygon. */
const RIM = Math.cos(Math.PI / SIDES) - 1e-6;
/** Whether a sector's outline, on the unit circle, touches the rim. */
export const reachesRim = (polygon: readonly Point[]) => polygon.some(([x, y]) => Math.hypot(x, y) >= RIM);

/** The box a cell's number covers, its baseline's middle at (x, y). */
export function numberBox(text: string, [x, y]: Point, scale: number): Point[] {
  const half = (ems(text) * SIZE * scale + text.length * NUMBER_TRACKING) / 2,
    top = y - CAPITALS * SIZE * scale;
  return [
    [x - half, top],
    [x + half, top],
    [x + half, y],
    [x - half, y],
  ];
}

/** Whether two convex shapes are apart: some edge of one has the other wholly on its far side. */
const apart = (one: readonly Point[], other: readonly Point[]) =>
  [one, other].some((shape) =>
    shape.some(([x0, y0], i) => {
      const [x1, y1] = shape[(i + 1) % shape.length];
      const across = (points: readonly Point[]) => points.map(([x, y]) => (y1 - y0) * x - (x1 - x0) * y);
      const a = across(one),
        b = across(other);
      return Math.max(...a) <= Math.min(...b) || Math.max(...b) <= Math.min(...a);
    }),
  );

const inside = ([x, y]: Point, shape: readonly Point[]) => {
  const sides = shape.map(([x0, y0], i) => {
    const [x1, y1] = shape[(i + 1) % shape.length];
    return (x1 - x0) * (y - y0) - (y1 - y0) * (x - x0);
  });
  return sides.every((s) => s >= 0) || sides.every((s) => s <= 0);
};

/** Whether a cell's number, its baseline's middle at `at`, lies wholly inside the cell's convex `outline`, in pixels. */
export const numberFits = (text: string, at: Point, outline: readonly Point[], scale: number) =>
  numberBox(text, at, scale).every((corner) => inside(corner, outline));

/** Where `name` is written inside the convex `outline`, in pixels, clear of the `numbers`: the middle of its baseline and its turn in degrees,
 * reading left to right, and its font `size`: the page's text size, or the largest below it that some edge has room for. It takes the
 * longest edge with room, nearest that edge's middle; null when no edge has room for the smallest size. */
export function innerName(
  outline: readonly Point[],
  numbers: readonly (readonly Point[])[],
  name: string,
  scale: number,
): { x: number; y: number; turn: number; size: number } | null {
  for (let size = SIZE * scale; size >= LEAST; size -= STEP) {
    const place = along(outline, numbers, name, size / SIZE);
    if (place) return { ...place, size };
  }
  return null;
}

function along(outline: readonly Point[], numbers: readonly (readonly Point[])[], name: string, scale: number) {
  const width = nameWidth(name, scale),
    height = CAPITALS * SIZE * scale,
    [mx, my] = middle(outline);
  const edges = outline
    .map((p, i) => {
      // left to right, so the name is upright
      const [[x0, y0], [x1, y1]] = [p, outline[(i + 1) % outline.length]].sort((a, b) => a[0] - b[0]);
      return { x0, y0, dx: x1 - x0, dy: y1 - y0, length: Math.hypot(x1 - x0, y1 - y0) };
    })
    .sort((a, b) => b.length - a.length);
  for (const { x0, y0, dx, dy, length } of edges) {
    const ux = dx / length,
      uy = dy / length,
      // the outline lies below the edge (on the text's feet side) or above it
      below = ux * (my - y0) - uy * (mx - x0) > 0,
      foot = below ? GAP + height : -GAP;
    const at = (right: number, down: number): Point => [x0 + ux * right - uy * down, y0 + uy * right + ux * down];
    for (let off = 0; off <= (length - width) / 2; off++)
      for (const mid of off ? [length / 2 - off, length / 2 + off] : [length / 2]) {
        const [l, r] = [mid - width / 2, mid + width / 2];
        const box = [at(l, foot - height), at(r, foot - height), at(r, foot), at(l, foot)];
        if (!box.every((p) => inside(p, outline)) || !numbers.every((n) => apart(n, box))) continue;
        const [x, y] = at(mid, foot);
        return { x, y, turn: (Math.atan2(uy, ux) * 180) / Math.PI };
      }
  }
  return null;
}
