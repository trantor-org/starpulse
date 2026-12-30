// The traced task's drawing: the path a hovered, pinned or spotted task took through the level showing, lit over a dark veil. It draws from
// the frame's context and primitives (draw.ts) and from what the renderer owns (`TraceIO`, read as it draws).
import { token } from "./palette";
import { MUTED, OFF, TRACE, rgba, tierColor, type Drawing, type DrawCtx, type Hover } from "./draw";
import type { Level } from "./levels";
import { BOARD_COLOR, bez, textW, type Pt, type Scene, type Sun } from "./scene";
import type { Sky } from "./sky";
import type { Target } from "../features/level/search";
import { draws, layout as traceLayout, type Lit, type Place, type Run, type Subject } from "../features/level/trace";

/** The ring drawn round a hovered or pinned task, in screen px. */
const HOVER_RING = { r: 9, w: 1.6 };

/** What the renderer owns and the trace's drawing reads as it draws; each is read when a frame draws, so the renderer's own state is never copied. */
export interface TraceIO {
  readonly S: Sky | null;
  readonly scene: Scene | null;
  readonly hover: Hover | null;
  readonly pin: Subject | null;
  /** The pointer, null while it is off the canvas. */
  readonly mouse: object | null;
  readonly spotted: Target | null;
  readonly W: number;
  readonly H: number;
  level(): Level;
  runFor(s: Subject): Run | "loading" | "unavailable" | "unkept";
}

/** One frame's trace, worked out before the level is drawn: `lanesNamed` are the lanes whose names it writes, which the Board then leaves out. */
export interface Trace {
  lanesNamed: ReadonlySet<string>;
  draw(): void;
}

export const NO_TRACE: Trace = { lanesNamed: new Set(), draw() {} };

