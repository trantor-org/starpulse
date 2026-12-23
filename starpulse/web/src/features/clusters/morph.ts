// The chart's move from one model to the next: each cell and sector blends from where it was to where the new model puts it, and the last frame is the new model's polygons exactly as sent.
import { useLayoutEffect, useRef, useState } from "react";
import type { ClustersModel } from "../../api";
import { middle, ownOf, type Point, type Scope, type Shape } from "./clustersModel";

/** How long the blend takes. */
export const MORPH_MS = 450;

/** Where every cell and sector of one drawing is: the scope's shapes by task, and the board's sector outlines by sector. */
export interface Frame {
  shapes: ReadonlyMap<string, Shape>;
  sectors: ReadonlyMap<string, readonly Point[]>;
}

export const frameOf = (model: ClustersModel, scope: Scope): Frame => ({
  shapes: scope.shapes,
  sectors: new Map(model.sectors.map((s) => [s.id, s.polygon])),
});

const equal = (a: readonly Point[] | null, b: readonly Point[] | null) =>
  a === b || (!!a && !!b && a.length === b.length && a.every((p, i) => p[0] === b[i][0] && p[1] === b[i][1]));
const sameShape = (a: Shape | undefined, b: Shape) => !!a && equal(a.polygon, b.polygon) && equal(a.own, b.own);
/** Whether two frames put every cell and sector in the same place, which a re-read of an unchanged layout does. */
export const sameFrame = (a: Frame, b: Frame) =>
  a.shapes.size === b.shapes.size &&
  [...b.shapes].every(([id, s]) => sameShape(a.shapes.get(id), s)) &&
  a.sectors.size === b.sectors.size &&
  [...b.sectors].every(([id, p]) => equal(a.sectors.get(id) ?? null, p));

/** `polygon` as `n` points spaced evenly along its outline, so two outlines of different corners can be blended point by point. */
function resample(polygon: readonly Point[], n: number): Point[] {
  if (polygon.length === n) return [...polygon];
  const edges = polygon.map((p, i) => {
    const q = polygon[(i + 1) % polygon.length];
    return Math.hypot(q[0] - p[0], q[1] - p[1]);
  });
  const total = edges.reduce((a, b) => a + b, 0) || 1;
  return Array.from({ length: n }, (_, k) => {
    let at = (k * total) / n,
      i = 0;
    while (i < edges.length - 1 && at > edges[i]) at -= edges[i++];
    const p = polygon[i],
      q = polygon[(i + 1) % polygon.length],
      f = edges[i] ? at / edges[i] : 0;
    return [p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f];
  });
}

/** `b` with its points rotated to start where they lie nearest `a`'s, so the blend does not twist the outline. */
function turn(a: readonly Point[], b: Point[]): Point[] {
  const cost = (k: number) =>
    a.reduce((sum, p, i) => sum + (p[0] - b[(i + k) % b.length][0]) ** 2 + (p[1] - b[(i + k) % b.length][1]) ** 2, 0);
  const best = b.map((_, k) => k).reduce((x, k) => (cost(k) < cost(x) ? k : x), 0);
  return [...b.slice(best), ...b.slice(0, best)];
}

/** `from` blended `t` of the way to `to`; a cell with no `from` grows out of its own middle. */
function blend(from: readonly Point[] | undefined, to: readonly Point[], t: number): [number, number][] {
  const mid = middle(to),
    start = from ?? to.map((): Point => mid),
    n = Math.max(start.length, to.length);
  const a = resample(start, n),
    b = turn(a, resample(to, n));
  return a.map((p, i): [number, number] => [p[0] + (b[i][0] - p[0]) * t, p[1] + (b[i][1] - p[1]) * t]);
}

/** The frame `t` (0 to 1) of the way from `from` to `to`. */
export function between(from: Frame, to: Frame, t: number): Frame {
  if (t >= 1) return to;
  const shapes = new Map<string, Shape>();
  for (const [id, shape] of to.shapes) {
    const was = from.shapes.get(id);
    const own = shape.own || was?.own ? blend(was && ownOf(was), ownOf(shape), t) : null;
    shapes.set(id, { polygon: blend(was?.polygon, shape.polygon, t), own });
  }
  return { shapes, sectors: new Map([...to.sectors].map(([id, p]) => [id, blend(from.sectors.get(id), p, t)])) };
}

const still = () => typeof matchMedia !== "undefined" && matchMedia("(prefers-reduced-motion: reduce)").matches;

/** `to` drawn as it is, but when `epoch` moves (a re-read arrived) and `to` is not where the last frame put things, the frames that blend from the last drawn to it. */
export function useMorph(to: Frame | null, epoch: number): Frame | null {
  const [run, setRun] = useState<{ from: Frame; t: number } | null>(null);
  const shown = useRef<Frame | null>(null);
  const frame = to && run ? between(run.from, to, run.t) : to;
  useLayoutEffect(() => {
    const from = shown.current;
    if (!to || !from || sameFrame(from, to) || still()) return;
    let id = 0,
      start: number | undefined;
    setRun({ from, t: 0 });
    const step = (now: number) => {
      start ??= now;
      const t = Math.min(1, (now - start) / MORPH_MS);
      setRun(t >= 1 ? null : { from, t: 1 - (1 - t) ** 3 });
      if (t < 1) id = requestAnimationFrame(step);
    };
    id = requestAnimationFrame(step);
    return () => cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- a re-read starts a blend; a drill or a recolour in the middle of one draws the newest `to`
  }, [epoch]);
  useLayoutEffect(() => {
    shown.current = frame;
  });
  return frame;
}
