// The traced task's drawing: the path a hovered, pinned or spotted task took through the level showing, lit over a dark veil, and the note
// naming the source a mapped machine's level is observed from. It draws from the frame's context and primitives (draw.ts) and from what the
// renderer owns (`TraceIO`, read as it draws); the renderer calls each in its frame order (`drawScene`).
import { token } from "./palette";
import { EXT, MUTED, OFF, TRACE, rgba, tierColor, type Drawing, type DrawCtx, type Hover } from "./draw";
import type { Level } from "./levels";
import { BOARD_COLOR, bez, curveOf, stateR, textW, type Pt, type Scene } from "./scene";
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
  pinnable(s: Subject): boolean;
  runFor(s: Subject): Run | "loading" | "unavailable";
  sourceOf(flow: string | null | undefined): string | undefined;
}

type Mode = "board" | "state" | "machine";

export interface TraceDrawing {
  drawTrace(): void;
  drawSource(): void;
}

export function traceDraw(dc: DrawCtx, pen: Drawing, io: TraceIO): TraceDrawing {
  const { cx } = dc;
  const { text, labPx, label, circle, dot, arrow, badge, pill } = pen;
  /** Where the traced task sits now, or null when this level does not draw it. */
  function bodyOf(s: Subject): (Pt & { model: string }) | null {
    const sc = io.scene!;
    if (s.kind === "task") return sc.tasks.find((t) => t.id === s.id && !t.gone) ?? null;
    const m = sc.machineTasks.find((t) => t.id === s.id && t.machine === s.flow);
    return m && m._x !== undefined ? { x: m._x, y: m._y!, model: m.model } : null;
  }
  const placesOf = (mode: Mode): Record<string, Place> => {
    const sc = io.scene!,
      { K } = dc;
    // a state with no machine is a small sun; the states its Board paths run to and from stand off screen, at the paths' far ends
    if (mode === "state" && sc.sun) {
      const s = sc.sun,
        far = (id: string, p: Pt): [string, Place] => [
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
    if (mode === "board")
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
    return Object.fromEntries(
      Object.values(sc.mStates).map((m) => {
        const r = stateR(m);
        return [
          m.id,
          {
            id: m.id,
            name: m.name,
            x: m.x,
            y: m.y,
            r,
            R: r + 12 / K,
            color: m.color,
            lab: { x: m.x, y: m.y + r + 16 },
          },
        ];
      }),
    );
  };
  const edgeOf =
    (mode: Mode) =>
    (from: string, to: string): Lit | null => {
      const sc = io.scene!,
        sun = mode === "state" ? sc.sun : null;
      if (mode === "board" || sun) {
        const e = (sun ? [...sc.entries, ...sc.exits] : sc.bEdges).find(
          (q) => q.p0 && q.source === from && q.target === to,
        );
        if (!e) return null;
        const curve = { p0: e.p0!, c: e.c!, p1: e.p1! };
        if (!sun) return curve;
        // a sun level's paths run off screen: their numbers stay between the sun and the name each carries just inside the edge
        const past = (textW(e.lab!.name, 10.5) / 2 + 12) / dc.K;
        return { ...curve, shown: to === sun.id ? [e.lab!.x + past, Infinity] : [-Infinity, e.lab!.x - past] };
      }
      const e = sc.mEdges.find((q) => q.a && q.b && q.source === from && q.target === to);
      return e ? curveOf(e.a!, e.b!) : null;
    };
  // A hovered task lights the path it took through this level, in order; a pinned one is the focused setting, and everything else steps back
  // under a dark veil from the click itself. A state level lights the Board paths in and out of its sun.
  function drawTrace() {
    const { S, scene: sc, mouse, spotted } = io,
      { K, ZS } = dc;
    const t = draws(io.hover, io.pin, !mouse && spotted?.kind === "task" ? { kind: "task", id: spotted.id } : null);
    // a qa task on the In Progress level lights its lenses instead: no path, veil or ring is drawn for it
    if (!t || !S || !sc || !io.pinnable(t.subject) || sc.tasks.some((k) => k.id === t.subject.id && k.lensStates))
      return;
    const body = bodyOf(t.subject),
      mode = (sc.suns ? "state" : io.level().kind) as Mode, // no Board path runs through a level of suns below the Board: the dot alone is ringed
      board = mode === "board",
      run = io.runFor(t.subject);
    if (typeof run !== "string" && (board ? sc.bEdges.length : mode === "state" ? sc.sun : sc.mEdges.length)) {
      // a sun level draws only the Board paths in and out of its state, rim to rim as the Board's are
      const sun = mode === "state" ? sc.sun : null;
      const lit = sun
        ? {
            ...run,
            hops: run.hops.filter((h) => h.from === sun.id || h.to === sun.id),
            stay: Object.fromEntries(Object.entries(run.stay).filter(([id]) => id === sun.id)),
          }
        : run;
      const { routes, pills, first } = traceLayout(lit, placesOf(mode), edgeOf(mode), board || !!sun, K),
        thick = 2.6 / Math.max(1, ZS);
      if (t.veil) {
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
        if (mode !== "state") label(p.place.name, p.place.lab.x, p.place.lab.y, true, null, board ? 13 : 12.5); // a state level's sun keeps its own name
        pill(p.text, p.x, p.y, p.place.color);
      }
      for (const r of routes) badge(r.badge, r.nums, r.off ? OFF : TRACE);
      if (first) {
        circle(first.x, first.y, first.r, rgba(first.color, 0.9), 1.6 / Math.max(1, ZS));
        if (board) label(first.name, first.lab.x, first.lab.y, true, null, 13);
      }
    }
    // a spotted task the level draws no dot for still has its path
    if (!body) return;
    circle(body.x, body.y, HOVER_RING.r / K, rgba(TRACE, 0.9), HOVER_RING.w / K);
    dot(body.x, body.y, 4.5 / K, rgba(tierColor(body.model), 1));
  }
  /** A mapped machine's level names, above its states and in its colour, whose events move it. */
  function drawSource() {
    const lv = io.level(),
      { K } = dc,
      src = lv.kind === "machine" ? io.sourceOf(lv.flow) : undefined,
      st = Object.values(io.scene!.mStates);
    if (!src || !st.length) return;
    const top = Math.min(...st.map((s) => s.y)),
      xs = st.map((s) => s.x);
    cx.letterSpacing = `${0.6 / K}px`;
    text(
      `mapped from ${src} · ${src} moves it, StarPulse observes`,
      (Math.min(...xs) + Math.max(...xs)) / 2,
      top - 70 / K,
      labPx(11),
      rgba(EXT, 0.8),
      "center",
      300,
    );
    cx.letterSpacing = "0px";
  }
  return { drawTrace, drawSource };
}