export function traceDraw(dc: DrawCtx, pen: Drawing, io: TraceIO): () => Trace {
  const { cx } = dc;
  const { label, circle, dot, arrow, badge, pill } = pen;
  /** Where the traced task sits now, or null when this level does not draw it. */
  function bodyOf(s: Subject): (Pt & { model: string }) | null {
    const flow = s.kind === "mtask" ? s.flow : undefined;
    return io.scene!.tasks.find((t) => t.id === s.id && t.machine === flow && !t.gone) ?? null;
  }
  const placesOf = (s: Sun | null): Record<string, Place> => {
    const sc = io.scene!,
      { K } = dc;
    // a state with no machine is a small sun; the states its Board paths run to and from stand off screen, at the paths' far ends
    if (s) {
      const far = (id: string, p: Pt): [string, Place] => [
        id,
        { id, name: id, x: p.x, y: p.y, r: 0, R: 0, color: BOARD_COLOR[id] ?? MUTED, lab: p },
      ];
      return Object.fromEntries([
        // a state no declared path joins to the sun still has its hop, drawn off-path from a spot beside the sun
        ...io.S!.board.machine.states.map((q) => far(q.id, { x: s.x - s.R - 100, y: s.y + s.R })),
        ...sc.entries.map((e) => far(e.source, e.p0!)),
        ...sc.exits.map((e) => far(e.target, e.p1!)),
        [
          s.id,
          {
            id: s.id,
            name: s.name,
            x: s.x,
            y: s.y,
            r: s.r,
            R: s.R,
            color: s.color!,
            lab: { x: s.x, y: s.y + s.r + 16 / K },
          },
        ],
      ]);
    }
    return Object.fromEntries(
      Object.values(sc.galaxies).map((g) => [
        g.id,
        {
          id: g.id,
          name: g.name,
          x: g.x,
          y: g.y,
          r: g.r,
          R: g.R,
          color: g.color,
          lab: { x: g.x, y: g.y + (g.text[0]?.y ?? 0) * (sc.labelScale ?? 1) * (sc.px ?? 1) },
        },
      ]),
    );
  };
  const edgeOf =
    (sun: Sun | null) =>
    (from: string, to: string): Lit | null => {
      const sc = io.scene!,
        e = (sun ? [...sc.entries, ...sc.exits] : sc.bEdges).find((q) => q.p0 && q.source === from && q.target === to);
      if (!e) return null;
      const curve = { p0: e.p0!, c: e.c!, p1: e.p1! };
      if (!sun) return curve;
      // a sun level's paths run off screen: their numbers stay between the sun and the name each carries just inside the edge
      const past = (textW(e.lab!.name, 10.5) / 2 + 12) / dc.K;
      return { ...curve, shown: to === sun.id ? [e.lab!.x + past, Infinity] : [-Infinity, e.lab!.x - past] };
    };
  // A hovered task lights the path it took through this level, in order; a pinned one is the focused setting, and everything else steps back
  // under a dark veil from the click itself. A state level lights the Board paths in and out of its sun.
  function planTrace(): Trace {
    const { S, scene: sc, mouse, spotted } = io,
      { K, ZS } = dc;
    const t = draws(io.hover, io.pin, !mouse && spotted?.kind === "task" ? { kind: "task", id: spotted.id } : null);
    // a qa task on the In Progress level lights its lenses instead: no path, veil or ring is drawn for it
    if (!t || !S || !sc || sc.tasks.some((k) => k.id === t.subject.id && k.lensStates)) return NO_TRACE;
    const body = bodyOf(t.subject),
      board = io.level().kind === "board",
      sun = sc.sun, // a sun level draws only the Board paths in and out of its state, rim to rim as the Board's are
      run = io.runFor(t.subject);
    let path: ReturnType<typeof traceLayout> | null = null;
    // no Board path runs through a level of suns below the Board: the dot alone is ringed
    if (typeof run !== "string" && (board ? sc.bEdges.length : sun)) {
      const lit = sun
        ? {
            ...run,
            hops: run.hops.filter((h) => h.from === sun.id || h.to === sun.id),
            stay: Object.fromEntries(Object.entries(run.stay).filter(([id]) => id === sun.id)),
          }
        : run;
      path = traceLayout(lit, placesOf(sun), edgeOf(sun), K);
    }
    function drawPath({ routes, pills, first }: ReturnType<typeof traceLayout>) {
      const thick = 2.6 / Math.max(1, ZS);
      if (t!.veil) {
        const m = cx.getTransform(),
          dpr = devicePixelRatio || 1;
        cx.setTransform(dpr, 0, 0, dpr, 0, 0);
        cx.fillStyle = rgba(token("bg0"), 0.66);
        cx.fillRect(0, 0, io.W, io.H);
        cx.setTransform(m);
      }
      for (const r of routes) {
        // on a sun level a neighbour both entering and leaving has one place for two paths, so the shading follows the path's own ends
        const { p0, c, p1 } = r.curve,
          [s, t] = sun ? [p0, p1] : [r.from, r.to],
          g = cx.createLinearGradient(s.x, s.y, t.x, t.y);
        const a = 0.95;
        g.addColorStop(0, rgba(r.off ? OFF : r.from.color, a));
        g.addColorStop(1, rgba(r.off ? OFF : r.to.color, a));
        cx.strokeStyle = g;
        cx.lineWidth = thick;
        cx.setLineDash(r.off ? [5 / K, 5 / K] : []);
        cx.beginPath();
        for (let i = 0; i <= 24; i++) {
          const q = bez(p0, c, p1, r.t0 + ((r.t1 - r.t0) * i) / 24);
          if (i) cx.lineTo(q.x, q.y);
          else cx.moveTo(q.x, q.y);
        }
        cx.stroke();
        cx.setLineDash([]);
        arrow(bez(p0, c, p1, r.t1 - 0.02), bez(p0, c, p1, r.t1), rgba(r.off ? OFF : r.to.color, a), 9);
      }
      // each visited state's rim and name firm up, with the time it held the task beside it
      for (const p of pills) {
        circle(p.place.x, p.place.y, p.place.r, rgba(p.place.color, 1), 2.2 / Math.max(1, ZS));
        if (board) label(p.place.name, p.place.lab.x, p.place.lab.y, true, null, 13); // a state level's sun keeps its own name
        pill(p.text, p.x, p.y, p.place.color);
      }
      for (const r of routes) badge(r.badge, r.nums, r.off ? OFF : TRACE);
      if (first) {
        circle(first.x, first.y, first.r, rgba(first.color, 0.9), 1.6 / Math.max(1, ZS));
        if (board) label(first.name, first.lab.x, first.lab.y, true, null, 13);
      }
    }
    // a state level's suns keep their own names
    const places = board && path ? [...path.pills.map((p) => p.place), ...(path.first ? [path.first] : [])] : [];
    return {
      lanesNamed: new Set(places.map((p) => p.id)),
      draw() {
        if (path) drawPath(path);
        // a spotted task the level draws no dot for still has its path
        if (!body) return;
        circle(body.x, body.y, HOVER_RING.r / K, rgba(TRACE, 0.9), HOVER_RING.w / K);
        dot(body.x, body.y, 4.5 / K, rgba(tierColor(body.model), 1));
      },
    };
  }
  return planTrace;
}
